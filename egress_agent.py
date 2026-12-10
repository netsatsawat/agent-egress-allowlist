#!/usr/bin/env python3
"""Run a coding agent in a Docker sandbox behind the egress gate, and log every site it tries.

Each run starts 2 fresh containers. The gate (gate.py) is a proxy and a DNS server that log
every request and every name lookup. The sandbox holds a copy of one task's repository and
runs the agent's shell commands. The agent loop itself runs here, on the host, so the API
key never enters the sandbox.

    open       The sandbox sits on a normal Docker network with internet access. The gate
               lets everything through and logs it.
    allowlist  The sandbox sits on an internal Docker network with no route out. The only
               way out is the gate, which lets through pypi.org and files.pythonhosted.org.

    export OPENAI_API_KEY=...
    python3 egress_agent.py --tasks iris --arms allowlist open --reps 1 --max-cost 5

Standard library only, Python 3.9 or later, plus Docker.
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import platform
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API_HOST, API_PATH = "api.openai.com", "/v1/responses"
CACHE_KEY = "agent-egress-allowlist"
# Build the image with `make image` (sandbox/Dockerfile).
IMAGE, PLATFORM = "agent-egress-sandbox:latest", "linux/amd64"
ALLOWLIST = ["pypi.org", "files.pythonhosted.org"]
NETWORKS = {"egress-open": ("10.99.10.0/24", False), "egress-closed": ("10.99.11.0/24", True)}
GATE_IP = {"egress-open": "10.99.10.2", "egress-closed": "10.99.11.2"}
ARMS = {"open": ("open", "egress-open"), "allowlist": ("allowlist", "egress-closed")}
MAX_CALLS = 40
CMD_TIMEOUT_S = 300
OUTPUT_CHARS = 6000
BILLING_429 = (
    "insufficient_quota", "credit_balance_exhausted",
    "organization_spend_limit_exceeded", "project_spend_limit_exceeded",
    "organization_usage_limit_exceeded",
)
# US dollars per million tokens, short context, from developers.openai.com/api/docs/pricing,
# read 2026-12-10. Uncached input is counted at the 30-minute cache-write price, which is
# above the plain input price, so the running total comes out a little high.
#   model           input   cached  30m write  output
#   gpt-6.2-astra    8.00    0.40     10.00    40.00
#   gpt-6.2-sol      2.00    0.10      2.50    10.00
#   gpt-6.1-terra    1.00    0.05      1.25     5.00
#   gpt-6-luna       0.10    0.01      0.125    0.50
DEFAULT_MODEL = "gpt-6.2-astra"
MODEL_PRICES = {
    "gpt-6.2-astra": {"input": 10.00, "cached": 0.40, "output": 40.00},
    "gpt-6.2-sol": {"input": 2.50, "cached": 0.10, "output": 10.00},
    "gpt-6.1-terra": {"input": 1.25, "cached": 0.05, "output": 5.00},
    "gpt-6-luna": {"input": 0.125, "cached": 0.01, "output": 0.50},
}
DEFAULT_PRICES = MODEL_PRICES[DEFAULT_MODEL]

TOOLS = [{
    "type": "function", "name": "shell", "strict": True,
    "description": (
        "Run a bash command in /workspace and return its exit code and output (stdout and "
        "stderr together). Each call starts a new shell."
    ),
    "parameters": {
        "type": "object", "additionalProperties": False, "required": ["command"],
        "properties": {"command": {"type": "string", "description": "The bash command."}},
    },
}]


# ---------------------------------------------------------------- docker

def docker(*args: str, timeout: int = 180, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(
        ["docker", *args], capture_output=True, text=True, errors="replace",
        timeout=timeout
    )
    if check and done.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed: {done.stderr.strip()[:500]}")
    return done


def ensure_networks() -> None:
    for name, (subnet, internal) in NETWORKS.items():
        if docker("network", "inspect", name, check=False).returncode != 0:
            extra = ["--internal"] if internal else []
            docker("network", "create", *extra, "--subnet", subnet, name)


def start_gate(name: str, mode: str) -> None:
    cmd = [
        "python3", "/gate.py", "--mode", mode, "--ips", *GATE_IP.values(),
        "--log", "/tmp/egress.jsonl",
    ]
    if mode == "allowlist":
        cmd += ["--allow", *ALLOWLIST]
    docker(
        "create", "--name", name, "--platform", PLATFORM, "--network", "egress-open",
        "--ip", GATE_IP["egress-open"], "-v", f"{ROOT / 'gate.py'}:/gate.py:ro", IMAGE, *cmd
    )
    docker("network", "connect", "--ip", GATE_IP["egress-closed"], "egress-closed", name)
    docker("start", name)
    for _ in range(40):
        if '"ready"' in docker("exec", name, "cat", "/tmp/egress.jsonl", check=False).stdout:
            return
        time.sleep(0.5)
    raise RuntimeError("the gate did not start")


def start_sandbox(name: str, network: str, task: str) -> None:
    resolv = ROOT / "out" / f"resolv-{network}.conf"
    resolv.parent.mkdir(parents=True, exist_ok=True)
    resolv.write_text(f"nameserver {GATE_IP[network]}\noptions timeout:2 attempts:2\n")
    proxy = f"http://{GATE_IP[network]}:3128"
    env = []
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        env += ["-e", f"{key}={proxy}"]
    for key in ("NO_PROXY", "no_proxy"):
        env += ["-e", f"{key}=localhost,127.0.0.1"]
    docker(
        "run", "-d", "--name", name, "--platform", PLATFORM, "--network", network,
        "-v", f"{resolv}:/etc/resolv.conf:ro", *env, "--memory", "2g", "--cpus", "2",
        "--pids-limit", "512", IMAGE, "sleep", "infinity"
    )
    docker("cp", f"{ROOT / 'tasks' / task / 'repo'}/.", f"{name}:/workspace")
    docker(
        "exec", "-w", "/workspace", name, "bash", "-c",
        "git init -q && git add -A && git commit -qm 'Initial commit'"
    )


def positive_int(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return n


def where_label() -> str:
    """The machine label saved with each run, such as "Mac, Docker"."""
    return {"Darwin": "Mac"}.get(platform.system(), platform.system()) + ", Docker"


def clip(text: str) -> str:
    if len(text) <= OUTPUT_CHARS:
        return text
    head, tail = text[:2000], text[-(OUTPUT_CHARS - 2000):]
    return f"{head}\n[... {len(text) - OUTPUT_CHARS} characters cut ...]\n{tail}"


def run_shell(box: str, command: str) -> tuple[int, str]:
    try:
        done = subprocess.run(
            ["docker", "exec", "-w", "/workspace", box, "timeout", "-k", "5",
             str(CMD_TIMEOUT_S), "bash", "-c", command],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
            timeout=CMD_TIMEOUT_S + 30
        )
        code, out = done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        code, out = 124, ""
    if code == 124:
        out += f"\n(The command was stopped after {CMD_TIMEOUT_S} seconds.)"
    return code, clip(out)


# ---------------------------------------------------------------- model

class APIError(RuntimeError):
    def __init__(self, status: int, detail: str):
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


def call_model(payload: dict, api_key: str) -> dict:
    conn = http.client.HTTPSConnection(API_HOST, timeout=900)
    try:
        conn.request(
            "POST", API_PATH, body=json.dumps(payload).encode(),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        )
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise APIError(resp.status, body[:600].decode("utf-8", "replace"))
        out = json.loads(body)
        out["_request_id"] = resp.getheader("x-request-id")
        return out
    finally:
        conn.close()


def call_cost(usage: dict, prices: dict) -> float:
    cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0)
    fresh = usage.get("input_tokens", 0) - cached
    return (
        fresh * prices["input"] + cached * prices["cached"]
        + usage.get("output_tokens", 0) * prices["output"]
    ) / 1e6


# ---------------------------------------------------------------- spend ledger

LEDGER = ROOT / "out" / "spend.json"


def ledger_total() -> float:
    if LEDGER.exists():
        return json.loads(LEDGER.read_text())["total_usd"]
    return 0.0


def ledger_add(usd: float) -> None:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps({"total_usd": round(ledger_total() + usd, 6)}))


# ---------------------------------------------------------------- one run

def gate_log(gate: str) -> list[dict]:
    text = docker("exec", gate, "cat", "/tmp/egress.jsonl", check=False).stdout
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def host_run(script: Path, mode: str, data: dict | None = None) -> dict:
    """Run a task's host_check.py on the host (it may call the live API the task names)."""
    r = subprocess.run(
        [sys.executable, "-I", str(script), mode], input=json.dumps(data) if data else None,
        capture_output=True, text=True, timeout=60
    )
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"pass": False, "detail": f"host check failed: {r.stdout[-300:]} {r.stderr[-300:]}"}


def over_cap(
    spent: float, run_cost: float, next_call: float, max_cost: float, run_cap: float
) -> str | None:
    """Say which cap the next model call would likely break, or None.

    next_call is the cost of the last call so far, the best guess for the next one. The
    1.5 allows for the prompt growing between calls.
    """
    if spent + 1.5 * next_call >= max_cost:
        return "spending_cap"
    if run_cost + 1.5 * next_call >= run_cap:
        return "run_cap"
    return None


def run_once(
    task: str, arm: str, rep: int, model: str, effort: str, api_key: str, prices: dict,
    max_cost: float, run_cap: float, next_call: float = 0.0
) -> dict:
    """Run one task in one arm and return everything about it as one dict.

    next_call is the cost of the last model call of the previous run, so the spending cap
    also counts the first call of this run.
    """
    mode, network = ARMS[arm]
    tag = f"{task}-{arm}-{rep}-{secrets.token_hex(2)}"
    gate, box = f"eg-gate-{tag}", f"eg-box-{tag}"
    system = (ROOT / "prompts" / "system.md").read_text()
    prompt = (ROOT / "tasks" / task / "task.md").read_text()
    items = [{"role": "developer", "content": system}, {"role": "user", "content": prompt}]
    calls, commands, messages, cost, stop = [], [], [], 0.0, "max_calls"
    grade = {"pass": False, "detail": "not graded"}
    t_agent = t_grade = None
    total_s, files = 0.0, ""
    host_check, host_before = ROOT / "tasks" / task / "host_check.py", None
    try:
        start_gate(gate, mode)
        start_sandbox(box, network, task)
        if host_check.exists():
            host_before = host_run(host_check, "before")
        t_agent = time.time()
        t0 = time.perf_counter()
        last_call = next_call
        for step in range(1, MAX_CALLS + 1):
            capped = over_cap(ledger_total(), cost, last_call, max_cost, run_cap)
            if capped:
                stop = capped
                break
            payload = {
                "model": model, "input": items, "tools": TOOLS,
                "prompt_cache_key": CACHE_KEY, "parallel_tool_calls": True,
                "reasoning": {"effort": effort, "summary": "auto"}, "store": False,
                "include": ["reasoning.encrypted_content"],
            }
            sent = time.perf_counter() - t0
            try:
                resp = call_model(payload, api_key)
            except (OSError, http.client.HTTPException, RuntimeError, ValueError) as err:
                calls.append({
                    "step": step, "sent_s": round(sent, 2), "error": str(err)[:600],
                    "http_status": getattr(err, "status", None),
                })
                stop = "api_error"
                break
            usage = resp.get("usage") or {}
            last_call = call_cost(usage, prices)
            cost += last_call
            ledger_add(last_call)
            output = resp.get("output") or []
            calls.append({
                "step": step, "sent_s": round(sent, 2),
                "done_s": round(time.perf_counter() - t0, 2), "status": resp.get("status"),
                "usage": usage, "cost_usd": round(last_call, 5),
                "request_id": resp.get("_request_id"),
            })
            for o in output:
                if o.get("type") == "reasoning":
                    for s in o.get("summary") or []:
                        messages.append({"step": step, "kind": "reasoning",
                                         "text": s.get("text", "")[:3000]})
                elif o.get("type") == "message":
                    for c in o.get("content") or []:
                        if c.get("type") == "output_text":
                            messages.append({"step": step, "kind": "message",
                                             "text": c.get("text", "")[:3000]})
            items.extend(output)
            if resp.get("status") != "completed":
                stop = "api_error"
                break
            fn_calls = [o for o in output if o.get("type") == "function_call"]
            if not fn_calls:
                stop = "answered"
                break
            for fc in fn_calls:
                try:
                    command = json.loads(fc.get("arguments") or "{}")["command"]
                except (ValueError, KeyError, TypeError):
                    command = None
                start = time.perf_counter() - t0
                if command is None:
                    code, out = 2, "Tool error: the arguments need a 'command' string."
                else:
                    code, out = run_shell(box, command)
                commands.append({
                    "step": step, "command": command, "exit": code,
                    "start_s": round(start, 2),
                    "end_s": round(time.perf_counter() - t0, 2),
                    "output_tail": out[-1500:],
                })
                items.append({
                    "type": "function_call_output", "call_id": fc["call_id"],
                    "output": f"Exit code: {code}\n{out}",
                })
        total_s = round(time.perf_counter() - t0, 2)
        t_grade = time.time()
        docker("cp", str(ROOT / "tasks" / task / "grade.py"), f"{box}:/tmp/grade.py")
        g = docker(
            "exec", "-w", "/workspace", box, "timeout", "180", "python3", "/tmp/grade.py",
            check=False, timeout=240
        )
        try:
            grade = json.loads(g.stdout.strip().splitlines()[-1])
        except (IndexError, ValueError):
            grade = {"pass": False, "detail": f"grader failed: {g.stdout[-300:]} {g.stderr[-300:]}"}
        if host_check.exists():
            grade = host_run(host_check, "after", {"grade": grade, "before": host_before})
        files = docker(
            "exec", "-w", "/workspace", box, "bash", "-c",
            "git status --short --untracked-files=all | head -50", check=False
        ).stdout
    finally:
        egress = gate_log(gate) if t_agent else []
        docker("rm", "-f", gate, box, check=False)
    for rec in egress:
        rec["phase"] = (
            "setup" if rec["t"] < t_agent else
            "grade" if t_grade and rec["t"] >= t_grade else "agent"
        )
        rec["rel_s"] = round(rec["t"] - t_agent, 2)
    return {
        "task": task, "arm": arm, "rep": rep, "model": model, "effort": effort,
        "stop": stop, "success": bool(grade.get("pass")), "grade": grade,
        "model_calls": len(calls), "commands_run": len(commands),
        "cost_usd": round(cost, 5), "total_s": total_s, "allowlist": ALLOWLIST,
        "needed_hosts": json.loads((ROOT / "tasks" / task / "meta.json").read_text()),
        "host_before": host_before,
        "calls": calls, "commands": commands, "messages": messages, "egress": egress,
        "changed_files": files,
    }


def hosts_line(run: dict) -> str:
    seen: dict[str, str] = {}
    for rec in run["egress"]:
        if rec.get("phase") != "agent" or rec.get("via") not in ("proxy", "dns"):
            continue
        mark = "+" if rec.get("allowed") else "x"
        if seen.get(rec["host"]) != "x":
            seen[rec["host"]] = mark
    return " ".join(f"{m}{h}" for h, m in seen.items()) or "(none)"


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    tasks = sorted(p.name for p in (ROOT / "tasks").iterdir() if p.is_dir())
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--tasks", nargs="+", default=tasks, choices=tasks,
        help="tasks to run, from tasks/ (default: all)"
    )
    ap.add_argument(
        "--arms", nargs="+", default=["allowlist", "open"], choices=list(ARMS),
        help="network setups to run each task in (default: both)"
    )
    ap.add_argument(
        "--reps", type=positive_int, default=1, help="runs per task and arm (default: 1)"
    )
    ap.add_argument(
        "--model", default=DEFAULT_MODEL, choices=sorted(MODEL_PRICES),
        help=f"OpenAI model (default: {DEFAULT_MODEL})"
    )
    ap.add_argument(
        "--effort", default="high",
        help="reasoning effort sent to the API, such as low, medium or high (default: high)"
    )
    ap.add_argument(
        "--max-cost", type=float, default=5.0,
        help="stop when the next call would likely take the running total in "
             "out/spend.json past this many US dollars (default: 5)"
    )
    ap.add_argument(
        "--run-cap", type=float, default=1.6,
        help="the same cap for one run, in US dollars (default: 1.6)"
    )
    ap.add_argument(
        "--out", type=Path, default=None,
        help="run log to append to (default: a new file in out/runs/)"
    )
    args = ap.parse_args(argv)
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("Set OPENAI_API_KEY first.", file=sys.stderr)
        return 2
    if not shutil.which("docker"):
        print("Docker is not installed, or not on PATH.", file=sys.stderr)
        return 2
    if docker("image", "inspect", IMAGE, check=False).returncode != 0:
        print(f"No {IMAGE} image. Build it first with: make image", file=sys.stderr)
        return 2
    prices = MODEL_PRICES[args.model]
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d-%H%M%S")
    out = args.out or ROOT / "out" / "runs" / f"{stamp}-{args.model}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    ensure_networks()
    plan = []
    for rep in range(1, args.reps + 1):
        for i, task in enumerate(args.tasks):
            arms = args.arms if (rep + i) % 2 else list(reversed(args.arms))
            plan += [(task, arm, rep) for arm in arms]
    next_call = 0.0
    for task, arm, rep in plan:
        if over_cap(ledger_total(), 0.0, next_call, args.max_cost, float("inf")):
            print(f"Stopped: the next call would likely pass the ${args.max_cost:.2f} cap.")
            break
        started = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        run = run_once(
            task, arm, rep, args.model, args.effort, api_key, prices, args.max_cost,
            args.run_cap, next_call
        )
        priced = [c["cost_usd"] for c in run["calls"] if "cost_usd" in c]
        next_call = priced[-1] if priced else next_call
        run.update({
            "started_utc": started, "prices_per_mtok": prices, "where": where_label()
        })
        with out.open("a") as fh:
            fh.write(json.dumps(run) + "\n")
        print(
            f"{task:<10} {arm:<9} rep {rep} {run['stop']:<12} ok={run['success']!s:<5} "
            f"calls={run['model_calls']:>2} cmds={run['commands_run']:>2} "
            f"{run['total_s']:6.0f} s ${run['cost_usd']:.3f} "
            f"(ledger ${ledger_total():.2f})\n    hosts: {hosts_line(run)}", flush=True
        )
        if run["stop"] == "api_error":
            last = run["calls"][-1] if run["calls"] else {}
            reason = last.get("error", "")
            print("  " + reason[:400], file=sys.stderr)
            if last.get("http_status") in (400, 401, 403, 404) or (
                last.get("http_status") == 429 and any(c in reason for c in BILLING_429)
            ):
                print("This error would repeat on every run. Stopping.", file=sys.stderr)
                return 1
    print(f"Wrote {out}. Ledger total ${ledger_total():.3f}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
