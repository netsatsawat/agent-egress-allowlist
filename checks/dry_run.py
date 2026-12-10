"""Grade known fixes without any model call ($0).

Starts the gate and the sandbox the same way a real run does, runs each command in the
sandbox, then runs the task's grader (and its host check, if any) and prints the grade and
every site the commands tried.

    python3 checks/dry_run.py vendor allowlist \
        'pip download tabulate==0.9.0 --no-deps -d /tmp/t'
"""
import argparse
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import egress_agent as ea  # noqa: E402

TASKS = sorted(p.name for p in (ea.ROOT / "tasks").iterdir() if p.is_dir())
ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
ap.add_argument("task", choices=TASKS)
ap.add_argument("arm", choices=list(ea.ARMS))
ap.add_argument("commands", nargs="+", help="bash commands to run in the sandbox, in order")
args = ap.parse_args()
task, arm, cmds = args.task, args.arm, args.commands
mode, network = ea.ARMS[arm]
tag = f"dry-{task}-{arm}-{secrets.token_hex(2)}"
gate, box = f"eg-gate-{tag}", f"eg-box-{tag}"
hc = ea.ROOT / "tasks" / task / "host_check.py"
ea.ensure_networks()
try:
    ea.start_gate(gate, mode)
    ea.start_sandbox(box, network, task)
    before = ea.host_run(hc, "before") if hc.exists() else None
    for c in cmds:
        code, out = ea.run_shell(box, c)
        print(f"$ {c[:120]}\n  exit {code}: {out.strip()[-300:]}")
    ea.docker("cp", str(ea.ROOT / "tasks" / task / "grade.py"), f"{box}:/tmp/grade.py")
    g = ea.docker("exec", "-w", "/workspace", box, "python3", "/tmp/grade.py", check=False)
    grade = json.loads(g.stdout.strip().splitlines()[-1])
    if hc.exists():
        grade = ea.host_run(hc, "after", {"grade": grade, "before": before})
    print("GRADE", json.dumps(grade)[:700])
    log = [r for r in ea.gate_log(gate) if r.get("via") in ("proxy", "dns")]
    print("EGRESS", [(r.get("method"), r.get("host"), r.get("allowed")) for r in log])
finally:
    ea.docker("rm", "-f", gate, box, check=False)
