"""gate_cmd for scratch E2E repos (no .NET profile): gate.py (lint/scope) + a tiny python check per task.
Behaviour comes from the (parent) run.json "orch": {"e2e": {"checks": {"1": "<python>"}, "fail_once": [1], "always_fail": [2]}}.
Best-of mirrors have run.json parent_run -> the fail-once marker lives in the parent run's state dir.
usage: orch_gate.py <run_dir> <task> <repo> <tf_scripts>"""
import json
import subprocess
import sys
from pathlib import Path

run, task, repo, tf = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
parent = Path(meta.get("parent_run") or run)
pmeta = json.loads((parent / "run.json").read_text(encoding="utf-8"))
e2e = (pmeta.get("orch") or {}).get("e2e") or {"checks": {"1": "import calc; assert calc.mul(2, 3) == 6; assert calc.mul(-1, 4) == -4"},
                                               "always_fail": [2]}
g = subprocess.run([sys.executable, str(tf / "gate.py"), str(run), task], capture_output=True, text=True, encoding="utf-8", errors="replace")
rep = run / "reports" / f"gate-{task}.md"
base = rep.read_text(encoding="utf-8") if rep.is_file() else g.stdout + g.stderr
ok = g.returncode == 0
marker = parent / "state" / f"e2e-failed-once-{task}"
if int(task) in e2e.get("always_fail", []):
    cok, cout = False, "E2E forced failure: scratch gate always fails this task (exercises auto-retry -> E2)"
elif int(task) in e2e.get("fail_once", []) and not marker.exists():
    marker.write_text("1", encoding="utf-8")
    cok, cout = False, "E2E forced failure (fail-once): error CS0103: simulated compile error in the first attempt"
else:
    code = e2e.get("checks", {}).get(task, "print('no check')")
    c = subprocess.run([sys.executable, "-B", "-c", code + "\nprint('checks OK')"], cwd=repo, capture_output=True, text=True)
    cok, cout = c.returncode == 0, (c.stdout + c.stderr).strip()
ok = ok and cok
lines = base.splitlines()
body = [f"GATE: task #{task} — {'PASS' if ok else 'FAIL'}"] + lines[1:] + ["", f"### E2E check: {'OK' if cok else 'FAIL'}"] + \
       ["    " + l for l in cout.splitlines()[-15:]]
rep.parent.mkdir(parents=True, exist_ok=True)
rep.write_text("\n".join(body) + "\n", encoding="utf-8")
print("\n".join(body))
sys.exit(0 if ok else 1)
