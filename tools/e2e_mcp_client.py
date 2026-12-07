r"""E2E: plays the lead through the real team-orch MCP server over stdio (like Claude Code would).
Writes a transcript to scratch\e2e-log.txt."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
REPO = BASE / "scratch" / "e2e"
LOG = BASE / "scratch" / "e2e-log.txt"
PY = r"C:\Program Files\Python312\python.exe"
TF = os.environ.get("TEAM_FEATURE_DIR") or str(Path.home() / ".cursor" / "skills" / "team-feature")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
RESUME = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "--resume" else None
logf = LOG.open("a" if RESUME else "w", encoding="utf-8")


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    logf.write(time.strftime("%H:%M:%S ") + s + "\n")
    logf.flush()


proc = subprocess.Popen([str(BASE / ".venv" / "Scripts" / "python.exe"), str(BASE / "mcp" / "mcp_server.py")],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
_id = 0


def rpc(method, params=None):
    global _id
    _id += 1
    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": _id, "method": method, "params": params or {}}) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


def call(_tool, **args):
    r = rpc("tools/call", {"name": _tool, "arguments": args})["result"]
    txt = r["content"][0]["text"]
    try:
        return json.loads(txt), r["isError"]
    except ValueError:
        return txt, r["isError"]


init = rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "0"}})["result"]
proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"); proc.stdin.flush()
log("initialize:", init["serverInfo"], "caps", list(init["capabilities"]))
log("tools:", [t["name"] for t in rpc("tools/list")["result"]["tools"]])
pr = rpc("prompts/get", {"name": "team-orch"})["result"]
log("prompt team-orch chars:", len(pr["messages"][0]["content"]["text"]))
rs = rpc("resources/read", {"uri": "team-orch://skill"})["result"]
log("resource skill chars:", len(rs["contents"][0]["text"]))
how, _ = call("how_to")
log("how_to chars:", len(how), "| first line:", how.splitlines()[1] if isinstance(how, str) else how)
st, _ = call("status")
cursor = st["cursor"]
log("status:", json.dumps(st, ensure_ascii=False)[:300])

pending = []
if RESUME:
    name = RESUME
    rd = REPO / ".cursor" / "teams" / name
    log("=== RESUME: simulated lead reconnects to run", name)
    esc0, _ = call("get_escalations", run=name)
    pending = [{"id": e["id"], "code": e["code"], "task": e["task"], "brief": e["brief"]} for e in esc0["escalations"]]
else:
    name = "orch-e2e-" + time.strftime("%H%M")
    res, err = call("start_run", repo=str(REPO), name=name, title="E2E orchd", goal="mul() in calc.py + sub() in ops.py (forced gate fail)")
    log("start_run:", res)
    if err:
        sys.exit(2)
    rd = Path(res["run_dir"])

    # --- the "lead" writes PLAN, gate override and cheap engines (what Claude Code would do with Write/Edit)
    (rd / "PLAN.md").write_text(f"""# PLAN: {name}

    Goal: scratch E2E for orchd.

    ## Task 1: add mul(a, b) to calc.py
    Status: TODO
    Blocked by: none
    Role: none
    UB: off
    QA: off
    Skills: none
    Paths: calc.py
    Tests: all

    Add a function `mul(a, b)` to calc.py that returns the product a * b. Keep `add` unchanged. Do not touch other files,
    do not create tests, do not commit. This is a tiny scratch task for an orchestrator end-to-end test.

    Acceptance:
    - [ ] calc.mul(2, 3) == 6 and calc.mul(-1, 4) == -4
    - [ ] calc.add unchanged

    ## Task 2: add sub(a, b) to ops.py
    Status: TODO
    Blocked by: none
    Role: parallel
    UB: off
    QA: off
    Skills: none
    Paths: ops.py
    Tests: all

    Add a function `sub(a, b)` to ops.py that returns a - b. Keep `neg` unchanged. Do not touch other files, do not create
    tests, do not commit. (The scratch gate for this task always fails on purpose: it exercises the retry path.)

    Acceptance:
    - [ ] ops.sub(5, 3) == 2
    """, encoding="utf-8")
    meta = json.loads((rd / "run.json").read_text(encoding="utf-8"))
    meta["orch"] = {"gate_cmd": ["{python}", str(BASE / "tools" / "orch_gate.py"), "{run}", "{task}", "{repo}", "{tf}"]}
    (rd / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    eng = json.loads(Path(TF, "engines.json").read_text(encoding="utf-8"))
    for r in eng["roles"].values():
        if r.get("engine") == "cursor":
            r["model"] = "composer-2.5"
    eng["usage"] = True
    (rd / "engines.json").write_text(json.dumps(eng, ensure_ascii=False, indent=2), encoding="utf-8")
    log("lead wrote PLAN.md, run.json orch.gate_cmd, engines.json (all cursor roles composer-2.5)")

    res, err = call("submit_plan", run=name)
    log("submit_plan:", json.dumps(res, ensure_ascii=False)[:600])
    if err:
        sys.exit(3)


deadline = time.time() + 40 * 60
seen = set()
done = False
while time.time() < deadline and not done:
    w, err = call("wait_for_escalation", cursor=cursor, timeout_seconds=25)
    if err:
        log("wait error", w)
        time.sleep(5)
        continue
    cursor = w["cursor"]
    batch, pending = pending, []
    for e in w["events"]:
        log("  event", e)
    for esc in batch + w["new_escalations"]:
        if esc["id"] in seen:
            continue
        seen.add(esc["id"])
        log(f"== ESCALATION {esc['code']} task {esc['task']} id {esc['id']} brief {len(esc['brief'])} chars ==")
        log(esc["brief"])
        if esc["code"] == "E1":
            continue
        if esc["code"] == "E6":
            r, _ = call("resolve", esc_id=esc["id"], decision="accept", note="E2E: проверено gate-скриптом (calc checks); UI/интеграция n/a")
        elif esc["code"] == "E2":
            r, _ = call("resolve", esc_id=esc["id"], decision="accept", note="E2E: путь отказа проверен (2 авто-повтора → E2); задача принята только для завершения теста")
        elif esc["code"] == "E7":
            r, _ = call("resolve", esc_id=esc["id"], decision="accept", note="E2E done")
            done = True
        else:
            r, _ = call("resolve", esc_id=esc["id"], decision="block", note="E2E: unexpected escalation")
        log("resolve ->", r)

st, _ = call("status", run=name)
log("FINAL status:", json.dumps(st, ensure_ascii=False, indent=1))
log("RUN_DIR", rd)
proc.stdin.close()
proc.wait(5)
log("E2E", "OK" if done else "TIMEOUT/INCOMPLETE")
