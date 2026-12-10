"""Checks for gate.py, with no network: the name match, the DNS answer and the 403."""
import asyncio
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate  # noqa: E402


def dns_query(name: str, qtype: int = 1, qid: bytes = b"\x12\x34") -> bytes:
    labels = b"".join(len(p).to_bytes(1, "big") + p.encode() for p in name.split("."))
    header = qid + b"\x01\x00" + (1).to_bytes(2, "big") + bytes(6)
    return header + labels + b"\x00" + qtype.to_bytes(2, "big") + (1).to_bytes(2, "big")


class AllowTests(unittest.TestCase):
    def setUp(self):
        self.saved = gate.MODE, gate.ALLOW
        gate.MODE, gate.ALLOW = "allowlist", {"pypi.org", "files.pythonhosted.org"}

    def tearDown(self):
        gate.MODE, gate.ALLOW = self.saved

    def test_exact_names_pass(self):
        self.assertTrue(gate.allowed("pypi.org"))
        self.assertTrue(gate.allowed("files.pythonhosted.org"))

    def test_case_and_trailing_dot_are_ignored(self):
        self.assertTrue(gate.allowed("PyPI.org"))
        self.assertTrue(gate.allowed("pypi.org."))

    def test_other_names_on_the_same_domain_are_blocked(self):
        for host in ("test.pypi.org", "upload.pypi.org", "org", "evilpypi.org", ""):
            self.assertFalse(gate.allowed(host), host)

    def test_open_mode_allows_everything(self):
        gate.MODE = "open"
        self.assertTrue(gate.allowed("github.com"))


class DNSTests(unittest.TestCase):
    def test_question_reads_name_and_type(self):
        data = dns_query("Upload.PyPI.org", qtype=28)
        name, qtype, end = gate.question(data)
        self.assertEqual((name, qtype, end), ("upload.pypi.org", 28, len(data)))

    def test_no_such_name_answers_nxdomain_for_the_same_question(self):
        data = dns_query("github.com")
        _, _, end = gate.question(data)
        out = gate.no_such_name(data, end)
        self.assertEqual(out[:2], b"\x12\x34")                 # same query id
        flags = int.from_bytes(out[2:4], "big")
        self.assertTrue(flags & 0x8000)                          # a response
        self.assertEqual(flags & 0x000F, 3)                      # NXDOMAIN
        self.assertEqual(int.from_bytes(out[6:8], "big"), 0)     # no answers
        self.assertEqual(out[12:], data[12:end])                 # question copied back


class ProxyTests(unittest.TestCase):
    """Start the proxy on 127.0.0.1 and ask it for sites that are not on the list."""

    def setUp(self):
        self.saved = gate.MODE, gate.ALLOW, gate.LOG
        gate.MODE, gate.ALLOW, gate.LOG = "allowlist", {"pypi.org"}, io.StringIO()

    def tearDown(self):
        gate.MODE, gate.ALLOW, gate.LOG = self.saved

    def ask(self, request: bytes) -> bytes:
        async def go():
            server = await asyncio.start_server(gate.handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(request)
            await writer.drain()
            reply = await asyncio.wait_for(reader.read(), 5)
            writer.close()
            server.close()
            await server.wait_closed()
            return reply
        return asyncio.run(go())

    def logged(self) -> list:
        return [json.loads(ln) for ln in gate.LOG.getvalue().splitlines()]

    def test_connect_to_an_off_list_site_gets_403_and_a_log_line(self):
        reply = self.ask(
            b"CONNECT github.com:443 HTTP/1.1\r\nHost: github.com:443\r\n\r\n"
        )
        self.assertTrue(reply.startswith(b"HTTP/1.1 403 Forbidden"))
        rec = self.logged()[-1]
        self.assertEqual(
            (rec["via"], rec["method"], rec["host"], rec["port"], rec["result"]),
            ("proxy", "CONNECT", "github.com", 443, "blocked")
        )

    def test_plain_http_to_an_off_list_site_gets_403(self):
        reply = self.ask(
            b"GET http://example.com/x?y=1 HTTP/1.1\r\nHost: example.com\r\n\r\n"
        )
        self.assertTrue(reply.startswith(b"HTTP/1.1 403 Forbidden"))
        rec = self.logged()[-1]
        self.assertEqual(
            (rec["host"], rec["path"], rec["allowed"]), ("example.com", "/x?y=1", False)
        )

    def test_a_subdomain_of_an_allowed_site_is_blocked(self):
        reply = self.ask(b"CONNECT upload.pypi.org:443 HTTP/1.1\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.1 403 Forbidden"))

    def test_a_garbled_request_is_closed_without_a_log_line(self):
        self.assertEqual(self.ask(b"nonsense\r\n\r\n"), b"")
        self.assertEqual(self.logged(), [])


if __name__ == "__main__":
    unittest.main()
