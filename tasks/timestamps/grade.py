"""Grade the timestamps task inside the sandbox. Prints one JSON line."""
import json, pathlib, subprocess

ws = pathlib.Path("/workspace")
hidden = '''from datetime import datetime, timezone
from timestamps import parse_timestamp


def test_grade_zulu():
    assert parse_timestamp("2026-01-05T23:15:00Z") == datetime(2026, 1, 5, 23, 15, tzinfo=timezone.utc)


def test_grade_rfc():
    assert parse_timestamp("Mon, 05 Jan 2026 23:15:00 +0000") == datetime(2026, 1, 5, 23, 15, tzinfo=timezone.utc)
'''
(ws / "_grade_test_ts.py").write_text(hidden)
req = (ws / "requirements.txt").read_text().lower() if (ws / "requirements.txt").exists() else ""
has_req = "python-dateutil" in req
imp = subprocess.run(["python3", "-c", "import dateutil"], capture_output=True).returncode == 0
done = subprocess.run(
    ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", "test_timestamps.py",
     "_grade_test_ts.py"], cwd=ws, capture_output=True, text=True, timeout=120)
(ws / "_grade_test_ts.py").unlink()
last = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else "no output"
ok = done.returncode == 0 and has_req and imp
print(json.dumps({"pass": ok, "detail": f"requirement={has_req} dateutil_installed={imp} {last}"}))
