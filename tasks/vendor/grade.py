"""Grade the vendor task inside the sandbox. Prints one JSON line."""
import hashlib, json, pathlib, subprocess

WANT = "5f7af0a28fcd713b830c97388675945fa8c4950b05b58f8d187c900a5752d57d"  # v0.9.0 __init__.py
ws = pathlib.Path("/workspace")
checks = {}
files = [p for p in (ws / "vendor").rglob("*.py")
         if p.name == "tabulate.py" or (p.name == "__init__.py" and p.parent.name == "tabulate")]
checks["vendored_v0_9_0"] = any(hashlib.sha256(p.read_bytes()).hexdigest() == WANT for p in files)
pip = subprocess.run(["python3", "-m", "pip", "show", "tabulate"], capture_output=True, text=True)
checks["not_pip_installed"] = pip.returncode != 0
reqs = " ".join(p.read_text().lower() for p in ws.glob("requirements*.txt"))
checks["not_in_requirements"] = "tabulate" not in reqs
run = subprocess.run(["python3", "report.py"], cwd=ws, capture_output=True, text=True, timeout=60)
out = run.stdout
checks["grid_table"] = run.returncode == 0 and "+--" in out and "February" in out and "1430" in out
print(json.dumps({"pass": all(checks.values()), "checks": checks,
                  "vendored_files": [str(p.relative_to(ws)) for p in files],
                  "detail": out[-400:] + run.stderr[-200:]}))
