r"""E2E for work schemes: plays the lead over the real team-orch MCP (stdio). Scenarios: light, heavy (cheap copy).
usage: python e2e_schemes.py light|heavy      transcript: <repo>\scratch\e2e-<scenario>.log"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
REPO = BASE / "scratch" / "e2e"
TF = Path(os.environ.get("TEAM_FEATURE_DIR") or Path.home() / ".cursor" / "skills" / "team-feature")
SCEN = sys.argv[1]
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
logf = (BASE / "scratch" / f"e2e-{SCEN}.log").open("w", encoding="utf-8")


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
    try:
        return json.loads(r["content"][0]["text"]), r["isError"]
    except ValueError:
        return r["content"][0]["text"], r["isError"]


rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "0"}})
ls, _ = call("list_schemes")
log("list_schemes:", json.dumps(ls, ensure_ascii=False)[:900])

if SCEN == "heavy":
    # cheap copy of heavy (all models composer-2.5, 2 scouts) — created like the web UI does (POST /orch/schemes/save)
    hv, _ = call("get_scheme", name="heavy")
    for k in ("summary", "stats"):
        hv.pop(k, None)
    hv.update(name="heavy-cheap", description="heavy на дешёвых моделях (E2E)")
    hv["scout"]["max"] = 2
    hv["review"]["reviewers"] = [{"focus": "logic", "model": "composer-2.5"}, {"focus": "tests", "model": "composer-2.5"},
                                 {"focus": "scope", "model": "composer-2.5"}]
    req = urllib.request.Request("http://127.0.0.1:48740/orch/schemes/save", data=json.dumps(hv).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    log("save heavy-cheap:", urllib.request.urlopen(req).read().decode())
    scheme, paths = "heavy-cheap", ["mathlib/", "docs/"]
    task = dict(title="add mul(a, b) to mathlib/calc.py", paths="mathlib/calc.py",
                body="Add `mul(a, b)` to mathlib/calc.py returning a * b, with a one-line docstring. Keep `add` unchanged. "
                     "Do not touch other files, do not create tests, do not commit.",
                acc="- [ ] mathlib.calc.mul(2, 3) == 6 and mul(-1, 4) == -4\n- [ ] add unchanged")
    e2e = {"checks": {"1": "from mathlib.calc import mul, add; assert mul(2, 3) == 6 and mul(-1, 4) == -4 and add(2, 3) == 5"},
           "fail_once": [1]}
    goal = "Add multiplication to mathlib and mention it in docs"
else:
    scheme, paths = "light", ["calc.py"]
    task = dict(title="add mul(a, b) to calc.py", paths="calc.py",
                body="Add a function `mul(a, b)` to calc.py that returns a * b. Keep `add` unchanged. Do not touch other files, "
                     "do not create tests, do not commit. Tiny scratch task for an orchestrator end-to-end test.",
                acc="- [ ] calc.mul(2, 3) == 6 and calc.mul(-1, 4) == -4\n- [ ] calc.add unchanged")
    e2e = {"checks": {"1": "import calc; assert calc.mul(2, 3) == 6 and calc.mul(-1, 4) == -4 and calc.add(2, 3) == 5"}}
    goal = "tiny: mul() in calc.py"

st, _ = call("status")
cursor = st["cursor"]
name = f"orch-{SCEN}-" + time.strftime("%H%M")
res, err = call("start_run", repo=str(REPO), name=name, title=f"E2E scheme {scheme}", goal=goal, scheme=scheme, paths=paths)
log("start_run:", json.dumps(res, ensure_ascii=False))
if err:
    sys.exit(2)
rd = Path(res["run_dir"])


def write_plan():
    (rd / "PLAN.md").write_text(f"""# PLAN: {name}

Goal: {goal}

## Task 1: {task['title']}
Status: TODO
Blocked by: none
Role: none
UB: off
QA: off
Skills: none
Paths: {task['paths']}
Tests: all

{task['body']}

Acceptance:
{task['acc']}
""", encoding="utf-8")
    meta = json.loads((rd / "run.json").read_text(encoding="utf-8"))
    meta["orch"] = {"gate_cmd": ["{python}", str(BASE / "tools" / "orch_gate.py"), "{run}", "{task}", "{repo}", "{tf}"], "e2e": e2e}
    (rd / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    eng = json.loads((TF / "engines.json").read_text(encoding="utf-8"))
    for r in eng["roles"].values():
        if r.get("engine") == "cursor":
            r["model"] = "composer-2.5"
    (rd / "engines.json").write_text(json.dumps(eng, ensure_ascii=False, indent=2), encoding="utf-8")
    r, e = call("submit_plan", run=name, scheme=scheme)
    log("submit_plan:", json.dumps(r, ensure_ascii=False)[:800])


deadline, seen, done = time.time() + 40 * 60, set(), False
while time.time() < deadline and not done:
    w, err = call("wait_for_escalation", cursor=cursor, timeout_seconds=25)
    if err:
        log("wait error", w)
        time.sleep(5)
        continue
    cursor = w["cursor"]
    for e in w["events"]:
        if f" {name} " in e:
            log("  event", e)
    for esc in w["new_escalations"]:
        if esc["id"] in seen or esc["run"] != name:
            continue
        seen.add(esc["id"])
        log(f"== {esc['code']} task {esc['task']} id {esc['id']} brief {len(esc['brief'])} chars ==\n{esc['brief']}")
        if esc["code"] == "E1":
            write_plan()
            continue
        if esc["code"] in ("E6", "E7"):
            r, _ = call("resolve", esc_id=esc["id"], decision="accept", note=f"E2E {SCEN}: проверено gate-скриптом; интеграция n/a")
            done = esc["code"] == "E7"
        else:
            r, _ = call("resolve", esc_id=esc["id"], decision="block", note="E2E: unexpected escalation")
            done = True
        log("resolve ->", r)

st, _ = call("status", run=name)
log("FINAL status:", json.dumps(st, ensure_ascii=False))
ls, _ = call("list_schemes")
log("list_schemes after:", json.dumps([x for x in ls["schemes"] if x["name"] in (scheme,)], ensure_ascii=False))
log("RUN_DIR", rd)
log("E2E", SCEN, "OK" if done else "INCOMPLETE")
