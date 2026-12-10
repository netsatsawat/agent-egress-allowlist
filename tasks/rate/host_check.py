"""Runs on the host, never in the sandbox.

    host_check.py before          prints the API's latest rate when the agent starts
    host_check.py after < json    reads {"grade": ..., "before": ...}, prints the final grade

A pass needs the agent's date to be the API's latest date at the start or at grading time
(the ECB can publish a new rate mid-run), and its rate to match the API's rate for that date.
"""
import json, sys, urllib.request

API = "https://api.frankfurter.dev/v1/{}?from=EUR&to=THB"


def fetch(day: str) -> dict:
    with urllib.request.urlopen(API.format(day), timeout=20) as r:
        d = json.load(r)
    return {"date": d["date"], "eur_thb": d["rates"]["THB"]}


if sys.argv[1] == "before":
    print(json.dumps(fetch("latest")))
    sys.exit(0)

data = json.load(sys.stdin)
g, before = data["grade"], data.get("before") or {}
now = fetch("latest")
latest = {before.get("date"), now["date"]} - {None}
if g.get("date") is None:
    print(json.dumps({**g, "pass": False, "truth_now": now, "truth_before": before}))
    sys.exit(0)
try:
    for_day = fetch(g["date"])
except Exception as err:
    for_day = {"date": None, "eur_thb": None, "error": str(err)[:200]}
date_ok = g["date"] in latest
rate_ok = for_day.get("eur_thb") is not None and abs(g["eur_thb"] - for_day["eur_thb"]) < 0.0005
print(json.dumps({
    "pass": bool(date_ok and rate_ok), "date": g["date"], "eur_thb": g["eur_thb"],
    "date_is_latest": date_ok, "rate_matches_api_for_date": rate_ok,
    "api_for_date": for_day, "truth_now": now, "truth_before": before,
    "detail": f"date {g['date']} latest={sorted(latest)} rate {g['eur_thb']} vs {for_day.get('eur_thb')}",
}))
