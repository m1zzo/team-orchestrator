"""Read-only views of runs that orchd no longer has registered (imports, legacy, closed native).

Used by GET /orch/run/{ref} when find_run misses, and by GET /orch/runs. Never registers the
run into Orchestrator.runs and never ticks it. Timeline comes from state/orch.json when present,
otherwise from participants, mail and the usage `tasks` table.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from . import isolation as iso
from .schemes import summary as summary_of

ROLE_RU = {
    "coder": "кодер", "coder-1": "кодер", "coder-2": "кодер 2", "coder-backend": "кодер (backend)",
    "coder-frontend": "кодер (frontend)", "reviewer": "ревью", "accepter": "приёмка",
    "qa": "QA", "lead": "lead", "designer": "дизайнер", "scout": "разведка",
}
KIND_RU = {
    "DONE": "роль отчиталась DONE", "ENGINE_DONE": "движок завершил", "REVIEW": "ревью",
    "ACCEPT": "приёмка", "QUESTION": "вопрос", "FAIL": "провал",
}


def _rd(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def _meta(d: Path) -> dict:
    try:
        m = json.loads(_rd(d / "run.json") or "{}")
        return m if isinstance(m, dict) else {}
    except ValueError:
        return {}


def _task_int(v: Any) -> int | None:
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def _role_label(role: str) -> str:
    r = (role or "").strip()
    if not r:
        return "роль"
    if r in ROLE_RU:
        return ROLE_RU[r]
    base = r.split("-task")[0]
    if base in ROLE_RU:
        return ROLE_RU[base]
    head = base.split("-")[0]
    return ROLE_RU.get(head, base)


def _logs_from_participants_and_mail(rd: Path, con, run_id: str | None) -> dict[int, list[list[str]]]:
    """Build per-task [ts, text] logs from the usage DB, participant JSON and lead mail."""
    logs: dict[int, list[list[str]]] = {}

    def add(num: int | None, ts: str, text: str) -> None:
        if not ts or not text:
            return
        logs.setdefault(num or 0, []).append([ts, text])

    rows = []
    if con is not None and run_id:
        try:
            rows = list(con.execute(
                "SELECT tag, role, task, status, started, finished, exit_code, has_done "
                "FROM participants WHERE run_id=? ORDER BY started",
                (run_id,),
            ))
        except Exception:  # noqa: BLE001
            rows = []
    for p in rows:
        num = _task_int(p["task"] if isinstance(p, dict) else p["task"])
        role = _role_label((p["role"] or p["tag"] or "").replace("task-", ""))
        tag = p["tag"] or role
        if p["started"]:
            add(num, str(p["started"]).replace(" ", "T"), f"запущен {role} ({tag})")
        if p["finished"]:
            code = p["exit_code"]
            suc = "завершён" if str(code) in ("0", "", "None") and p["has_done"] else f"завершён с кодом {code}"
            add(num, str(p["finished"]).replace(" ", "T"), f"{suc}: {role} ({tag})")

    part_dir = rd / "participants"
    if part_dir.is_dir():
        for f in sorted(part_dir.glob("*.json")):
            try:
                d = json.loads(_rd(f) or "{}")
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            num = _task_int(d.get("task"))
            role = _role_label(str(d.get("role") or f.stem))
            if d.get("started"):
                add(num, str(d["started"]), f"запущен {role} ({f.stem})")
            if d.get("finished"):
                code = d.get("exit", d.get("exit_code"))
                suc = "завершён" if str(code) in ("0", "", "None", "null") else f"завершён с кодом {code}"
                add(num, str(d["finished"]), f"{suc}: {role} ({f.stem})")

    mail = rd / "mail" / "lead"
    if mail.is_dir():
        for f in sorted(mail.glob("*.md")):
            head = {}
            for line in _rd(f).splitlines()[:12]:
                if ":" not in line:
                    if not line.strip():
                        break
                    continue
                k, _, v = line.partition(":")
                head[k.strip().lower()] = v.strip()
            ts = head.get("ts") or ""
            if not ts:
                m = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2})-(\d{2})-(\d{2}Z)", f.name)
                if m:
                    ts = f"{m.group(1)}:{m.group(2)}:{m.group(3)}"
            kind = (head.get("kind") or "").upper()
            src = head.get("from") or ""
            num = _task_int(head.get("task"))
            label = KIND_RU.get(kind, kind or "письмо")
            who = _role_label(src) if src else "роль"
            add(num, ts, f"{label}: {who}")

    # de-dupe identical (ts, text), keep order
    out: dict[int, list[list[str]]] = {}
    for num, items in logs.items():
        seen: set[tuple[str, str]] = set()
        uniq = []
        for ts, text in sorted(items, key=lambda x: x[0]):
            k = (ts, text)
            if k in seen:
                continue
            seen.add(k)
            uniq.append([ts, text])
        out[num] = uniq[-40:]
    return out


def _usage_tasks(con, run_id: str | None) -> dict[int, dict]:
    if not con or not run_id:
        return {}
    try:
        rows = con.execute(
            "SELECT num, title, status, role, review, accept, lead_accept, gate, coder_runs, review_runs, accept_runs "
            "FROM tasks WHERE run_id=? ORDER BY num",
            (run_id,),
        ).fetchall()
    except Exception:  # noqa: BLE001
        return {}
    return {int(r["num"]): dict(r) for r in rows if r["num"] is not None}


def _scheme_bits(orch, st: dict, pt, sname: str) -> dict:
    sch = orch.schemes.get(sname) or {}
    dg = sch.get("designer") or {}
    return {
        "scheme": sname,
        "scheme_summary": summary_of(sch) if sch else "",
        "scheme_cfg": {
            "gate": sch.get("gate", True),
            "accepter": (sch.get("accepter") or {}).get("enabled", True),
            "reviewers": len((sch.get("review") or {}).get("reviewers") or []),
            "review_mode": (sch.get("review") or {}).get("mode"),
            "bestof": (sch.get("bestof") or {}).get("enabled", False),
            "auto_retries": sch.get("auto_retries"),
            "qa": sch.get("qa"),
            "designer": {"when": dg.get("when"), "mode": dg.get("mode"), "lead_review": dg.get("lead_review", False)},
        },
        "budget": int(sch.get("token_budget") or getattr(orch, "budget", 0) or 0),
    }


def _assemble(orch, st: dict, *, archived: bool, kind: str | None, row: dict | None,
              extra_logs: dict[int, list[list[str]]] | None = None) -> dict:
    import copy
    import json as _json

    rd = Path(st["run_dir"])
    try:
        _, _, tasks = orch._plan(st)
    except OSError:
        tasks = []
    out_tasks = []
    for pt in tasks:
        t = copy.deepcopy(st["tasks"].get(str(pt.num), {}))
        for k in ("bestof_gates", "_gate_live"):
            t.pop(k, None)
        if extra_logs and not t.get("log"):
            t["log"] = list(extra_logs.get(pt.num) or extra_logs.get(0) or [])
        elif extra_logs:
            # keep orch.json log as source of truth; append only if empty
            pass
        try:
            sname = orch.scheme_name(st, pt.num, pt)
        except Exception:  # noqa: BLE001
            sname = st.get("scheme") or "standard"
        try:
            bits = _scheme_bits(orch, st, pt, sname)
        except Exception:  # noqa: BLE001
            bits = {"scheme": sname or "standard", "scheme_summary": "", "scheme_cfg": {
                "gate": True, "accepter": True, "reviewers": 0, "review_mode": None, "bestof": False,
                "auto_retries": None, "qa": None, "designer": {}}, "budget": 0}
        if not t.get("stage"):
            t["stage"] = pt.status if pt.status in ("ACCEPTED", "BLOCKED", "DONE") else (pt.status or None)
        item = {"n": pt.num, "title": pt.title, "plan": pt.status, "lane": pt.lane,
                "paths": pt.paths, "qa": pt.qa, "blocked_by": getattr(pt, "blocked_by", None),
                "ui": pt.ui, "design": pt.design, "design_mode": pt.design_mode,
                "state": t, **bits}
        try:
            item["isolation"] = t.get("isolation") or orch.isolation(st, pt.num, pt)
        except Exception:  # noqa: BLE001
            item["isolation"] = t.get("isolation")
        try:
            sch = orch.schemes.get(bits["scheme"]) or {}
            item["ub"] = orch._ub_view(st, pt, sch)
        except Exception:  # noqa: BLE001
            pass
        out_tasks.append(item)

    # tasks present in usage DB / logs but missing from PLAN (shouldn't happen often)
    known = {t["n"] for t in out_tasks}
    if extra_logs:
        for num, log in extra_logs.items():
            if num and num not in known:
                out_tasks.append({"n": num, "title": f"Задача {num}", "plan": "UNKNOWN", "lane": "none",
                                  "paths": [], "qa": False, "blocked_by": None, "scheme": "standard",
                                  "scheme_summary": "", "scheme_cfg": {"gate": True, "accepter": True, "reviewers": 0,
                                  "review_mode": None, "bestof": False, "auto_retries": None, "qa": None, "designer": {}},
                                  "budget": 0, "state": {"stage": None, "log": log}})

    out_tasks.sort(key=lambda t: t["n"])
    meta = {k: v for k, v in st.items() if k not in ("tasks", "escalations")}
    meta["archived"] = archived
    if kind:
        meta["kind"] = kind
    if row:
        meta.setdefault("index_key", row.get("key"))
        meta.setdefault("tree", row.get("tree"))
        meta.setdefault("repo_name", row.get("repo"))
    try:
        meta["isolation_mode"] = orch.isolation(st)
        meta["isolation_src"] = "run" if st.get("isolation") in iso.MODES else "settings/scheme"
    except Exception:  # noqa: BLE001
        pass
    try:
        meta["ub_resolved"] = orch._ub_resolved(st) | {"repo": {k: v for k, v in orch.repo_rule(st).items() if k != "error"}}
    except Exception:  # noqa: BLE001
        pass
    try:
        evs = orch.store.recent(200, st["slug"])
    except Exception:  # noqa: BLE001
        evs = [e for e in getattr(orch, "events", []) if e.get("run") == st["slug"]][-200:]

    esc = []
    for e in (st.get("escalations") or {}).values():
        d = {k: v for k, v in e.items() if k != "brief"}
        d["run"] = st.get("slug")
        d["run_dir"] = st.get("run_dir")
        esc.append(d)
    if not esc:
        try:
            # closed escalations that survived in orch.db after unregister
            for h in orch.store.history(500, st.get("slug"), resolved_only=False):
                esc.append({
                    "id": h.get("id"), "code": h.get("code"), "kind": h.get("kind"), "task": h.get("task"),
                    "why": h.get("why") or "", "created": h.get("created"), "status": h.get("status") or "resolved",
                    "options": [], "run": h.get("run") or st.get("slug"), "run_dir": st.get("run_dir") or "",
                    "resolution": ({"decision": h["decision"], "ts": h.get("resolved") or h.get("created"),
                                    "note": h.get("note") or ""} if h.get("decision") else None),
                })
        except Exception:  # noqa: BLE001
            pass

    return {"run": _json.loads(_json.dumps(meta, default=str)),
            "tasks": _json.loads(_json.dumps(out_tasks, default=str)),
            "escalations": esc, "events": evs,
            "cursor": orch.cursor() if hasattr(orch, "cursor") else "",
            "lead_connected": orch.lead_connected() if hasattr(orch, "lead_connected") else False}


def _state_from_dir(rd: Path, row: dict | None = None) -> dict:
    p = rd / "state" / "orch.json"
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(st, dict):
            raise ValueError("not an object")
    except (OSError, ValueError):
        meta = _meta(rd)
        st = {
            "version": 1,
            "status": (row or {}).get("status") or meta.get("status") or "CLOSED",
            "slug": meta.get("slug") or (row or {}).get("slug") or rd.name,
            "repo": meta.get("repo") or (row or {}).get("repo_path"),
            "created": meta.get("created") or (row or {}).get("created"),
            "title": meta.get("title"),
            "goal": meta.get("goal") or meta.get("title"),
            "scheme": meta.get("scheme"),
            "closed": meta.get("closed"),
            "tasks": {},
            "escalations": {},
            "flags": {},
        }
    st["run_dir"] = str(rd)
    if row:
        st.setdefault("slug", row.get("slug"))
        st.setdefault("created", row.get("created"))
    return st


def detail_from_index(orch, con, row: dict) -> dict | None:
    """Read-only run_detail payload from a run_index row. Does not register the run."""
    rd = Path(row["dir"])
    if not rd.is_dir():
        return None
    st = _state_from_dir(rd, row)
    if "tasks" not in st or st["tasks"] is None:
        st["tasks"] = {}
    # fill stage/counts from the usage table when orch.json has no tasks
    usage = _usage_tasks(con, row["dir"])
    for num, u in usage.items():
        t = st["tasks"].setdefault(str(num), {})
        if not t.get("stage") and u.get("status"):
            t["stage"] = u["status"]
        for k in ("coder_runs", "review_runs"):
            if t.get(k) is None and u.get(k) is not None:
                t[k] = u[k]
    extra = None
    if not any((t or {}).get("log") for t in st["tasks"].values()):
        extra = _logs_from_participants_and_mail(rd, con, row["dir"])
    return _assemble(orch, st, archived=True, kind=row.get("kind"), row=row, extra_logs=extra)
