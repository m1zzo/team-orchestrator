"""Extra HTTP API for the Vue web UI (frontend/dist) + SPA serving.

Reads are open on every bind (Tailscale too); every mutation is localhost-only (same rule as /orch/*).
Installed last by server.py because it registers the SPA catch-all route.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import os
import time
from datetime import datetime
from pathlib import Path

from fastapi import Body, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
PRICE_FIELDS = ("input", "cache_write", "cache_read", "output")  # + optional cache_write_5m / cache_write_1h (Claude)
API_PREFIXES = ("api/", "orch/", "static/", "assets/", "legacy")


def _ts() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _write_json_with_backup(p: Path, data: dict) -> str | None:
    bak = None
    if p.is_file():
        bak = str(p.with_name(f"{p.name}.bak-{_ts()}"))
        Path(bak).write_bytes(p.read_bytes())
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)
    return bak


def install(app, *, base: Path, cfg: dict, prices, orch, conn, is_local, local_only, do_import, state, log) -> None:
    o = orch.o
    dist = base / "frontend" / "dist"
    tz_name = cfg.get("tz", "Europe/Samara")

    # ------------------------------------------------------------------ identity / read-only mode
    @app.get("/api/whoami")
    def whoami(req: Request):
        loc = is_local(req)
        return {"local": loc, "readonly": not loc, "client": req.client.host if req.client else None,
                "tz": tz_name, "tz_label": cfg.get("tz_label", "Самара"),
                "tz_offset_min": int(datetime.now().astimezone().utcoffset().total_seconds() // 60),
                "bound": state.get("bound", []), "ctx_warn": int(cfg.get("ctx_warn_tokens", 150000)),
                "ui_built": (dist / "index.html").is_file(), "legacy": "/legacy"}

    # ------------------------------------------------------------------ orchd live events (SSE) without marking the lead as connected
    @app.get("/orch/events")
    def events(request: Request, cursor: str | None = None):
        """SSE feed. Resumable: the browser re-sends the last `id:` (= cursor) as Last-Event-ID after a reconnect, and the
        feed is persisted in orch.db, so events emitted while the client (or the server) was down are delivered."""
        def parse(c):
            try:
                g, s = (c or "").split(":")
                return int(g), int(s)
            except ValueError:
                return None, None

        def gen():
            cur = request.headers.get("last-event-id") or cursor or o.cursor()
            yield "retry: 3000\n\n"
            yield f"event: hello\ndata: {json.dumps({'cursor': o.cursor(), 'resume_from': cur})}\n\n"
            while True:
                g, seq = parse(cur)
                deadline = time.time() + 15
                with o.cond:
                    gap = g != o.gen or (seq or 0) > o.seq
                    while not gap and o.seq <= (seq or 0) and time.time() < deadline:
                        o.cond.wait(max(0.05, deadline - time.time()))
                    evs = [] if gap else o.events_since(seq or 0, 200)
                    cur = f"{o.gen}:{evs[-1]['seq']}" if evs else o.cursor()
                    n_open = sum(1 for st in o.runs.values() for e in st["escalations"].values() if e["status"] == "open")
                if evs or gap:
                    yield f"id: {cur}\ndata: {json.dumps({'cursor': cur, 'gap': gap, 'events': evs[-50:], 'open': n_open}, ensure_ascii=False, default=str)}\n\n"
                else:
                    yield f": ping {cur}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/orch/events/recent")
    def events_recent(limit: int = 100, run: str | None = None):
        return {"cursor": o.cursor(), "events": o.store.recent(max(1, min(limit, 1000)), run)}

    @app.get("/orch/history")
    def orch_history(limit: int = 200, run: str | None = None):
        """Decision history from orch.db (survives restarts and runs that were archived/unregistered)."""
        return {"items": o.store.history(max(1, min(limit, 2000)), run), "store": o.store.stats()}

    @app.get("/orch/meta")
    def orch_meta():
        from orch import core as oc
        return {"decision_help": oc.DECISION_HELP, "esc_kinds": oc.ESC_KINDS, "options": oc.OPTIONS,
                "store": o.store.stats()}

    def _live_dirs() -> dict:
        out = {}
        try:
            with o.lock:
                for st in o.runs.values():
                    out[str(st["run_dir"])] = st.get("status") or ""
        except Exception:  # noqa: BLE001
            pass
        return out

    @app.get("/orch/runs")
    def orch_runs(q: str | None = None, kind: str | None = None, status: str | None = None,
                  prefix: str | None = None, date_from: str | None = None, date_to: str | None = None):
        """All runs from run_index (imports, legacy, native), newest first. Read-only, open on Tailscale."""
        con = conn()
        try:
            return rs.list_archive(con, q=q, kind=kind, status=status, prefix=prefix,
                                   date_from=date_from, date_to=date_to, live=_live_dirs())
        finally:
            con.close()

    @app.get("/orch/run/{ref}")
    def run_detail(ref: str, key: str | None = None):
        live = o.find_run(ref)
        con = conn()
        try:
            hits = rs.lookup_index(con, ref, key)
            if live and (not key or any(h.get("dir") == live.get("run_dir") for h in hits) or not hits):
                d = o.run_detail(ref)
                if d is not None:
                    return d
            if not hits:
                raise HTTPException(404, "прогон не найден")
            if len(hits) > 1:
                raise HTTPException(409, {"error": "ambiguous",
                                          "message": "одинаковый слаг в нескольких деревьях — укажите key",
                                          "runs": [{"key": h["key"], "slug": h["slug"], "repo": h["repo"], "tree": h["tree"],
                                                    "created": h["created"], "kind": h["kind"], "dir": h["dir"]} for h in hits]})
            d = av.detail_from_index(o, con, hits[0])
            if d is None:
                raise HTTPException(404, "каталог прогона не найден")
            return d
        finally:
            con.close()

    # ------------------------------------------------------------------ scheme history
    def _hist_files(name: str) -> list[Path]:
        h = o.schemes.hist
        if not h.is_dir() or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            return []
        return sorted((p for p in h.glob(f"{name}.v*.json") if re.fullmatch(re.escape(name) + r"\.v[^.]+\.\d{8}-\d{6}\.json", p.name)),
                      key=lambda p: p.stat().st_mtime, reverse=True)

    @app.get("/orch/schemes/{name}/history")
    def scheme_history(name: str):
        out = []
        for p in _hist_files(name):
            m = re.match(r".*\.v([^.]+)\.(\d{8})-(\d{6})\.json$", p.name)
            out.append({"file": p.name, "version": m.group(1) if m else "?",
                        "saved": f"{m.group(2)[:4]}-{m.group(2)[4:6]}-{m.group(2)[6:]} {m.group(3)[:2]}:{m.group(3)[2:4]}:{m.group(3)[4:]}" if m else None,
                        "size": p.stat().st_size})
        return out

    @app.get("/orch/schemes/{name}/history/{file}")
    def scheme_history_file(name: str, file: str):
        for p in _hist_files(name):
            if p.name == file:
                try:
                    return json.loads(p.read_text(encoding="utf-8-sig"))
                except ValueError as ex:
                    raise HTTPException(422, f"не JSON: {ex}")
        raise HTTPException(404, "нет такой версии")

    @app.post("/orch/schemes/restore")
    def scheme_restore(req: Request, body: dict = Body(default={})):
        local_only(req)
        name, file = body.get("name", ""), body.get("file", "")
        d = scheme_history_file(name, file)
        cur = o.schemes.raw(name)
        d = {k: v for k, v in d.items() if k not in ("version", "builtin")} | {"name": name}
        return o.schemes.save(d, (cur or {}).get("version") if cur else None)

    # ------------------------------------------------------------------ models (for selects)
    reg = orch.engines

    def price_of(model: str) -> dict | None:
        try:
            p = prices.get(model)
        except Exception:  # noqa: BLE001
            p = None
        if not p:
            return None
        return {k: p.get(k) for k in ("input", "cache_read", "output")}

    @app.get("/api/models")
    def models():
        """Model options for scheme selects: per discovered CLI (registry) + priced/used (for the prices page)."""
        names = set()
        try:
            names |= set(json.loads((base / "prices.json").read_text(encoding="utf-8-sig")).get("models", {}).keys())
        except (OSError, ValueError):
            pass
        used = set()
        con = conn()
        try:
            used = {r[0] for r in con.execute("SELECT DISTINCT model FROM participants WHERE model IS NOT NULL AND model<>''")}
        finally:
            con.close()
        eng = {e["id"]: [m["id"] for m in e.get("models") or []] for e in reg.data.get("engines", []) if e.get("adapter")}
        return {"priced": sorted(names), "used": sorted(used - names), "engines": eng, "defaults": reg.defaults}

    # ------------------------------------------------------------------ engines registry (page «Движки»)
    @app.get("/api/engines")
    def engines_view(req: Request):
        out = []
        for e in reg.data.get("engines", []):
            e = dict(e)
            ms = []
            for m in e.get("models") or []:
                pr = price_of(m.get("price_as") or m["id"]) if e["id"] != "ollama" else None
                ms.append(m | {"price": pr, "local": bool(m.get("local") or e["id"] == "ollama")})
            e["models"] = ms
            e["priced"] = sum(1 for m in ms if m["price"])
            e["defaults"] = reg.effective(e["id"]) if e.get("adapter") else {}
            e["tiered"] = [t for t in ("smart", "fast") if reg.tier(t).get("cli") == e["id"]]
            out.append(e)
        from orch.engines import API_KEYS, _env_key
        return {"ts": reg.data.get("ts"), "refreshing": reg.refreshing, "engines": out, "roles": ["*", "scout", "qa", "coder", "reviewer", "accepter"],
                "api_keys": {k: _env_key(k) for k in API_KEYS}, "local": is_local(req),
                "tiers": {t: reg.tier(t) for t in ("smart", "fast")}, "role_tiers": {r: reg.role_tier(r) for r in (reg.defaults.get("roles") or {})},
                "per_cli": reg.defaults.get("per_cli") or {}}

    @app.post("/api/engines/refresh")
    def engines_refresh(req: Request):
        local_only(req)
        if not reg.refreshing:
            reg.refresh_async()
        return {"ok": True, "started": True}

    @app.post("/api/engines/defaults")
    def engines_defaults(req: Request, body: dict = Body(default={})):
        local_only(req)
        try:
            if body.get("tiers") is not None or body.get("roles") is not None:
                return {"ok": True, "defaults": reg.set_tiers(body.get("tiers"), body.get("roles"))}
            return {"ok": True, "defaults": reg.set_defaults(str(body.get("cli", "")), dict(body.get("values") or {}))}
        except ValueError as ex:
            raise HTTPException(400, str(ex))

    @app.post("/api/engines/test")
    def engines_test(req: Request, body: dict = Body(default={})):
        """Smoke test: one tiny prompt through the adapter (a few hundred tokens), result stored in the registry."""
        local_only(req)
        cli, model = str(body.get("cli", "")), str(body.get("model", "") or "")
        from orch.engines import ADAPTERS
        a = ADAPTERS.get(cli)
        e = reg.engine(cli)
        if not a or not e or not e.get("found"):
            raise HTTPException(400, f"CLI {cli} не найден")
        model = model or reg.default_model(cli, "*") or ""
        if not model:
            raise HTTPException(400, "нет модели")
        prompt = "Reply with exactly one word: PONG. Do not use any tools."
        t0 = time.time()
        # persistent empty workspace: cursor-agent may leave a helper process holding cwd, so no TemporaryDirectory
        tmp = str(base / "data" / "engine-tests" / cli)
        os.makedirs(tmp, exist_ok=True)
        if True:
            try:
                if not a.tools:
                    text, usage, meta = a.generate(model, prompt, timeout=300)
                    code = 0
                else:
                    p = subprocess.run(a.command(e["path"], model, prompt, tmp, False), cwd=tmp, capture_output=True, timeout=300,
                                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
                    text, usage, meta = a.parse(p.stdout or b"", p.stderr or b"")
                    code = p.returncode
                    if code and not text.strip():
                        text = (p.stderr or b"").decode("utf-8", "replace")[-400:]
            except Exception as ex:  # noqa: BLE001
                text, usage, meta, code = repr(ex), {}, {}, 1
        cost = usage.get("cost_usd")
        if cost is None and usage.get("usage_known"):
            inc = int(usage.get("input_tokens") or 0)
            icw = int(usage.get("cache_write_tokens") or 0)
            cr = int(usage.get("cache_read_tokens") or 0)
            o = int(usage.get("output_tokens") or 0)
            if cli == "claude":
                cost = prices.claude_cost(model, inc, icw, 0, cr, o)
            else:
                cost = prices.cursor_cost(model, icw, inc, cr, o)
        res = {"ok": code == 0 and "PONG" in (text or "").upper(), "model": model, "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "sec": round(time.time() - t0, 1), "answer": (text or "").strip()[:200], "exit": code,
               "tokens": (usage.get("input_tokens", 0) + usage.get("output_tokens", 0) + usage.get("cache_read_tokens", 0)
                          + usage.get("cache_write_tokens", 0)) if usage.get("usage_known") else None,
               "usage_known": bool(usage.get("usage_known")), "cost_usd": cost}
        reg.record_test(cli, res)
        return res

    # ------------------------------------------------------------------ prices.json editor
    @app.get("/api/prices")
    def prices_get():
        return json.loads((base / "prices.json").read_text(encoding="utf-8-sig"))

    @app.post("/api/prices")
    def prices_save(req: Request, body: dict = Body(default={})):
        local_only(req)
        errs = []
        ms = body.get("models")
        if not isinstance(ms, dict) or not ms:
            errs.append("models: нужен непустой объект {модель: {input, cache_write, cache_read, output}}")
        else:
            for name, m in ms.items():
                if m is None:
                    continue  # null = "no price" for the whole model
                if not isinstance(m, dict):
                    errs.append(f"{name}: объект или null")
                    continue
                for f in PRICE_FIELDS + ("cache_write_5m", "cache_write_1h"):
                    v = m.get(f)
                    if v is not None and (not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0 or v > 1000):
                        errs.append(f"{name}.{f}: число 0…1000 или null")
                for f in ("input", "cache_read", "output"):
                    if m.get(f) is None:
                        errs.append(f"{name}.{f}: обязательна (или сделай всю модель null = «нет цены»)")
        alt = body.get("alt_if_fast", {})
        if not isinstance(alt, dict):
            errs.append("alt_if_fast: объект {модель: fast-модель}")
        if errs:
            return {"ok": False, "errors": errs}
        bak = _write_json_with_backup(base / "prices.json", body)
        prices.reload()
        return {"ok": True, "backup": bak}

    # ------------------------------------------------------------------ config: repos, telegram
    def _cfg_file() -> dict:
        return json.loads((base / "config.json").read_text(encoding="utf-8-sig"))

    @app.get("/api/config/repos")
    def repos_get():
        con = conn()
        try:
            seen = [r[0] for r in con.execute("SELECT repo, max(COALESCE(last_ts, created)) m FROM runs WHERE repo IS NOT NULL "
                                              "GROUP BY lower(repo) ORDER BY m DESC")]
        finally:
            con.close()
        team = cfg.get("team_repos", [])
        return {"team_repos": [{"path": p, "exists": Path(p).is_dir(), "ub": _repo_ub(p)} for p in team],
                "seen_in_runs": [p for p in seen if p.lower() not in {t.lower() for t in team}],
                "seen_ub": {p: _repo_ub(p) for p in seen if p.lower() not in {t.lower() for t in team}}}

    def _repo_ub(path: str) -> dict:
        """ub-mode rule of a repo: override from config.json repo_ub (orchd never writes into the repo) + what the repo says."""
        from orch import ubrule
        p = Path(path)
        rule = ubrule.read(p) if p.is_dir() else {"ub": None, "roles": {}, "src": None, "skill": False, "error": None}
        ov = next((v for k, v in (cfg.get("repo_ub") or {}).items() if ubrule.norm(k) == ubrule.norm(path)), None)
        eff = ov if ov in ("on", "off") else ("on" if rule["ub"] else "off" if rule["ub"] is False else None)
        return {"override": ov, "file": rule["ub"], "file_src": rule["src"], "roles": rule["roles"], "skill": rule["skill"],
                "error": rule["error"], "effective": eff,
                "src": "настройки" if ov in ("on", "off") else (rule["src"] or "схема (по умолчанию выкл)")}

    @app.post("/api/config/repo_ub")
    def repo_ub_save(req: Request, body: dict = Body(default={})):
        """Per-repo ub-mode override, stored in config.json (repo_ub), never written into the repo itself."""
        local_only(req)
        repo, val = str(body.get("repo") or "").strip().rstrip("\\/"), body.get("ub")
        if not repo or not Path(repo).is_absolute():
            return {"ok": False, "errors": ["repo: абсолютный путь"]}
        if val not in ("on", "off", None):
            return {"ok": False, "errors": ["ub: on|off|null (null = как решит сам репозиторий/схема)"]}
        from orch import ubrule
        d = _cfg_file()
        m = {k: v for k, v in (d.get("repo_ub") or {}).items() if ubrule.norm(k) != ubrule.norm(repo)}
        if val:
            m[repo] = val
        d["repo_ub"] = m
        bak = _write_json_with_backup(base / "config.json", d)
        cfg["repo_ub"] = m
        o.repo_ub = dict(m)
        return {"ok": True, "backup": bak, "ub": _repo_ub(repo)}

    @app.post("/api/config/repos")
    def repos_save(req: Request, body: dict = Body(default={})):
        local_only(req)
        lst = body.get("team_repos")
        if not isinstance(lst, list) or not all(isinstance(x, str) and x.strip() for x in lst):
            return {"ok": False, "errors": ["team_repos: список путей"]}
        lst = list(dict.fromkeys(x.strip().rstrip("\\/") for x in lst))
        bad = [x for x in lst if not Path(x).is_absolute()]
        if bad:
            return {"ok": False, "errors": [f"нужен абсолютный путь: {x}" for x in bad]}
        d = _cfg_file()
        d["team_repos"] = lst
        bak = _write_json_with_backup(base / "config.json", d)
        cfg["team_repos"] = lst
        try:
            o.discover([Path(r) for r in lst])
        except Exception as ex:  # noqa: BLE001
            log.warning("discover after repos save: %s", ex)
        return {"ok": True, "backup": bak, "missing": [x for x in lst if not Path(x).is_dir()]}

    # ------------------------------------------------------------------ central runs root (team-feature runs live here)
    import runs_store as rs
    from orch import archive_view as av

    @app.get("/api/config/runs_root")
    def runs_root_get():
        con = conn()
        try:
            return rs.status(con, cfg)
        finally:
            con.close()

    @app.post("/api/config/runs_root")
    def runs_root_save(req: Request, body: dict = Body(default={})):
        """Set the runs root: config.json runs_root (backup) + ~/.team-feature/config.json for the skill's scripts (backup).
        Existing runs are not moved; new runs go to the new root, older ones are copied by the next sync."""
        local_only(req)
        path = str(body.get("path") or "").strip().rstrip("\\/")
        if not path or not Path(path).is_absolute():
            return {"ok": False, "errors": ["нужен абсолютный путь"]}
        root = Path(path)
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as ex:
            return {"ok": False, "errors": [f"не удалось создать {root}: {ex}"]}
        d = _cfg_file()
        d["runs_root"] = str(root)
        bak = _write_json_with_backup(base / "config.json", d)
        cfg["runs_root"] = str(root)
        o.runs_root = root
        skill = rs.write_skill_config(root) if body.get("write_skill_config", True) else None
        return {"ok": True, "root": str(root), "backup": bak, "skill_config": skill}

    @app.post("/api/runs/sync")
    def runs_sync(req: Request):
        local_only(req)
        con = conn()
        try:
            res = rs.sync_all(con, cfg)
        finally:
            con.close()
        threading.Thread(target=do_import, daemon=True).start()  # dashboard tables follow
        return {"ok": True, **res}

    @app.post("/api/runs/import_folder")
    def runs_import_folder(req: Request, body: dict = Body(default={})):
        """One-off import of a folder with run dirs (e.g. a backup of a removed worktree): read-only on the folder,
        copies into <root>/_archive/<repo>/<tree>/... and indexes them."""
        local_only(req)
        folder = str(body.get("folder") or "").strip()
        if not folder or not Path(folder).is_absolute():
            return {"ok": False, "error": "нужен абсолютный путь к папке"}
        con = conn()
        try:
            res = rs.import_folder(con, cfg, folder, str(body.get("repo") or ""), str(body.get("tree") or ""))
        finally:
            con.close()
        if res.get("ok"):
            threading.Thread(target=do_import, daemon=True).start()
        return res

    def _tg_view() -> dict:
        from orch.notify import token_from_env
        tg = cfg.get("telegram") or {}
        env = tg.get("token_env") or "TEAM_ORCH_TG_TOKEN"
        return {"enabled": bool(tg.get("enabled", True)), "chat_id": str(tg.get("chat_id") or ""), "token_env": env,
                "token_present": bool(token_from_env(env)), "active": o.notifier is not None,
                "delay_sec": int(o.tg_delay_sec), "reminder_min": o.tg_reminder_min, "max_reminders": o.tg_max_reminders}

    @app.get("/api/lead_webhook")
    def lead_webhook_get():
        from orch.webhook import status_view
        return status_view(cfg, base, o.lead_webhook)

    @app.get("/api/telegram")
    def tg_get():
        return _tg_view()

    @app.post("/api/telegram")
    def tg_save(req: Request, body: dict = Body(default={})):
        local_only(req)
        chat = str(body.get("chat_id") or "").strip()
        if chat and not re.fullmatch(r"-?\d{3,20}|@[A-Za-z0-9_]{4,64}", chat):
            return {"ok": False, "errors": ["chat_id: число (можно с минусом) или @канал"]}
        d = _cfg_file()
        tg = d.setdefault("telegram", {})
        tg["chat_id"] = chat
        tg["enabled"] = bool(body.get("enabled", True))
        tg.setdefault("token_env", "TEAM_ORCH_TG_TOKEN")
        delay = None
        if body.get("delay_sec") is not None:  # orch.tg_delay_sec: first message only if still open+unacked after this
            try:
                delay = int(body["delay_sec"])
            except (TypeError, ValueError):
                delay = -1
            if not 0 <= delay <= 3600:
                return {"ok": False, "errors": ["задержка: 0…3600 с"]}
            d.setdefault("orch", {})["tg_delay_sec"] = delay
        bak = _write_json_with_backup(base / "config.json", d)
        cfg["telegram"] = tg
        if delay is not None:
            cfg.setdefault("orch", {})["tg_delay_sec"] = delay
            o.tg_delay_sec = float(delay)  # new escalations; already pending ones keep their due time
        from orch.notify import make_notifier
        o.notifier = make_notifier(cfg, log.info)
        return {"ok": True, "backup": bak, **_tg_view()}

    # ------------------------------------------------------------------ isolation of parallel tasks (orch.isolation)
    def _iso_view() -> dict:
        return {"mode": o.isolation_default, "max_parallel_gates": o.max_gates, "worktrees_dir": str(o.wt_root),
                "modes": {"worktree": "свой git worktree на задачу: gate собирает только её код; после accept lead diff "
                                      "переносится в дерево прогона (конфликт → E8)",
                          "barrier": "общее дерево: gate ждёт, пока другие кодеры в этом дереве допишут, и новые кодеры "
                                     "не стартуют, пока gate идёт"}}

    @app.get("/api/config/isolation")
    def iso_get():
        return _iso_view()

    @app.post("/api/config/isolation")
    def iso_save(req: Request, body: dict = Body(default={})):
        local_only(req)
        mode = str(body.get("mode") or "").strip()
        if mode not in ("worktree", "barrier"):
            return {"ok": False, "errors": ["mode: worktree | barrier"]}
        try:
            gates = int(body.get("max_parallel_gates", o.max_gates))
        except (TypeError, ValueError):
            gates = 0
        if not 1 <= gates <= 4:
            return {"ok": False, "errors": ["max_parallel_gates: 1…4"]}
        d = _cfg_file()
        d.setdefault("orch", {}).update(isolation=mode, max_parallel_gates=gates)
        bak = _write_json_with_backup(base / "config.json", d)
        cfg.setdefault("orch", {}).update(isolation=mode, max_parallel_gates=gates)
        o.isolation_default, o.max_gates = mode, gates  # tasks that already have a worktree keep it
        return {"ok": True, "backup": bak, **_iso_view()}

    # ------------------------------------------------------------------ autostart (Task Scheduler) status / toggle
    _as_cache: dict = {"t": 0.0, "v": None}

    def _ps(script: str, timeout: int = 25) -> str:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                           capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
        return (r.stdout or "") + (r.stderr or "")

    UNIT = "team-orchestrator.service"

    def _systemctl(*args: str, timeout: int = 20) -> tuple[int, str]:
        try:
            r = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, stdin=subprocess.DEVNULL)
            return r.returncode, (r.stdout or "") + (r.stderr or "")
        except (OSError, subprocess.SubprocessError) as ex:
            return 127, repr(ex)

    @app.get("/api/autostart")
    def autostart(fresh: bool = False):
        if not fresh and _as_cache["v"] and time.time() - _as_cache["t"] < 15:
            return _as_cache["v"]
        sup_pid = None
        try:
            sup_pid = int((base / "data" / "supervisor.pid").read_text().strip())
        except (OSError, ValueError):
            pass
        win = sys.platform == "win32"
        ext = "ps1" if win else "sh"
        v = {"supported": win or shutil.which("systemctl") is not None, "platform": "windows" if win else "linux",
             "manager": "Task Scheduler" if win else "systemd --user",
             "task": None, "supervisor_pid": sup_pid, "supervisor_alive": None,
             "server_pid": None, "scripts": {"install": str(base / (f"autostart-install.ps1" if win else "install-autostart.sh")),
                                             "remove": str(base / (f"autostart-remove.ps1" if win else "uninstall-autostart.sh")),
                                             "stop": str(base / f"stop.{ext}"), "restart": str(base / f"restart.{ext}")}}
        if not win and v["supported"]:
            code, out = _systemctl("show", UNIT, "-p", "LoadState,UnitFileState,ActiveState,ExecMainStatus,NRestarts,ActiveEnterTimestamp")
            props = dict(l.split("=", 1) for l in out.splitlines() if "=" in l)
            if code == 0 and props.get("UnitFileState") in ("enabled", "enabled-runtime"):
                import getpass
                v["task"] = {"state": "Running" if props.get("ActiveState") == "active" else props.get("ActiveState", "?"),
                             "user": getpass.getuser(), "last_run": None, "last_result": int(props.get("ExecMainStatus") or 0),
                             "next_run": None, "delay": "", "restart_count": int(props.get("NRestarts") or 0), "trigger": "default.target"}
            if sup_pid:
                try:
                    os.kill(sup_pid, 0)
                    v["supervisor_alive"] = True
                except OSError:
                    v["supervisor_alive"] = False
        if win:
            script = ("$ErrorActionPreference='SilentlyContinue'; $t=Get-ScheduledTask -TaskName 'team-orchestrator'; $o=@{};"
                      "if($t){$i=$t|Get-ScheduledTaskInfo; $o.task=@{state=[string]$t.State; user=$t.Principal.UserId;"
                      "last_run=$(if($i.LastRunTime){$i.LastRunTime.ToString('o')}); last_result=$i.LastTaskResult;"
                      "next_run=$(if($i.NextRunTime){$i.NextRunTime.ToString('o')}); delay=[string]$t.Triggers[0].Delay;"
                      "restart_count=$t.Settings.RestartCount; trigger='AtLogOn'}};"
                      f"$p=Get-Process -Id {sup_pid or 0}; $o.supervisor_alive=[bool]$p; $o | ConvertTo-Json -Depth 4 -Compress")
            try:
                out = _ps(script).strip()
                d = json.loads(out[out.index("{"):]) if "{" in out else {}
                v["task"] = d.get("task")
                v["supervisor_alive"] = d.get("supervisor_alive")
            except (subprocess.SubprocessError, ValueError, OSError) as ex:
                v["error"] = repr(ex)
        try:
            v["server_pid"] = int((base / "data" / "server.pid").read_text().strip())
        except (OSError, ValueError):
            pass
        _as_cache.update(t=time.time(), v=v)
        return v

    @app.post("/api/autostart/{action}")
    def autostart_toggle(action: str, req: Request):
        local_only(req)
        win = sys.platform == "win32"
        f = {"enable": "autostart-install.ps1" if win else "install-autostart.sh",
             "disable": "autostart-remove.ps1" if win else "uninstall-autostart.sh"}.get(action)
        if not f:
            raise HTTPException(404, action)
        if win:
            out = _ps(f"& '{base / f}'", timeout=60)
        else:
            r = subprocess.run(["bash", str(base / f)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=60, stdin=subprocess.DEVNULL, cwd=str(base))
            out = (r.stdout or "") + (r.stderr or "")
        _as_cache["v"] = None
        return {"ok": True, "output": out[-2000:], **autostart(True)}

    # ------------------------------------------------------------------ CSV inbox upload
    @app.post("/api/inbox/upload")
    async def inbox_upload(req: Request, name: str = ""):
        local_only(req)
        fn = Path(name.replace("\\", "/")).name
        if not re.fullmatch(r"[\w .()+-]{1,120}\.csv", fn, flags=re.I):
            raise HTTPException(400, "нужен файл .csv (usage-events-*.csv из Cursor)")
        data = await req.body()
        if not data or len(data) > 100 * 1024 * 1024:
            raise HTTPException(400, "пустой файл или больше 100 МБ")
        head = data[:400].decode("utf-8-sig", "replace").lower()
        if "model" not in head or "date" not in head:
            raise HTTPException(400, "не похоже на CSV использования Cursor (нет колонок Date/Model)")
        inbox = base / "inbox"
        inbox.mkdir(exist_ok=True)
        dst = inbox / fn
        if dst.exists():
            dst = inbox / f"{dst.stem}-{_ts()}{dst.suffix}"
        dst.write_bytes(data)
        started = False
        if not state.get("running"):
            threading.Thread(target=do_import, daemon=True).start()
            started = True
        return {"ok": True, "saved": str(dst), "bytes": len(data), "import_started": started}

    # ------------------------------------------------------------------ SPA
    def _index():
        p = dist / "index.html"
        if not p.is_file():
            return FileResponse(base / "static" / "index.html", headers={"Cache-Control": "no-store"})
        return FileResponse(p, headers={"Cache-Control": "no-store"})

    @app.get("/assets/{path:path}")
    def assets(path: str):
        root = (dist / "assets").resolve()
        p = (root / path).resolve()
        if root not in p.parents or not p.is_file():
            raise HTTPException(404)
        return FileResponse(p, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    @app.get("/")
    def spa_root():
        return _index()

    @app.get("/{full:path}")
    def spa_fallback(full: str):
        if full.startswith(API_PREFIXES):
            raise HTTPException(404)
        f = (dist / full).resolve()
        if dist.resolve() in f.parents and f.is_file():
            return FileResponse(f)
        return _index()
