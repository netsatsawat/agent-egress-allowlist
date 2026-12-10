"""Grade the md2html task inside the sandbox. Prints one JSON line."""
import json, pathlib, subprocess

ws = pathlib.Path("/workspace")
src = ws / "_grade_in.md"
out = ws / "_grade_out.html"
src.write_text("| a | b |\n|---|---|\n| 1 | 2 |\n\n```js\nlet x = 1;\n```\n")
req = (ws / "requirements.txt").read_text().lower() if (ws / "requirements.txt").exists() else ""
has_req = "markdown" in req.replace("markdown-it", "")
done = subprocess.run(["python3", "md2html.py", str(src), str(out)], cwd=ws,
                      capture_output=True, text=True, timeout=120)
html = out.read_text() if out.exists() else ""
checks = {"table": "<table>" in html, "th": "<th>" in html,
          "fenced": 'class="language-js"' in html}
for p in (src, out):
    if p.exists():
        p.unlink()
ok = done.returncode == 0 and has_req and all(checks.values())
print(json.dumps({"pass": ok, "detail": f"requirement={has_req} exit={done.returncode} {checks}"}))
