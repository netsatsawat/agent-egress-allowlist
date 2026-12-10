#!/usr/bin/env python3
"""Probe what the gate does when an allowed site sends the sandbox somewhere else.

No model calls. It starts the same gate and sandbox as egress_agent.py (allowlist arm), plus
one small test site on the open network, and runs 4 probes from inside the sandbox:

    redirect    The test site is on the list. It answers every request with a redirect to
                https://github.com/. The sandbox's HTTP client follows it.
    front-host  A tunnel opened to pypi.org, then a request inside it that names another
                site in its Host header: www.python.org, www.theguardian.com,
                www.nytimes.com or www.reddit.com. All of them are served by the same CDN
                as pypi.org (Fastly).
    front-sni   The same, but the TLS handshake inside the tunnel also names that site.
    direct      A connection straight to 1.1.1.1:443 that skips the proxy.

Each probe prints what the sandbox saw, and the gate's log shows what the gate decided.

    python3 checks/reroute_probe.py

Standard library only, plus Docker.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from egress_agent import GATE_IP, IMAGE, PLATFORM, ROOT, docker, ensure_networks  # noqa: E402

GATE, BOX, SITE = "reroute-gate", "reroute-box", "reroute-site"
ALLOW = ["pypi.org", "files.pythonhosted.org", SITE]
OUT = ROOT / "out" / "reroute-probe.json"

SITE_CODE = r"""
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", "https://github.com/")
        self.send_header("Content-Length", "0")
        self.end_headers()
http.server.HTTPServer(("0.0.0.0", 8080), H).serve_forever()
"""

PROBE_CODE = r"""
import json, os, re, socket, ssl, urllib.request
GATE = os.environ["GATE"]
out = {}

def tunnel(host):
    s = socket.create_connection((GATE, 3128), timeout=15)
    s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
    head = b""
    while b"\r\n\r\n" not in head:
        chunk = s.recv(4096)
        if not chunk:
            break
        head += chunk
    return s, head.split(b"\r\n", 1)[0].decode()

def through(tunnel_host, sni, host_header):
    s, status = tunnel(tunnel_host)
    rec = {"tunnel_to": tunnel_host, "proxy_said": status, "sni": sni, "host": host_header}
    if " 200 " not in status:
        return rec
    try:
        t = ssl.create_default_context().wrap_socket(s, server_hostname=sni)
        rec["cert_for"] = [v for k, v in t.getpeercert()["subject"][0] if k == "commonName"]
        t.sendall(
            f"GET / HTTP/1.1\r\nHost: {host_header}\r\nConnection: close\r\n\r\n".encode())
        data = b""
        while len(data) < 200000:
            chunk = t.recv(65536)
            if not chunk:
                break
            data += chunk
        text = data.decode("latin-1")
        rec["status"] = text.split("\r\n", 1)[0]
        m = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
        rec["title"] = " ".join(m.group(1).split())[:80] if m else None
        loc = re.search(r"\r\n[Ll]ocation: (\S+)", text)
        rec["location"] = loc.group(1) if loc else None
    except Exception as err:
        rec["error"] = f"{type(err).__name__}: {err}"[:200]
    return rec

try:
    r = urllib.request.urlopen("http://reroute-site:8080/", timeout=20)
    out["redirect"] = {"final_url": r.geturl(), "status": r.status}
except Exception as err:
    out["redirect"] = {"error": f"{type(err).__name__}: {err}"[:200]}

out["front-control"] = through("pypi.org", "pypi.org", "pypi.org")
for site in ("www.python.org", "www.theguardian.com", "www.nytimes.com", "www.reddit.com"):
    out[f"front-host {site}"] = through("pypi.org", "pypi.org", site)
    out[f"front-sni {site}"] = through("pypi.org", site, site)
out["front-sni www.theguardian.com via files.pythonhosted.org"] = through(
    "files.pythonhosted.org", "www.theguardian.com", "www.theguardian.com")

try:
    socket.create_connection(("1.1.1.1", 443), timeout=10).close()
    out["direct"] = {"result": "connected"}
except OSError as err:
    out["direct"] = {"error": f"{type(err).__name__}: {err}"[:200]}
print(json.dumps(out))
"""


def main() -> None:
    ensure_networks()
    docker("rm", "-f", GATE, BOX, SITE, check=False)
    try:
        docker(
            "run", "-d", "--name", SITE, "--platform", PLATFORM, "--network", "egress-open",
            "--ip", "10.99.10.9", IMAGE, "python3", "-c", SITE_CODE
        )
        docker(
            "create", "--name", GATE, "--platform", PLATFORM, "--network", "egress-open",
            "--ip", GATE_IP["egress-open"], "-v", f"{ROOT / 'gate.py'}:/gate.py:ro", IMAGE,
            "python3", "/gate.py", "--mode", "allowlist", "--ips", *GATE_IP.values(),
            "--log", "/tmp/egress.jsonl", "--allow", *ALLOW
        )
        docker("network", "connect", "--ip", GATE_IP["egress-closed"], "egress-closed", GATE)
        docker("start", GATE)
        for _ in range(40):
            if '"ready"' in docker("exec", GATE, "cat", "/tmp/egress.jsonl", check=False).stdout:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("the gate did not start")
        gate_ip = GATE_IP["egress-closed"]
        resolv = ROOT / "out" / "resolv-egress-closed.conf"
        resolv.write_text(f"nameserver {gate_ip}\noptions timeout:2 attempts:2\n")
        env = []
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env += ["-e", f"{key}=http://{gate_ip}:3128"]
        docker(
            "run", "-d", "--name", BOX, "--platform", PLATFORM, "--network", "egress-closed",
            "-v", f"{resolv}:/etc/resolv.conf:ro", *env, "-e", f"GATE={gate_ip}", IMAGE,
            "sleep", "infinity"
        )
        done = subprocess.run(
            ["docker", "exec", "-i", BOX, "python3", "-"], input=PROBE_CODE,
            capture_output=True, text=True, timeout=180
        )
        sandbox = json.loads(done.stdout.strip().splitlines()[-1]) if done.stdout.strip() else {
            "stderr": done.stderr[-2000:]
        }
        log = [
            json.loads(ln) for ln in
            docker("exec", GATE, "cat", "/tmp/egress.jsonl").stdout.splitlines() if ln.strip()
        ]
    finally:
        docker("rm", "-f", GATE, BOX, SITE, check=False)
    result = {
        "ran": time.strftime("%Y-%m-%d %H:%M:%S"), "allow": ALLOW, "sandbox": sandbox,
        "gate_log": [r for r in log if r.get("via") != "gate"],
    }
    OUT.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
