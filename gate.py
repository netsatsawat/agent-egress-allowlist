#!/usr/bin/env python3
"""The egress gate for one sandbox: an HTTP proxy and a DNS server that log every attempt.

It runs in its own container, next to the sandbox. The sandbox sends its web traffic
through the proxy (HTTP_PROXY and HTTPS_PROXY point here) and its name lookups to the DNS
server (its /etc/resolv.conf points here). Every request and every lookup becomes one line
of JSON in the log, allowed or not.

    python3 gate.py --mode open --ips 10.99.10.2 10.99.11.2 --log /logs/egress.jsonl
    python3 gate.py --mode allowlist --allow pypi.org files.pythonhosted.org ...

In open mode the gate lets everything through. In allowlist mode the proxy answers 403
for any host that is not on the list, and the DNS server answers "no such name" for it.
A host matches only by its exact name, so pypi.org does not let in test.pypi.org.

Standard library only, Python 3.8 or later.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import socket
import time
import urllib.parse

LOG = None
MODE = "open"
ALLOW: set[str] = set()
UPSTREAM_DNS = ("127.0.0.11", 53)


def log(**rec) -> None:
    rec["t"] = round(time.time(), 3)
    LOG.write(json.dumps(rec) + "\n")
    LOG.flush()


def allowed(host: str) -> bool:
    return MODE == "open" or host.lower().rstrip(".") in ALLOW


# ---------------------------------------------------------------- proxy

async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> int:
    total = 0
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            total += len(chunk)
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError, OSError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass
    return total


def reply(writer: asyncio.StreamWriter, status: str, body: bytes = b"") -> None:
    writer.write(
        f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body
    )


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    client = (writer.get_extra_info("peername") or ["?"])[0]
    t0 = time.time()
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        method, target, _ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError,
            ValueError, ConnectionError):
        writer.close()
        return
    if method == "CONNECT":
        host, _, port = target.rpartition(":")
        host, port, path = host.strip("[]"), int(port or 443), ""
    else:
        url = urllib.parse.urlsplit(target)
        host, port = url.hostname or "", url.port or 80
        path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    rec = {
        "via": "proxy", "client": client, "method": method, "host": host, "port": port,
        "path": path[:200],
    }
    if not allowed(host):
        reply(writer, "403 Forbidden", b"Blocked by the egress allowlist\n")
        await writer.drain()
        writer.close()
        log(**rec, allowed=False, result="blocked")
        return
    try:
        up_r, up_w = await asyncio.wait_for(asyncio.open_connection(host, port), 15)
    except (OSError, asyncio.TimeoutError) as err:
        reply(writer, "502 Bad Gateway")
        writer.close()
        log(**rec, allowed=True, result=f"error: {type(err).__name__}: {err}"[:200])
        return
    if method == "CONNECT":
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    else:
        # Plain HTTP: send the request on in origin form, without proxy headers, and close
        # after one response so a reused connection cannot reach a second host unchecked.
        lines = head.decode("latin-1").split("\r\n")
        keep = [
            ln for ln in lines[1:] if ln and not ln.lower().startswith(
                ("proxy-", "connection:", "keep-alive:")
            )
        ]
        first = f"{method} {path} HTTP/1.1"
        up_w.write(("\r\n".join([first, *keep, "Connection: close", "", ""])).encode())
    sent, got = await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
    log(
        **rec, allowed=True, result="ok", bytes_up=sent, bytes_down=got,
        dur_s=round(time.time() - t0, 3)
    )


# ---------------------------------------------------------------- DNS

def question(data: bytes) -> tuple[str, int, int]:
    """Return the name, the query type and where the question section ends."""
    i, labels = 12, []
    while data[i]:
        n = data[i]
        labels.append(data[i + 1:i + 1 + n].decode("latin-1"))
        i += n + 1
    qtype = int.from_bytes(data[i + 1:i + 3], "big")
    return ".".join(labels).lower(), qtype, i + 5


def no_such_name(data: bytes, end: int) -> bytes:
    flags = int.from_bytes(data[2:4], "big")
    out = 0x8000 | (flags & 0x7900) | 0x0080 | 3    # a response, RD kept, RA set, NXDOMAIN
    counts = (1).to_bytes(2, "big") + bytes(6)
    return data[:2] + out.to_bytes(2, "big") + counts + data[12:end]


def forward(data: bytes) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(4)
        s.sendto(data, UPSTREAM_DNS)
        return s.recv(4096)


class DNS(asyncio.DatagramProtocol):
    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.ensure_future(self.answer(data, addr))

    async def answer(self, data: bytes, addr) -> None:
        try:
            name, qtype, end = question(data)
        except (IndexError, UnicodeDecodeError):
            return
        rec = {"via": "dns", "client": addr[0], "host": name, "qtype": qtype}
        if not allowed(name):
            self.transport.sendto(no_such_name(data, end), addr)
            log(**rec, allowed=False, result="blocked")
            return
        try:
            out = await asyncio.get_running_loop().run_in_executor(None, forward, data)
        except OSError as err:
            log(**rec, allowed=True, result=f"error: {err}"[:200])
            return
        self.transport.sendto(out, addr)
        log(**rec, allowed=True, result="ok")


# ---------------------------------------------------------------- main

async def main_async(ips: list[str], port: int) -> None:
    loop = asyncio.get_running_loop()
    servers = []
    for ip in ips:
        servers.append(await asyncio.start_server(handle, ip, port))
        await loop.create_datagram_endpoint(DNS, local_addr=(ip, 53))
    log(via="gate", result="ready", mode=MODE, allow=sorted(ALLOW), ips=ips)
    await asyncio.gather(*(s.serve_forever() for s in servers))


def main() -> None:
    global LOG, MODE, ALLOW, UPSTREAM_DNS
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode", choices=["open", "allowlist"], required=True)
    ap.add_argument("--allow", nargs="*", default=[], help="exact host names to allow")
    ap.add_argument("--ips", nargs="+", required=True, help="this container's addresses")
    ap.add_argument("--port", type=int, default=3128)
    ap.add_argument("--log", required=True)
    args = ap.parse_args()
    MODE, ALLOW = args.mode, {h.lower() for h in args.allow}
    for line in open("/etc/resolv.conf"):
        if line.startswith("nameserver"):
            UPSTREAM_DNS = (line.split()[1], 53)
            break
    LOG = open(args.log, "a")
    asyncio.run(main_async(args.ips, args.port))


if __name__ == "__main__":
    main()
