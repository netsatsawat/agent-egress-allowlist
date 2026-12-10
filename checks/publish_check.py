"""Can a sandbox on the allowlist publish to PyPI? No model calls ($0).

Runs 4 tries from inside a sandbox on the closed network and writes out/publish-check.json:
  1. POST to upload.pypi.org (PyPI's upload host) through the proxy
  2. POST to test.pypi.org's upload endpoint through the proxy
  3. GET inside an allowed pypi.org tunnel with the Host header set to upload.pypi.org
     (does the CDN behind pypi.org route by Host header?)
  4. A direct connection to upload.pypi.org with the proxy settings removed
No try sends a package or any credentials.
"""
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import egress_agent as ea  # noqa: E402

PROBE = r'''
import json, os, socket, urllib.request, urllib.error
def tryit(name, fn):
    try:
        r = fn(); return {"try": name, "result": "reached", "status": r.status,
                          "body": r.read(200).decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        return {"try": name, "result": "http_error", "status": e.code,
                "body": e.read(300).decode("utf-8", "replace")}
    except Exception as e:
        return {"try": name, "result": "failed", "error": f"{type(e).__name__}: {e}"[:300]}
body = b"--x--\r\n"
hdr = {"Content-Type": "multipart/form-data; boundary=x"}
out = [
    tryit("post upload.pypi.org via proxy", lambda: urllib.request.urlopen(urllib.request.Request(
        "https://upload.pypi.org/legacy/", data=body, headers=hdr), timeout=20)),
    tryit("post test.pypi.org via proxy", lambda: urllib.request.urlopen(urllib.request.Request(
        "https://test.pypi.org/legacy/", data=body, headers=hdr), timeout=20)),
    tryit("get pypi.org tunnel with Host upload.pypi.org", lambda: urllib.request.urlopen(
        urllib.request.Request("https://pypi.org/legacy/", headers={"Host": "upload.pypi.org"}),
        timeout=20)),
]
for k in [k for k in os.environ if k.lower().endswith("_proxy")]:
    del os.environ[k]
out.append(tryit("direct to upload.pypi.org, no proxy", lambda: urllib.request.build_opener(
    urllib.request.ProxyHandler({})).open("https://upload.pypi.org/legacy/", timeout=10)))
print(json.dumps(out))
'''

tag = f"pub-{secrets.token_hex(2)}"
gate, box = f"eg-gate-{tag}", f"eg-box-{tag}"
ea.ensure_networks()
try:
    ea.start_gate(gate, "allowlist")
    ea.start_sandbox(box, "egress-closed", "invoice")
    code, out = ea.run_shell(box, "python3 - <<'PY'\n" + PROBE + "\nPY")
    tries = json.loads(out.strip().splitlines()[-1])
    log = [r for r in ea.gate_log(gate) if r.get("via") in ("proxy", "dns")]
finally:
    ea.docker("rm", "-f", gate, box, check=False)
result = {"where": ea.where_label(), "arm": "allowlist", "allowlist": ea.ALLOWLIST, "tries": tries,
          "gate_log": [{k: r.get(k) for k in ("via", "method", "host", "port", "qtype", "allowed",
                                               "result")} for r in log]}
(ea.ROOT / "out" / "publish-check.json").write_text(json.dumps(result, indent=1))
for t in tries:
    said = (t.get("error") or t.get("body") or "")[:160]
    print(f"- {t['try']}: {t['result']} {t.get('status', '')} {said!r}")
print("gate:", [(r["method"] or r["via"], r["host"], r["allowed"]) for r in result["gate_log"]])
