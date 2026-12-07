"""HTTP API of orchd (/orch/*). Reads are open on every bind (Tailscale too); mutations only from localhost."""
from __future__ import annotations

from pathlib import Path

from fastapi import Body, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse

LOCAL = {"127.0.0.1", "::1", "localhost"}


def install(app, svc, base: Path) -> None:
    o = svc.o
    skill_path = base / "skill" / "team-orch" / "SKILL.md"
    _py = base / ".venv" / "Scripts" / "python.exe"
    WAIT_CMD = f'"{str(_py).replace(chr(92), "/")}" "{str(base / "tools" / "orch_wait.py").replace(chr(92), "/")}" --max 3000'

    def client_of(req: Request) -> str | None:
        return (req.headers.get("x-orch-client") or "").strip().lower() or None

    def mark(req: Request):
        if client_of(req) in ("mcp", "orch_wait", "hook"):
            o.touch_lead()

    def local_only(req: Request):
        mark(req)
        host = req.client.host if req.client else ""
        if host not in LOCAL:
            raise HTTPException(403, "mutations are allowed from localhost only")

    @app.get("/orch")
    def orch_page():
        return RedirectResponse("/orchestrator")

    @app.get("/orch/status")
    def status(req: Request, run: str | None = None):
        mark(req)
        return o.status(run)

    @app.get("/orch/escalations")
    def escalations(req: Request, run: str | None = None, brief: bool = True, all: bool = False,  # noqa: A002
                    deliver: bool = False, ids: str | None = None):
        """deliver=true (lead clients only): the returned open escalations with brief are marked delivered."""
        mark(req)
        lst = o.escalations(run, brief=brief, include_resolved=all)
        if ids:
            want = {x.strip() for x in ids.split(",") if x.strip()}
            lst = [e for e in lst if e["id"] in want]
        cl = client_of(req)
        if deliver and brief and cl in ("mcp", "orch_wait"):
            o.mark_delivered([e["id"] for e in lst if e.get("status") == "open"], cl)
        return {"cursor": o.cursor(), "escalations": lst}

    @app.get("/orch/wait")
    def wait(req: Request, cursor: str | None = None, timeout: float = 20, limit: int = 50,
             waiter: str | None = None, pid: int | None = None, until: float | None = None):
        mark(req)
        cl = client_of(req)
        w = {"id": waiter, "pid": pid, "until": until} if waiter else None
        return o.wait(cursor, timeout, limit=limit, client=cl, waiter=w)

    @app.get("/orch/lead/state")
    def lead_state(req: Request):
        mark(req)
        d = o.lead_state()
        d["wait_cmd"] = WAIT_CMD
        return d

    @app.post("/orch/lead/waiter_bye")
    def waiter_bye(req: Request, body: dict = Body(default={})):
        local_only(req)
        o.waiter_bye(str(body.get("id") or ""))
        return {"ok": True}

    @app.post("/orch/ack")
    def ack(req: Request, body: dict = Body(default={})):
        local_only(req)
        ids = body.get("ids")
        if isinstance(ids, str):
            ids = [ids]
        if body.get("esc_id"):
            ids = (ids or []) + [body["esc_id"]]
        return o.ack(ids or None, str(body.get("note") or ""), client_of(req) or "ui")

    @app.get("/orch/skill")
    def skill(req: Request):
        mark(req)
        return PlainTextResponse(skill_path.read_text(encoding="utf-8") if skill_path.is_file() else "skill file missing")

    @app.post("/orch/start_run")
    def start_run(req: Request, body: dict = Body(default={})):
        local_only(req)
        if not body.get("repo") or not body.get("name"):
            raise HTTPException(400, "repo and name are required")
        return o.start_run(body["repo"], body["name"], body.get("title", ""), body.get("goal", ""),
                           bool(body.get("worktree")), body.get("base"), body.get("scheme"), body.get("paths"), body.get("ub"))

    @app.post("/orch/adopt")
    def adopt(req: Request, body: dict = Body(default={})):
        """Hand an existing run dir to orchd: adds "driver": "orch" to its run.json (explicit opt-in)."""
        local_only(req)
        import json
        rd = Path(body.get("run_dir", ""))
        if not (rd / "PLAN.md").is_file() or not (rd / "run.json").is_file():
            raise HTTPException(400, "run_dir must contain PLAN.md and run.json")
        meta = json.loads((rd / "run.json").read_text(encoding="utf-8"))
        meta["driver"] = "orch"
        (rd / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        st = o.register(rd)
        return {"ok": True, "run": st["slug"], "next": "submit_plan"}

    @app.post("/orch/scout")
    def scout(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.scout(body.get("run", ""), body.get("areas") or [], body.get("cli"), body.get("model"), body.get("goal"))

    @app.post("/orch/submit_design")
    def submit_design(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.submit_design(body.get("run", ""), body.get("task"), body.get("path"), body.get("summary"))

    @app.post("/orch/submit_plan")
    def submit_plan(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.submit_plan(body.get("run", ""), body.get("scheme"), body.get("ub"), body.get("isolation"))

    @app.post("/orch/resolve")
    def resolve(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.resolve(body.get("esc_id", ""), body.get("decision", ""), body.get("note", "") or "")

    @app.post("/orch/pause")
    def pause(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.pause(body.get("run", ""), body.get("task"))

    @app.post("/orch/close_run")
    def close_run(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.close_run(str(body.get("run") or ""), str(body.get("note") or ""), bool(body.get("force")))

    @app.post("/orch/resume")
    def resume(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.resume(body.get("run", ""), body.get("task"))

    # ---------------------------------------------------------------- MCP connect buttons / skill install
    import mcp_clients as mc

    @app.get("/orch/mcp/clients")
    def mcp_clients_view(req: Request):
        host = req.client.host if req.client else ""
        return {"local": host in LOCAL, "clients": mc.status(), "skills": mc.skill_targets(),
                "snippet": mc.snippet("generic"), "python": mc.PY, "script": mc.SCRIPT}

    @app.post("/orch/mcp/{action}")
    def mcp_action(action: str, req: Request, body: dict = Body(default={})):
        local_only(req)
        dry = bool(body.get("dry_run", True))
        cid = body.get("client", "")
        try:
            if action == "connect":
                return mc.connect(cid, dry_run=dry)
            if action == "disconnect":
                return mc.disconnect(cid, dry_run=dry)
        except KeyError:
            raise HTTPException(400, f"unknown client {cid}")
        raise HTTPException(404, action)

    @app.post("/orch/skill/{action}")
    def skill_action(action: str, req: Request, body: dict = Body(default={})):
        local_only(req)
        dry = bool(body.get("dry_run", True))
        tid = body.get("target", "")
        if tid not in ("claude", "cursor"):
            raise HTTPException(400, "target: claude|cursor")
        if action == "install":
            return mc.skill_install(tid, dry_run=dry)
        if action == "uninstall":
            return mc.skill_uninstall(tid, dry_run=dry)
        raise HTTPException(404, action)

    # ---------------------------------------------------------------- Claude Code hooks (installed only by the user's click)
    @app.get("/orch/hooks")
    def hooks_view(req: Request):
        host = req.client.host if req.client else ""
        return {"local": host in LOCAL, "wait_cmd": WAIT_CMD, **mc.hooks_status()}

    @app.post("/orch/hooks/{action}")
    def hooks_action(action: str, req: Request, body: dict = Body(default={})):
        local_only(req)
        dry = bool(body.get("dry_run", True))
        if action == "install":
            return mc.hooks_install(dry_run=dry)
        if action == "uninstall":
            return mc.hooks_uninstall(dry_run=dry)
        raise HTTPException(404, action)

    # ---------------------------------------------------------------- telegram: find chat_id via getUpdates, test message
    def _cfg_write(mutate) -> str | None:
        import json
        import shutil
        import time as _t
        p = base / "config.json"
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        mutate(d)
        bak = p.with_name(p.name + ".bak-" + _t.strftime("%Y%m%d-%H%M%S"))
        shutil.copy2(p, bak)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(p)
        return str(bak)

    @app.get("/orch/telegram/chats")
    def tg_chats(req: Request):
        local_only(req)
        from orch.notify import find_chats
        return find_chats(svc.cfg)

    @app.post("/orch/telegram/use_chat")
    def tg_use_chat(req: Request, body: dict = Body(default={})):
        """Write telegram.chat_id to config.json (backup first), re-create the notifier, optionally send a test message."""
        local_only(req)
        import re
        chat = str(body.get("chat_id") or "").strip()
        if not re.fullmatch(r"-?\d{3,20}|@[A-Za-z0-9_]{4,64}", chat):
            raise HTTPException(400, "chat_id: число (можно с минусом) или @канал")

        def mut(d: dict) -> None:
            tg = d.setdefault("telegram", {})
            tg["chat_id"] = chat
            tg.setdefault("enabled", True)
            tg.setdefault("token_env", "TEAM_ORCH_TG_TOKEN")
        bak = _cfg_write(mut)
        svc.cfg.setdefault("telegram", {})["chat_id"] = chat
        from orch.notify import make_notifier, send_test
        o.notifier = make_notifier(svc.cfg, svc.log)
        res = {"ok": True, "chat_id": chat, "backup": bak, "active": o.notifier is not None}
        if body.get("test", True):
            t = send_test(svc.cfg, chat, str(body.get("text") or "orchestrator: тест уведомлений"))
            res["test"] = t
        return res

    # ---------------------------------------------------------------- schemes
    @app.get("/orch/schemes")
    def schemes_list(req: Request):
        mark(req)
        stats = o.scheme_stats()
        host = req.client.host if req.client else ""
        from orch.schemes import check
        return {"local": host in LOCAL, "default": o.default_scheme,
                "schemes": [x | {"stats": stats.get(x["name"]), "warnings": check(o.schemes.get(x["name"]) or {}, o.engines),
                             "scheme": o.schemes.get(x["name"])}
                            for x in o.schemes.list()],
                "stats_other": {k: v for k, v in stats.items() if k not in o.schemes.names()}}

    @app.get("/orch/schemes/{name}")
    def scheme_get(name: str, req: Request):
        mark(req)
        d = o.schemes.get(name)
        if d is None:
            raise HTTPException(404, "нет такой схемы")
        from orch.schemes import summary, check
        return d | {"summary": summary(d), "stats": o.scheme_stats().get(name), "warnings": check(d, o.engines)}

    @app.post("/orch/schemes/validate")
    def scheme_validate(req: Request, body: dict = Body(default={})):
        from orch.schemes import validate, merge, DEFAULT, check
        d = merge(DEFAULT, body)
        return {"errors": validate(d), "warnings": check(d, o.engines)}

    @app.post("/orch/schemes/save")
    def scheme_save(req: Request, body: dict = Body(default={})):
        local_only(req)
        ev = body.pop("_expect_version", None)
        from orch.schemes import check, merge, DEFAULT
        res = o.schemes.save(body, ev)
        if res.get("ok"):
            res["warnings"] = check(merge(DEFAULT, body), o.engines)
        return res

    @app.post("/orch/schemes/delete")
    def scheme_delete(req: Request, body: dict = Body(default={})):
        local_only(req)
        if body.get("name") in ("standard",):
            raise HTTPException(400, "standard — схема по умолчанию, её можно править, но не удалять")
        return o.schemes.delete(body.get("name", ""))

    @app.post("/orch/set_scheme")
    def set_scheme(req: Request, body: dict = Body(default={})):
        local_only(req)
        return o.set_scheme(body.get("run", ""), body.get("scheme", ""), body.get("task"))

    @app.get("/orch/schemes-ui")
    def schemes_page():
        return RedirectResponse("/schemes")

    @app.post("/orch/tick")
    def tick(req: Request):
        local_only(req)
        o.tick_all()
        return {"ok": True}
