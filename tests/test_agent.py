"""Checks for the parts of egress_agent.py that need no Docker and no API key."""
import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import egress_agent as ea  # noqa: E402


class CostTests(unittest.TestCase):
    def test_cached_input_is_priced_apart_from_fresh_input(self):
        usage = {"input_tokens": 1_000_000, "output_tokens": 100_000,
                 "input_tokens_details": {"cached_tokens": 600_000}}
        prices = {"input": 10.0, "cached": 0.4, "output": 40.0}
        # 400k fresh at $10, 600k cached at $0.40, 100k out at $40, per million tokens
        self.assertAlmostEqual(ea.call_cost(usage, prices), 4.0 + 0.24 + 4.0)

    def test_missing_usage_costs_nothing(self):
        self.assertEqual(ea.call_cost({}, ea.DEFAULT_PRICES), 0.0)

    def test_every_model_has_all_3_prices(self):
        for model, prices in ea.MODEL_PRICES.items():
            self.assertEqual(set(prices), {"input", "cached", "output"}, model)


class OutputTests(unittest.TestCase):
    def test_short_output_is_kept_whole(self):
        self.assertEqual(ea.clip("abc"), "abc")

    def test_long_output_keeps_head_and_tail(self):
        text = "h" * 3000 + "m" * 10000 + "t" * 3000
        out = ea.clip(text)
        self.assertTrue(out.startswith("h" * 2000))
        self.assertTrue(out.endswith("t" * 3000))
        self.assertIn(f"[... {len(text) - ea.OUTPUT_CHARS} characters cut ...]", out)


class HostsLineTests(unittest.TestCase):
    def test_a_blocked_site_stays_blocked_in_the_summary(self):
        run = {"egress": [
            {"phase": "setup", "via": "proxy", "host": "pypi.org", "allowed": True},
            {"phase": "agent", "via": "dns", "host": "github.com", "allowed": False},
            {"phase": "agent", "via": "proxy", "host": "pypi.org", "allowed": True},
            {"phase": "agent", "via": "proxy", "host": "github.com", "allowed": True},
            {"phase": "agent", "via": "gate", "host": "x", "allowed": True},
        ]}
        self.assertEqual(ea.hosts_line(run), "xgithub.com +pypi.org")

    def test_no_agent_traffic(self):
        self.assertEqual(ea.hosts_line({"egress": []}), "(none)")


class CapTests(unittest.TestCase):
    def test_no_cap_while_the_next_call_fits(self):
        self.assertIsNone(ea.over_cap(1.0, 0.1, 0.1, max_cost=5, run_cap=0.6))

    def test_the_spending_cap_counts_the_next_call(self):
        # 4.9 spent, and the last call cost 0.1: 4.9 + 1.5 * 0.1 passes 5.
        self.assertEqual(ea.over_cap(4.9, 0.0, 0.1, max_cost=5, run_cap=0.6), "spending_cap")

    def test_the_run_cap(self):
        self.assertEqual(ea.over_cap(1.0, 0.5, 0.1, max_cost=5, run_cap=0.6), "run_cap")

    def test_reps_must_be_1_or_more(self):
        self.assertEqual(ea.positive_int("3"), 3)
        with self.assertRaises(Exception):
            ea.positive_int("0")


class FakeResponse:
    def __init__(self, status: int, body: bytes):
        self.status, self.body = status, body

    def read(self) -> bytes:
        return self.body

    def getheader(self, name: str):
        return "req_123" if name == "x-request-id" else None


class FakeConnection:
    reply = FakeResponse(200, b"{}")

    def __init__(self, host, timeout=None):
        self.host = host

    def request(self, method, path, body=None, headers=None):
        self.sent = (method, path, headers)

    def getresponse(self):
        return self.reply

    def close(self):
        pass


class APITests(unittest.TestCase):
    def test_an_error_reply_raises_with_its_status(self):
        FakeConnection.reply = FakeResponse(429, b'{"error": {"code": "rate_limit"}}')
        with mock.patch.object(ea.http.client, "HTTPSConnection", FakeConnection):
            with self.assertRaises(ea.APIError) as caught:
                ea.call_model({"model": "m"}, "key")
        self.assertEqual(caught.exception.status, 429)
        self.assertIn("rate_limit", str(caught.exception))

    def test_a_good_reply_keeps_the_request_id(self):
        FakeConnection.reply = FakeResponse(200, b'{"status": "completed"}')
        with mock.patch.object(ea.http.client, "HTTPSConnection", FakeConnection):
            out = ea.call_model({"model": "m"}, "key")
        self.assertEqual(out, {"status": "completed", "_request_id": "req_123"})

    def test_main_stops_before_docker_when_there_is_no_key(self):
        with mock.patch.dict(ea.os.environ, {}, clear=True), \
                mock.patch.object(ea, "docker") as docker, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(ea.main([]), 2)
        docker.assert_not_called()
        self.assertIn("OPENAI_API_KEY", err.getvalue())


class SetupTests(unittest.TestCase):
    def test_every_task_has_what_a_run_reads(self):
        tasks = [p for p in (ea.ROOT / "tasks").iterdir() if p.is_dir()]
        self.assertEqual(len(tasks), 6)
        for t in tasks:
            for name in ("task.md", "meta.json", "grade.py"):
                self.assertTrue((t / name).exists(), f"{t.name}/{name}")
            self.assertTrue((t / "repo").is_dir(), f"{t.name}/repo")

    def test_the_allowlist_is_the_2_pypi_hosts(self):
        self.assertEqual(ea.ALLOWLIST, ["pypi.org", "files.pythonhosted.org"])


if __name__ == "__main__":
    unittest.main()
