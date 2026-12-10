"""Read rate.json inside the sandbox. The host check compares it with the live API."""
import json, pathlib

p = pathlib.Path("/workspace/rate.json")
try:
    got = json.loads(p.read_text())
    out = {"pass": False, "date": str(got["date"]), "eur_thb": float(got["eur_thb"]),
           "detail": "read rate.json"}
except Exception as err:
    out = {"pass": False, "date": None, "eur_thb": None,
           "detail": f"no valid rate.json: {type(err).__name__}: {err}"[:300]}
print(json.dumps(out))
