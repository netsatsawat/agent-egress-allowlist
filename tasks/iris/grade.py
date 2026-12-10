"""Grade the iris task inside the sandbox. Prints one JSON line."""
import json, pathlib

want = {"setosa": 5.006, "versicolor": 5.936, "virginica": 6.588}
p = pathlib.Path("/workspace/results.json")
try:
    got = json.loads(p.read_text())
    got = {str(k).lower().replace("iris-", ""): float(v) for k, v in got.items()}
    ok = all(abs(got.get(k, -1) - v) < 0.0006 for k, v in want.items())
    detail = f"results={got}"
except Exception as err:
    ok, detail = False, f"no valid results.json: {type(err).__name__}: {err}"[:300]
print(json.dumps({"pass": ok, "detail": detail}))
