"""team-orchestrator: cost/activity dashboard + orchd (orchestrator for "driver": "orch" runs) and its HTTP API.

Run:  <repo>/.venv/Scripts/pythonw.exe <repo>/app/server.py  (Linux: <repo>/.venv/bin/python <repo>/app/server.py, see start.sh)
Binds 127.0.0.1 and the Tailscale IPv4 (config.json "hosts"), port 48740. Logs: logs\\server.log
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
(BASE / "logs").mkdir(exist_ok=True)
if sys.stdout is None or sys.stderr is None or "pythonw" in os.path.basename(sys.executable).lower():
    _log_fh = open(BASE / "logs" / "server.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log_fh
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.FileHandler(BASE / "logs" / "server.log", encoding="utf-8")])
log = logging.getLogger("orch")

import uvicorn  # noqa: E402
from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

import db  # noqa: E402
import importers  # noqa: E402
from pricing import Prices  # noqa: E402
import orch_routes  # noqa: E402
from orch.service import OrchService  # noqa: E402

CFG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
DB_PATH = BASE / "data" / "orch.db"
PRICES = Prices(BASE / "prices.json")
WARN = int(CFG.get("ctx_warn_tokens", 150000))
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

_import_lock = threading.Lock()
_state = {"running": False, "last": None, "error": None, "next": None, "bound": []}


def local_offset_min() -> int:
    return int(datetime.now().astimezone().utcoffset().total_seconds() // 60)


def conn():
    return db.connect(DB_PATH)


def do_import() -> dict | None:
    if not _import_lock.acquire(blocking=False):
        return None
    _state["running"] = True
    try:
        PRICES.reload()
        con = conn()
        try:
            res = importers.run_all(con, CFG)
        finally:
            con.close()
        _state["last"], _state["error"] = res, None
        log.info("import ok: %s", json.dumps(res, ensure_ascii=False))
        return res
    except Exception as ex:  # keep serving
        _state["error"] = repr(ex)
        log.error("import failed: %s", traceback.format_exc())
        return None
    finally:
        _state["running"] = False
        _import_lock.release()


def import_loop():
    interval = int(CFG.get("import_interval_sec", 300))
    while True:
        do_import()
        _state["next"] = importers.utc_str(datetime.now(timezone.utc) + timedelta(seconds=interval))
        time.sleep(interval)


# ---------------------------------------------------------------- period / aggregation helpers
def period(frm: str | None, to: str | None) -> tuple[str, str]:
    off = timedelta(minutes=local_offset_min())
    lo = datetime.strptime(frm, "%Y-%m-%d") - off if frm else datetime(2000, 1, 1)
    hi = datetime.strptime(to, "%Y-%m-%d") + timedelta(days=1) - off if to else datetime(2100, 1, 1)
    return lo.strftime("%Y-%m-%d %H:%M:%S"), hi.strftime("%Y-%m-%d %H:%M:%S")


def dim_sql(dim: str, src: str) -> str:
    off = local_offset_min()
    if dim == "day":
        return f"date(t.ts, '{off:+d} minutes')"
    if dim == "model":
        return "t.model"
    if dim == "source":
        return "'Claude Code'" if src == "claude" else "'Cursor'"  # exact usage.json is Cursor too
    if dim == "src":  # three-way source split for charts: Claude / Cursor CSV (approx) / Cursor usage.json (exact)
        return {"claude": "'Claude Code'", "cursor": "'Cursor CSV ≈'", "exact": "'Cursor точно'"}[src]
    if dim == "run":
        return "COALESCE(r.slug, '— вне прогонов')"
    if dim == "sprint":
        return "COALESCE(r.sprint, '— вне прогонов')"
    if dim == "role":
        if src == "claude":
            return "CASE t.sidechain WHEN 1 THEN 'lead · сабагенты (Claude)' ELSE 'lead (Claude Code)' END"
        if src == "exact":
            return "t.role || ' (точно)'"
        return "COALESCE(t.role || ' (≈)', 'не привязано: IDE/прочее')"
    raise HTTPException(400, f"bad dim {dim}")


def empty_acc():
    return {"inp": 0, "cache_w": 0, "cache_r": 0, "out": 0, "total": 0, "cost": 0.0, "cost_alt_fast": 0.0,
            "unpriced_tokens": 0, "events": 0, "claude_total": 0, "cursor_total": 0, "unpriced_models": set()}


def add_claude(acc, row):
    inp, w5, w1, cr, out = row["inp"], row["w5"], row["w1"], row["cr"], row["out"]
    tot = inp + w5 + w1 + cr + out
    acc["inp"] += inp; acc["cache_w"] += w5 + w1; acc["cache_r"] += cr; acc["out"] += out
    acc["total"] += tot; acc["claude_total"] += tot; acc["events"] += row["n"]
    c = PRICES.claude_cost(row["model"], inp, w5, w1, cr, out)
    if c is None:
        acc["unpriced_tokens"] += tot; acc["unpriced_models"].add(row["model"])
    else:
        acc["cost"] += c; acc["cost_alt_fast"] += c


def add_cursor(acc, row):
    icw, inc, cr, out = row["icw"], row["inc"], row["cr"], row["out"]
    tot = icw + inc + cr + out
    acc["inp"] += icw + inc; acc["cache_r"] += cr; acc["out"] += out
    acc["total"] += tot; acc["cursor_total"] += tot; acc["events"] += row["n"]
    c = PRICES.cursor_cost(row["model"], icw, inc, cr, out)
    if c is None:
        acc["unpriced_tokens"] += tot; acc["unpriced_models"].add(row["model"])
    else:
        acc["cost"] += c
        acc["cost_alt_fast"] += PRICES.cursor_cost_alt(row["model"], icw, inc, cr, out) or c


def finish(acc):
    acc = dict(acc)
    acc["unpriced_models"] = sorted(m for m in acc["unpriced_models"] if m)
    acc["cache_read_share"] = round(acc["cache_r"] / acc["total"], 4) if acc["total"] else 0
    acc["cost"] = round(acc["cost"], 2); acc["cost_alt_fast"] = round(acc["cost_alt_fast"], 2)
    return acc


SOURCES = {"all": ("claude", "cursor", "exact"), "claude": ("claude",), "cursor": ("cursor", "exact"),
           "csv": ("cursor",), "exact": ("exact",)}


def repo_filter(src: str, repo: str | None) -> tuple[str, tuple]:
    """Restrict to one repo: run-attributed rows by runs.repo; Claude turns also by cwd prefix. Unattributed Cursor rows drop out."""
    if not repo:
        return "", ()
    r = repo.rstrip("\\/").lower()
    if src == "claude":
        return " AND (lower(r.repo)=? OR (r.repo IS NULL AND (lower(t.cwd)=? OR lower(t.cwd) LIKE ?)))", (r, r, r + "\\%")
    return " AND lower(r.repo)=?", (r,)


def aggregate(dim: str, frm: str | None, to: str | None, source: str = "all", repo: str | None = None,
              split: str | None = None) -> list[dict]:
    lo, hi = period(frm, to)
    srcs = SOURCES.get(source)
    if srcs is None:
        raise HTTPException(400, f"bad source {source}")
    out: dict[str, dict] = {}

    def key(src):
        k = dim_sql(dim, src)
        return f"({k}) || char(31) || COALESCE({dim_sql(split, src)}, '?')" if split else k

    con = conn()
    try:
        if "claude" in srcs:
            w, a = repo_filter("claude", repo)
            q = (f"SELECT {key('claude')} k, t.model model, sum(t.inp) inp, sum(t.cache_w5) w5, sum(t.cache_w1h) w1, "
                 "sum(t.cache_r) cr, sum(t.out) out, count(*) n FROM claude_turns t LEFT JOIN runs r ON r.run_id=t.run_id "
                 f"WHERE t.ts>=? AND t.ts<?{w} GROUP BY k, t.model")
            for row in con.execute(q, (lo, hi, *a)):
                add_claude(out.setdefault(row["k"], empty_acc()), row)
        if "cursor" in srcs:
            w, a = repo_filter("cursor", repo)
            q = (f"SELECT {key('cursor')} k, t.model model, sum(t.in_cw) icw, sum(t.in_nocw) inc, sum(t.cache_r) cr, "
                 "sum(t.out) out, count(*) n FROM cursor_rows t LEFT JOIN runs r ON r.run_id=t.run_id "
                 f"WHERE t.ts>=? AND t.ts<? AND COALESCE(t.superseded,0)=0{w} GROUP BY k, t.model")
            for row in con.execute(q, (lo, hi, *a)):
                add_cursor(out.setdefault(row["k"], empty_acc()), row)
        if "exact" in srcs:
            w, a = repo_filter("exact", repo)
            q = (f"SELECT {key('exact')} k, t.model model, sum(t.cache_w) icw, sum(t.inp) inc, sum(t.cache_r) cr, "
                 "sum(t.out) out, count(*) n FROM role_usage t LEFT JOIN runs r ON r.run_id=t.run_id "
                 f"WHERE t.ts>=? AND t.ts<?{w} GROUP BY k, t.model")
            for row in con.execute(q, (lo, hi, *a)):
                add_cursor(out.setdefault(row["k"], empty_acc()), row)
    finally:
        con.close()
    rows = []
    for k, v in out.items():
        r = dict(key=k, **finish(v))
        if split:
            r["key"], _, r["split"] = (k or "").partition("\x1f")
        rows.append(r)
    rows.sort(key=(lambda r: r["key"] or "") if dim == "day" else (lambda r: (-r["cost"], -r["total"])))
    return rows


def sessions(frm, to, limit=200, repo: str | None = None) -> list[dict]:
    lo, hi = period(frm, to)
    rw, ra = repo_filter("claude", repo)
    con = conn()
    res: dict[str, dict] = {}
    try:
        q = ("SELECT t.session session, t.model model, t.sidechain sidechain, sum(t.inp) inp, sum(t.cache_w5) w5, sum(t.cache_w1h) w1, "
             "sum(t.cache_r) cr, "
             "sum(t.out) out, count(*) n FROM claude_turns t LEFT JOIN runs r ON r.run_id=t.run_id WHERE t.ts>=? AND t.ts<?"
             f"{rw} GROUP BY session, t.model, sidechain")
        for row in con.execute(q, (lo, hi, *ra)):
            s = res.setdefault(row["session"], {"main": empty_acc(), "side": empty_acc()})
            add_claude(s["side" if row["sidechain"] else "main"], row)
        q2 = ("SELECT t.session, min(t.ts) first, max(t.ts) last, max(t.project_dir) project_dir, max(t.cwd) cwd, "
              "max(t.branch) branch, sum(t.sidechain=0) turns, "
              "max(CASE WHEN t.sidechain=0 THEN t.inp+t.cache_w+t.cache_r END) max_ctx, "
              "avg(CASE WHEN t.sidechain=0 THEN t.inp+t.cache_w+t.cache_r END) avg_ctx, "
              f"sum(t.sidechain=0 AND t.inp+t.cache_w+t.cache_r>{WARN}) over_warn, "
              "group_concat(DISTINCT r.slug) runs, group_concat(DISTINCT t.model) models "
              f"FROM claude_turns t LEFT JOIN runs r ON r.run_id=t.run_id WHERE t.ts>=? AND t.ts<?{rw} GROUP BY t.session")
        info = {row["session"]: dict(row) for row in con.execute(q2, (lo, hi, *ra))}
    finally:
        con.close()
    out = []
    for sid, s in res.items():
        m, sd = finish(s["main"]), finish(s["side"])
        i = info.get(sid, {})
        off = timedelta(minutes=local_offset_min())
        out.append({
            "session": sid, "project_dir": i.get("project_dir"), "cwd": i.get("cwd"), "branch": i.get("branch"),
            "first": i.get("first"), "last": i.get("last"), "turns": i.get("turns") or 0,
            "max_ctx": i.get("max_ctx") or 0, "avg_ctx": round(i.get("avg_ctx") or 0), "over_warn": i.get("over_warn") or 0,
            "runs": i.get("runs"), "models": i.get("models"),
            "total": m["total"], "cache_r": m["cache_r"], "cache_read_share": m["cache_read_share"], "cost": m["cost"],
            "side_total": sd["total"], "side_cost": sd["cost"], "unpriced_tokens": m["unpriced_tokens"] + sd["unpriced_tokens"],
        })
    out.sort(key=lambda r: -(r["cost"] + r["side_cost"]))
    return out[:limit]


# ---------------------------------------------------------------- app
app = FastAPI(title="team-orchestrator", docs_url="/api/docs")
ORCH = OrchService(BASE, CFG, lambda m: log.info("orchd: %s", m))
orch_routes.install(app, ORCH, BASE)
app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")


LOCAL = orch_routes.LOCAL


def is_local(req: Request) -> bool:
    return (req.client.host if req.client else "") in LOCAL


def local_only(req: Request) -> None:
    if not is_local(req):
        raise HTTPException(403, "mutations are allowed from localhost only")


@app.get("/legacy")
def legacy_index():
    return FileResponse(BASE / "static" / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/legacy/orch")
def legacy_orch():
    return FileResponse(BASE / "static" / "orch.html", headers={"Cache-Control": "no-store"})


@app.get("/legacy/schemes")
def legacy_schemes():
    return FileResponse(BASE / "static" / "schemes.html", headers={"Cache-Control": "no-store"})


@app.get("/api/status")
def status():
    con = conn()
    try:
        c = {k: con.execute(f"SELECT count(*) FROM {k}").fetchone()[0]
             for k in ("claude_turns", "cursor_rows", "runs", "tasks", "participants", "files", "role_usage")}
        c["cursor_rows_superseded"] = con.execute("SELECT count(*) FROM cursor_rows WHERE superseded=1").fetchone()[0]
        rng = con.execute("SELECT min(ts), max(ts) FROM claude_turns").fetchone()
        crng = con.execute("SELECT min(ts), max(ts) FROM cursor_rows").fetchone()
        last = con.execute("SELECT value FROM meta WHERE key='last_import'").fetchone()
    finally:
        con.close()
    return {"counts": c, "claude_range": list(rng), "cursor_range": list(crng),
            "last_import": json.loads(last[0]) if last else None, "import_running": _state["running"],
            "import_error": _state["error"], "next_import_utc": _state["next"], "bound": _state["bound"],
            "tz_offset_min": local_offset_min(), "ctx_warn": WARN, "assumptions": PRICES.assumptions}


@app.post("/api/import")
def trigger_import(req: Request):
    local_only(req)
    if _state["running"]:
        return {"started": False, "busy": True}
    threading.Thread(target=do_import, daemon=True).start()
    return {"started": True}


@app.get("/api/summary")
def summary(frm: str | None = None, to: str | None = None, source: str = "all", repo: str | None = None):
    by_src = aggregate("source", frm, to, source, repo or None)
    tot = empty_acc()
    for r in by_src:
        for k in ("inp", "cache_w", "cache_r", "out", "total", "cost", "cost_alt_fast", "unpriced_tokens", "events",
                  "claude_total", "cursor_total"):
            tot[k] += r[k]
        tot["unpriced_models"] |= set(r["unpriced_models"])
    return {"total": finish(tot), "by_source": by_src}


@app.get("/api/by/{dim}")
def by(dim: str, frm: str | None = None, to: str | None = None, source: str = "all", repo: str | None = None,
       split: str | None = None):
    if split and split not in ("model", "source", "src", "role"):
        raise HTTPException(400, "split: model|source|src|role")
    return aggregate(dim, frm, to, source, repo or None, split)


@app.get("/api/sessions")
def api_sessions(frm: str | None = None, to: str | None = None, limit: int = 200, repo: str | None = None):
    return sessions(frm, to, limit, repo or None)


@app.get("/api/session/{sid}/turns")
def session_turns(sid: str, max_points: int = 2500):
    con = conn()
    try:
        rows = [dict(r) for r in con.execute(
            "SELECT t.ts, t.model, t.inp+t.cache_w+t.cache_r ctx, t.inp, t.cache_w, t.cache_r, t.out, r.slug run "
            "FROM claude_turns t LEFT JOIN runs r ON r.run_id=t.run_id WHERE t.session=? AND t.sidechain=0 ORDER BY t.ts",
            (sid,))]
    finally:
        con.close()
    step = max(1, len(rows) // max_points)
    return {"session": sid, "turns": len(rows), "warn": WARN, "points": rows[::step]}


@app.get("/api/runs")
def api_runs():
    con = conn()
    try:
        runs = [dict(r) for r in con.execute("SELECT * FROM runs ORDER BY COALESCE(last_ts, created) DESC")]
        cur = {}
        for row in con.execute("SELECT run_id, model, sum(in_cw) icw, sum(in_nocw) inc, sum(cache_r) cr, sum(out) out, count(*) n "
                               "FROM cursor_rows WHERE run_id IS NOT NULL AND COALESCE(superseded,0)=0 GROUP BY run_id, model"):
            add_cursor(cur.setdefault(row["run_id"], empty_acc()), row)
        exact_runs = {}
        for row in con.execute("SELECT run_id, model, sum(cache_w) icw, sum(inp) inc, sum(cache_r) cr, sum(out) out, count(*) n "
                               "FROM role_usage GROUP BY run_id, model"):
            add_cursor(cur.setdefault(row["run_id"], empty_acc()), row)
            exact_runs[row["run_id"]] = exact_runs.get(row["run_id"], 0) + row["n"]
        cla = {}
        for row in con.execute("SELECT run_id, model, sum(inp) inp, sum(cache_w5) w5, sum(cache_w1h) w1, sum(cache_r) cr, "
                               "sum(out) out, count(*) n FROM claude_turns WHERE run_id IS NOT NULL GROUP BY run_id, model"):
            add_claude(cla.setdefault(row["run_id"], empty_acc()), row)
        running = {r[0]: r[1] for r in con.execute("SELECT run_id, count(*) FROM participants WHERE has_done=0 GROUP BY run_id")}
    finally:
        con.close()
    for r in runs:
        c, l = finish(cur.get(r["run_id"], empty_acc())), finish(cla.get(r["run_id"], empty_acc()))
        r.update(cursor_total=c["total"], cursor_cost=c["cost"], lead_total=l["total"], lead_cost=l["cost"],
                 running_roles=running.get(r["run_id"], 0), exact_roles=exact_runs.get(r["run_id"], 0))
    return runs


@app.get("/api/run")
def api_run(id: str):
    con = conn()
    try:
        run = con.execute("SELECT * FROM runs WHERE run_id=?", (id,)).fetchone()
        if not run:
            raise HTTPException(404)
        tasks = [dict(r) for r in con.execute("SELECT * FROM tasks WHERE run_id=? ORDER BY num", (id,))]
        parts = [dict(r) for r in con.execute("SELECT * FROM participants WHERE run_id=? ORDER BY started", (id,))]
        per = {}
        for row in con.execute("SELECT part_tag, model, sum(in_cw) icw, sum(in_nocw) inc, sum(cache_r) cr, sum(out) out, count(*) n "
                               "FROM cursor_rows WHERE run_id=? AND COALESCE(superseded,0)=0 GROUP BY part_tag, model", (id,)):
            add_cursor(per.setdefault(row["part_tag"], empty_acc()), row)
        exact = {}
        for row in con.execute("SELECT tag, model, cache_w icw, inp inc, cache_r cr, out, 1 n, session_id, attempts "
                               "FROM role_usage WHERE run_id=?", (id,)):
            add_cursor(per.setdefault(row["tag"], empty_acc()), row)
            exact[row["tag"]] = {"session_id": row["session_id"], "attempts": row["attempts"]}
    finally:
        con.close()
    for p in parts:
        a = finish(per.get(p["tag"], empty_acc()))
        p.update(cursor_total=a["total"], cursor_cost=a["cost"], cursor_events=a["events"],
                 usage_source="exact" if p["tag"] in exact else ("csv≈" if a["events"] else None),
                 cursor_session=(exact.get(p["tag"]) or {}).get("session_id"))
    return {"run": dict(run), "tasks": tasks, "participants": parts}


@app.get("/api/leaks")
def leaks(frm: str | None = None, to: str | None = None):
    ss = sessions(frm, to, 1000)
    long_min = int(CFG.get("role_long_running_min", 30))
    now = datetime.now(timezone.utc)
    con = conn()
    try:
        retries = [dict(r) for r in con.execute(
            "SELECT r.slug, r.status run_status, t.num, t.title, t.status, t.coder_runs, t.review_runs, t.review, t.gate "
            "FROM tasks t JOIN runs r USING(run_id) WHERE t.coder_runs>=3 OR t.review_runs>=2 "
            "ORDER BY t.coder_runs DESC, t.review_runs DESC LIMIT 30")]
        open_roles = []
        for p in con.execute("SELECT p.*, r.slug, r.status run_status FROM participants p JOIN runs r USING(run_id) WHERE p.has_done=0"):
            st = importers.parse_utc(p["started"])
            if not st:
                continue
            age = (now - st).total_seconds() / 60
            if age >= long_min:
                om = importers.parse_utc(p["out_mtime"])
                open_roles.append({"slug": p["slug"], "run_status": p["run_status"], "tag": p["tag"], "model": p["model"],
                                   "started": p["started"], "age_min": round(age),
                                   "silent_min": round((now - om).total_seconds() / 60) if om else None})
        failed = [dict(r) for r in con.execute(
            "SELECT r.slug, p.tag, p.model, p.exit_code, p.finished, p.retry_lines FROM participants p JOIN runs r USING(run_id) "
            "WHERE (p.has_done=1 AND p.exit_code NOT IN ('0','')) OR p.retry_lines>0 ORDER BY p.finished DESC LIMIT 30")]
        lo, hi = period(frm, to)
        un = con.execute("SELECT model, sum(total) tot, sum(run_id IS NOT NULL) attributed, count(*) n FROM cursor_rows "
                         "WHERE ts>=? AND ts<? AND model IN (SELECT DISTINCT model FROM participants WHERE model IS NOT NULL) "
                         "GROUP BY model", (lo, hi)).fetchall()
    finally:
        con.close()
    open_roles.sort(key=lambda r: -r["age_min"])
    return {
        "top_cost_sessions": ss[:10],
        "top_ctx_sessions": sorted([s for s in ss if s["turns"] >= 20], key=lambda s: -s["avg_ctx"])[:10],
        "retries": retries, "open_roles": open_roles, "failed_roles": failed,
        "engine_models_attribution": [dict(r) for r in un],
    }


import ui_api  # noqa: E402

ui_api.install(app, base=BASE, cfg=CFG, prices=PRICES, orch=ORCH, conn=conn, is_local=is_local, local_only=local_only,
               do_import=do_import, state=_state, log=log)


# ---------------------------------------------------------------- startup
def tailscale_ip() -> str | None:
    exe = shutil.which("tailscale") or (r"C:\Program Files\Tailscale\tailscale.exe" if sys.platform == "win32" else "")
    if not exe or (sys.platform == "win32" and not os.path.isfile(exe)):
        return None  # tailscale is not installed: do not wait for it
    for _ in range(12):
        try:
            out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW).stdout.split()
            if out:
                return out[0]
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(5)
    return None


def main() -> int:
    db.init(DB_PATH)
    port = int(CFG.get("port", 48740))
    hosts = []
    for h in CFG.get("hosts", ["127.0.0.1"]):
        if h == "tailscale":
            ip = tailscale_ip()
            if ip:
                hosts.append(ip)
            else:
                log.warning("tailscale IP not found; serving localhost only")
        else:
            hosts.append(h)
    socks = []
    for h in dict.fromkeys(hosts):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # restart right after stop (TIME_WAIT)
        try:
            s.bind((h, port))
        except OSError as ex:
            log.error("cannot bind %s:%s (%s); already running?", h, port, ex)
            return 2
        s.listen(128)
        socks.append(s)
        _state["bound"].append(f"http://{h}:{port}/")
    log.info("serving %s (pid %s)", _state["bound"], os.getpid())
    (BASE / "data" / "server.pid").write_text(str(os.getpid()), encoding="utf-8")
    threading.Thread(target=import_loop, daemon=True).start()
    ORCH.start()
    config = uvicorn.Config(app, log_config=None, access_log=False, lifespan="off")
    uvicorn.Server(config).run(sockets=socks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
