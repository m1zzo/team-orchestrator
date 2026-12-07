"""orchd core: deterministic state machine over team-feature run files.

Only runs whose run.json has "driver": "orch" are driven. Files stay the source of truth (PLAN.md, reports/*, runs/*/.done,
mail/*); orchd keeps its own bookkeeping in <RUN_DIR>/state/orch.json and escalation briefs in <RUN_DIR>/state/escalations/.
No LLM calls here: roles are launched through run_engine.py, checks through gate.py / plan_lint.py / teams_overlap.py.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from . import design as dn
from . import conflicts as cf
from . import isolation as iso
from . import planfile as pf
from . import procs as pr
from . import swarm as sw
from . import ubrule as ubr
from .notify import format_run_done_from_state
from . import webhook as whk
from .schemes import UB_ROLES, SchemeStore, summary as summary_of
from .store import EventStore

RULES = 2  # 1: Role lanes + Blocked by; 2: Paths-derived queue, strict task scope, merge check before E6
ENGINE_STAGES = {"CODING": "coder", "REVIEWING": "reviewer", "ACCEPTING": "accepter", "QAING": "qa", "BESTOF_CODING": "coder"}
TERMINAL = {"ACCEPTED"}
ESC_KINDS = {
    "E1": "PLAN_REQUIRED", "E2": "REPEATED_FAIL", "E3": "QUESTION", "E4": "VERDICT_CONFLICT",
    "E5": "OVERLAP", "E6": "LEAD_ACCEPT", "E7": "RUN_DONE", "E8": "ENGINE_OR_BUDGET", "E9": "SCOUT_DONE",
    "E10": "DESIGN_NEEDED",
}
DECISIONS = {"retry_with_brief", "edit_task", "accept", "block", "answer", "split"}
OPTIONS = {
    "E1": ["accept"],
    "E2": ["retry_with_brief", "edit_task", "split", "block", "accept"],
    "E3": ["answer", "edit_task", "block"],
    "E4": ["accept", "retry_with_brief", "edit_task", "block"],
    "E5": ["accept", "block"],
    "E6": ["accept", "retry_with_brief", "edit_task", "split", "block"],
    "E7": ["accept"],
    "E8": ["retry_with_brief", "edit_task", "block", "accept"],
    "E9": ["accept"],
    "E10": ["accept"],
}
DECISION_HELP = {
    "accept": "принять как есть (E10: пропустить дизайнера или принять CLI-дизайн; E9: прочитал выжимку разведки; E6: пишу reports/accept-N-lead.md PASS + note как `Not verified:`, PLAN → ACCEPTED; E5/E7/E8-бюджет: продолжить/закрыть)",
    "retry_with_brief": "новый кодер с чистым контекстом; note = что исправить (добавлю в PLAN как «### Указание lead»), авто-повторы обнуляются",
    "edit_task": "ты сам поправил секцию задачи в PLAN.md; перезапускаю кодера по новой секции",
    "split": "ты сам разбил задачу в PLAN.md (новые ## Task, статус исходной); перечитываю PLAN и продолжаю",
    "block": "PLAN → BLOCKED, задача стоит до ручного решения",
    "answer": "ответ на вопрос роли: note уходит mail ANSWER и в PLAN, кодер перезапускается",
}
BRIEF_MAX = 5000  # ~1.5K tokens
LEAD_CLIENTS = {"mcp", "orch_wait", "hook"}  # X-Orch-Client values of the lead's own channels (cursor/delivery bookkeeping)


def pid_alive(pid: int | None) -> bool:
    """True if a process with this pid exists (Windows: OpenProcess; else kill 0). Unknown pid -> True (heartbeat decides)."""
    if not pid:
        return True
    try:
        if os.name == "nt":
            import ctypes
            k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, AttributeError):
        return False


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(s: str | None) -> float:
    if not s:
        return 0.0
    try:
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def _rd(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def first_line(p: Path) -> str:
    for line in _rd(p).splitlines():
        if line.strip():
            return line.strip()
    return ""


def gate_had_real_failures(run_dir: Path, num: int) -> bool:
    """Did any gate round of this task report real test failures (gate.py prints `FAILED: <test>`; flaky and
    already-failing-on-base tests are printed with other markers)?"""
    files = [run_dir / "reports" / f"gate-{num}.md"] + list((run_dir / "reports" / "history").glob(f"task-{num}-round-*/gate-{num}.md"))
    for f in files:
        try:
            if any(line.strip().startswith("FAILED:") for line in f.read_text(encoding="utf-8", errors="replace").splitlines()):
                return True
        except OSError:
            continue
    return False


def run_dir_from_output(out: str) -> Path | None:
    """RUN_DIR printed by init_run.py. stderr is merged into the output, so warnings (e.g. «N uncommitted change(s) are NOT in the
    worktree») can come after the path: take the last line that is a directory with a PLAN.md, not simply the last line."""
    for line in reversed([l.strip() for l in out.splitlines() if l.strip()]):
        try:
            p = Path(line)
            if (p / "PLAN.md").is_file():
                return p
        except (OSError, ValueError):
            continue
    return None


def verdict(p: Path, words: tuple[str, ...]) -> str | None:
    if not p.is_file():
        return None
    s = first_line(p).upper()
    for w in words:
        if w in s:
            return w
    return "?"


def fmt_n(n) -> str:
    return f"{int(n or 0):,}".replace(",", " ")


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 20] + "\n…[обрезано]"


class Orchestrator:
    def __init__(self, cfg: dict, data_dir: Path, runner: Any, notifier: Callable[[str], None] | None = None,
                 threaded_gates: bool = True, log: Callable[[str], None] | None = None, schemes_dir: Path | None = None,
                 cost_fn: Callable[..., float | None] | None = None, engines: Any = None, db_path: Path | None = None):
        self.cfg = cfg
        self.runner = runner
        self.notifier = notifier
        self.threaded = threaded_gates
        self.log = log or (lambda m: None)
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.data_dir = Path(data_dir)
        self.registry_path = self.data_dir / "orch_runs.json"
        self.runs_root: Path | None = None  # central runs root (config runs_root); init_run gets it, discover scans it
        self.runs: dict[str, dict] = {}
        self.engines = engines  # orch.engines.Registry (None in unit tests: stage cli/model used as is)
        self.store = EventStore(db_path or (self.data_dir / "orch.db"), int(cfg.get("event_retention_days", 30)), log=self.log)
        self.gen = self.store.gen
        self.seq = self.store.last_seq()
        self.events: list[dict] = self.store.recent(500)  # in-memory tail; the full feed is in orch.db (orch_events)
        # events whose DB write failed: they get a seq only once persisted (never a memory-only seq that a restart re-uses)
        self._pending_events: list[tuple[dict, str | None]] = []
        self._store_failing = False
        self.lead_cursor = self.store.get_meta("lead_cursor") or ""
        self.bg_waiters: dict[str, dict] = {}  # orch_wait.py heartbeats: id -> {pid, started, last_seen, until, inflight}
        self.waiter_ttl = float(cfg.get("waiter_ttl_sec", 75))
        self.tg_delay_sec = float(cfg.get("tg_delay_sec", 120))  # first Telegram only if still open+unacked after this
        self.tg_reminder_min = float(cfg.get("tg_reminder_min", 10))
        self.tg_max_reminders = int(cfg.get("tg_max_reminders", 3))
        self.tg_max_attempts = int(cfg.get("tg_max_attempts", 8))
        self.tg_outbox: list[dict] = []
        self.notify_ev = threading.Event()
        self.lead_webhook: whk.LeadWebhook | None = None  # set by OrchService when config lead_webhook.enabled
        self.now: Callable[[], float] = time.time
        self.gate_busy: set[str] = set()
        self.max_parallel = int(cfg.get("max_parallel", 4))
        self.max_auto = int(cfg.get("max_auto_retries", 2))
        self.budget = int(cfg.get("task_token_budget", 0) or 0)
        self.lead_idle = int(cfg.get("lead_idle_sec", 120))
        self.last_lead = 0.0
        self.waiters = 0
        self.on_register: Callable[[Path], None] | None = None
        self.schemes = SchemeStore(schemes_dir or (self.data_dir.parent / "schemes"))
        self.default_scheme = cfg.get("default_scheme", "standard")
        self.repo_ub: dict = dict(cfg.get("repo_ub") or {})  # {repo path: "on"|"off"} from Settings (service sets it from config.json)
        self.wt_root = Path(cfg.get("worktrees_dir") or (self.data_dir.parent / "worktrees"))
        # isolation of parallel tasks: worktree (own git worktree per task) | barrier (shared tree, gate waits for writers)
        self.isolation_default = cfg.get("isolation") if cfg.get("isolation") in iso.MODES else iso.DEFAULT_MODE
        self.max_gates = max(1, int(cfg.get("max_parallel_gates", 1) or 1))  # concurrent gates per run tree (heavy builds)
        # who may run together (runs submitted with rules>=2): intersecting Paths -> one after another; solution-wide files
        self.shared_paths = list(cfg.get("shared_paths") or cf.DEFAULT_SHARED)
        # engine watchdog: no stream.jsonl/out.txt growth for N minutes -> E8 (0 = off); leftover processes of a task
        # worktree are killed after its engine and its gate finish (production only: threaded)
        self.engine_idle_min = float(cfg.get("engine_idle_min", 20) or 0)
        self.sweep_procs = bool(cfg.get("sweep_procs", True))
        self.strict_scope = bool(cfg.get("strict_scope", True))  # worktree: a file outside the task's Paths fails the gate
        self.cost_fn = cost_fn
        self.load_registry()

    # ------------------------------------------------------------------ registry / persistence
    def load_registry(self) -> None:
        paths = []
        try:
            paths = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        for p in paths:
            rd = Path(p)
            if (rd / "PLAN.md").is_file() and self._is_orch(rd):
                self._load_run(rd)

    def discover(self, repos: list[Path]) -> None:
        for repo in repos:
            for teams in [repo / ".cursor" / "teams"] + [w / ".cursor" / "teams" for w in (repo / ".claude" / "worktrees").glob("*")] \
                    + [w / ".cursor" / "teams" for w in (repo.parent / f"{repo.name}.wt").glob("*")]:
                if teams.is_dir():
                    for rd in teams.iterdir():
                        if rd.is_dir() and self._is_orch(rd) and str(rd) not in self.runs:
                            self.register(rd)
        root = self.runs_root
        if root is not None and root.is_dir():  # <root>/<repo>/<tree>/<slug> (not _archive, not _closed)
            for rdir in root.iterdir():
                if not rdir.is_dir() or rdir.name.startswith("_"):
                    continue
                for tdir in (x for x in rdir.iterdir() if x.is_dir()):
                    for rd in tdir.iterdir():
                        if rd.is_dir() and not rd.name.startswith("_") and self._is_orch(rd) and str(rd) not in self.runs:
                            self.register(rd)

    @staticmethod
    def _is_orch(rd: Path) -> bool:
        try:
            return json.loads(_rd(rd / "run.json") or "{}").get("driver") == "orch"
        except ValueError:
            return False

    def _save_registry(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.registry_path.write_text(json.dumps(sorted(self.runs), ensure_ascii=False, indent=1), encoding="utf-8")

    def register(self, rd: Path) -> dict:
        with self.lock:
            st = self._load_run(rd)
            self._save_registry()
        if self.on_register:
            self.on_register(rd)
        return st

    def _persist_esc(self, st: dict, e: dict) -> None:
        try:
            self.store.upsert_esc(st, e)
        except Exception as ex:  # noqa: BLE001
            self.log(f"escalation log failed: {ex!r}")

    def _load_run(self, rd: Path) -> dict:
        p = rd / "state" / "orch.json"
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = json.loads(_rd(rd / "run.json") or "{}")
            st = {"version": 1, "status": "DRAFT", "slug": meta.get("slug") or rd.name, "repo": meta.get("repo") or str(rd.parent.parent.parent),
                  "created": utcnow(), "tasks": {}, "escalations": {}, "flags": {}}
        st["run_dir"] = str(rd)
        for e in (st.get("escalations") or {}).values():  # backfill the escalation log (runs from before orch_schema 1)
            self._persist_esc(st, e)
        st["_saved"] = json.dumps({k: v for k, v in st.items() if k != "_saved"}, sort_keys=True, ensure_ascii=False)
        self.runs[str(rd)] = st
        return st

    def save(self, st: dict) -> None:
        body = {k: v for k, v in st.items() if k != "_saved"}
        s = json.dumps(body, sort_keys=True, ensure_ascii=False)
        if s == st.get("_saved"):
            return
        st["updated"] = utcnow()
        body["updated"] = st["updated"]
        p = Path(st["run_dir"]) / "state" / "orch.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
        st["_saved"] = json.dumps(body, sort_keys=True, ensure_ascii=False)

    def find_run(self, ref: str | None) -> dict | None:
        if not ref:
            return None
        with self.lock:
            if ref in self.runs:
                return self.runs[ref]
            hits = [st for st in self.runs.values() if st["slug"] == ref or Path(st["run_dir"]).name == ref]
            return hits[0] if len(hits) == 1 else None

    # ------------------------------------------------------------------ events
    def emit(self, kind: str, st: dict | None, task: Any = None, text: str = "", esc_id: str | None = None) -> None:
        with self.cond:
            ev = {"ts": utcnow(), "kind": kind, "run": st["slug"] if st else None, "task": task, "esc_id": esc_id, "text": text[:300]}
            self._pending_events.append((ev, st["run_dir"] if st else None))
            self._flush_events()
        self.log(f"event {kind} {st['slug'] if st else ''} #{task} {esc_id or ''} {text[:120]}")

    def flush_events(self) -> int:
        with self.cond:
            return self._flush_events()

    def _flush_events(self) -> int:
        """Persist queued events in order. seq comes only from the DB: on a write failure the event stays queued (retried on
        the next emit / tick) and seq does not move, so no cursor can ever point at a number the DB later re-uses."""
        n = 0
        while self._pending_events:
            ev, run_dir = self._pending_events[0]
            try:
                seq = self.store.append(ev | {"run_dir": run_dir})
            except Exception as ex:  # noqa: BLE001  (DB busy/locked: keep the daemon going, retry later)
                if not self._store_failing:
                    self.log(f"event store failed, {len(self._pending_events)} event(s) queued: {ex!r}")
                self._store_failing = True
                break
            self._store_failing = False
            self._pending_events.pop(0)
            if seq <= self.seq:  # DB went backwards (replaced/restored): old cursors must see a gap, not re-used numbers
                self.log(f"event seq diverged (db {seq} <= memory {self.seq}): new event generation")
                self.gen = self.store.bump_gen()
                self.events = [e for e in self.store.recent(500) if e["seq"] != seq]
            elif seq > self.seq + 1 and self.seq:  # someone else wrote into the feed: re-sync the in-memory tail
                self.events = [e for e in self.store.recent(500) if e["seq"] != seq]
            self.seq = seq
            ev["seq"] = seq
            self.events.append(ev)
            del self.events[:-500]
            n += 1
        if n:
            self.cond.notify_all()
        return n

    def cursor(self) -> str:
        return f"{self.gen}:{self.seq}"

    def touch_lead(self) -> None:
        self.last_lead = time.time()

    def lead_connected(self) -> bool:
        """For the UI: someone is waiting right now or the lead touched the API recently."""
        return self.waiting_now() or (time.time() - self.last_lead) < self.lead_idle

    def live_waiters(self) -> list[dict]:
        now = self.now()
        out = []
        for wid, w in list(self.bg_waiters.items()):
            alive = (w.get("inflight") or now - w["last_seen"] <= self.waiter_ttl) and pid_alive(w.get("pid")) \
                and not (w.get("until") and now > float(w["until"]) + 5)
            if alive:
                out.append({"id": wid, **{k: v for k, v in w.items() if k != "inflight"}})
            elif now - w["last_seen"] > 3600:
                self.bg_waiters.pop(wid, None)
        return out

    def waiting_now(self) -> bool:
        """The lead will hear about a new escalation without Telegram: an MCP wait is blocked right now or a background
        orch_wait.py is alive (heartbeat fresh, pid alive, not past its --max)."""
        return self.waiters > 0 or bool(self.live_waiters())

    def waiter_bye(self, wid: str) -> None:
        with self.lock:
            self.bg_waiters.pop(wid, None)

    def _parse_cursor(self, cursor: str | None) -> tuple[int, bool]:
        try:
            g, s = (cursor or "").split(":")
            if int(g) != self.gen or int(s) > self.seq:
                return 0, True
            seq = int(s)
        except ValueError:
            return 0, bool(cursor)
        if seq and self.events and self.events[0]["seq"] > seq + 1:  # older than the memory tail: pruned from the DB?
            try:
                oldest = self.store.oldest_seq()
                if oldest and oldest > seq + 1:
                    return seq, True
            except Exception:  # noqa: BLE001
                pass
        return seq, False

    def wait(self, cursor: str | None, timeout: float, limit: int = 50, client: str | None = None,
             waiter: dict | None = None) -> dict:
        """Long-poll the event feed. Never drops events: returns at most `limit` events after the cursor, the cursor of the
        LAST RETURNED event and has_more=True when more are queued (call again at once). gap=True means the cursor is from
        another generation / the future / pruned history: then open_escalations is the source of truth."""
        timeout = max(0.0, min(25.0, float(timeout)))
        limit = max(1, min(500, int(limit or 50)))
        lead = client in LEAD_CLIENTS
        if not cursor and lead and self.lead_cursor:
            cursor = self.lead_cursor
        deadline = time.time() + timeout
        with self.cond:
            seq, gap = self._parse_cursor(cursor)
            wid = None
            if waiter and waiter.get("id"):
                wid = str(waiter["id"])[:64]
                w = self.bg_waiters.setdefault(wid, {"started": utcnow()})
                w.update(pid=waiter.get("pid"), until=waiter.get("until"), last_seen=self.now(), inflight=True,
                         client=client or "orch_wait")
            self.waiters += 0 if wid else 1
            try:
                while not gap and self.seq <= seq and time.time() < deadline:
                    self.cond.wait(max(0.05, deadline - time.time()))
            finally:
                self.waiters -= 0 if wid else 1
                if wid and wid in self.bg_waiters:
                    self.bg_waiters[wid].update(last_seen=self.now(), inflight=False)
                self.touch_lead()
            if gap or not cursor:  # unknown position: the recent tail + current cursor (escalations come via open_escalations)
                evs, has_more, cur = list(self.events[-limit:]), False, self.cursor()
            else:
                evs = self.events_since(seq, limit + 1)
                has_more = len(evs) > limit
                evs = evs[:limit]
                cur = f"{self.gen}:{evs[-1]['seq'] if evs else seq}"
            if lead and cur != self.lead_cursor and (evs or gap or not self.lead_cursor):
                self.lead_cursor = cur
                try:
                    self.store.set_meta("lead_cursor", cur)
                except Exception:  # noqa: BLE001
                    pass
            return {"cursor": cur, "gap": gap, "timed_out": not evs, "has_more": has_more, "events": evs,
                    "open_escalations": self.escalations(None, brief=False), "unacked": self.unacked()}

    def events_since(self, seq: int, limit: int = 500) -> list[dict]:
        """Events after seq: from the in-memory tail when it covers seq, else from orch.db (e.g. a cursor from before a restart)."""
        if self.events and self.events[0]["seq"] <= seq + 1:
            return [e for e in self.events if e["seq"] > seq][:limit]
        try:
            return self.store.since(seq, limit)
        except Exception as ex:  # noqa: BLE001
            self.log(f"event store read failed: {ex!r}")
            return [e for e in self.events if e["seq"] > seq]

    # ------------------------------------------------------------------ helpers
    def _plan(self, st: dict) -> tuple[str, bool, list[pf.PlanTask]]:
        text, crlf = pf.read(Path(st["run_dir"]) / "PLAN.md")
        return text, crlf, pf.parse(text)

    def _set_plan_status(self, st: dict, num: int, status: str) -> None:
        p = Path(st["run_dir"]) / "PLAN.md"
        text, crlf = pf.read(p)
        t = pf.task(text, num)
        if t and t.status != status:
            pf.write(p, pf.set_status(text, num, status), crlf)

    def _append_plan(self, st: dict, num: int, block: str) -> None:
        p = Path(st["run_dir"]) / "PLAN.md"
        text, crlf = pf.read(p)
        pf.write(p, pf.append_to_task(text, num, block), crlf)

    def _tlog(self, t: dict, msg: str) -> None:
        t.setdefault("log", []).append([utcnow(), msg])
        del t["log"][:-40]

    def _orch_meta(self, st: dict) -> dict:
        try:
            return json.loads(_rd(Path(st["run_dir"]) / "run.json") or "{}").get("orch") or {}
        except ValueError:
            return {}

    def _tree(self, st: dict) -> Path:
        return Path(st.get("repo") or Path(st["run_dir"]).parent.parent.parent)

    # ------------------------------------------------------------------ isolation of parallel tasks (worktree | barrier)
    def _task_tree(self, st: dict, t: dict | None) -> Path:
        """Where this task's roles and gate work: its own worktree (isolation=worktree) or the run tree."""
        if t and t.get("wt"):
            return Path(t["wt"])
        return self._tree(st)

    @staticmethod
    def _tree_kw(t: dict | None) -> dict:
        return {"tree": Path(t["wt"])} if t and t.get("wt") else {}

    def isolation(self, st: dict, num: int | None = None, pt: pf.PlanTask | None = None) -> str:
        """Run override (submit_plan isolation=) > scheme `isolation` > Settings (orch.isolation) > worktree."""
        try:
            sch_iso = (self.scheme(st, num, pt) or {}).get("isolation")
        except Exception:  # noqa: BLE001
            sch_iso = None
        for cand in (st.get("isolation"), sch_iso, self.isolation_default):
            if cand in iso.MODES:
                return cand
        return iso.DEFAULT_MODE

    def _busy_in_tree(self, tree: Path, stages: set[str], me: tuple[str, str] | None = None) -> list[str]:
        """Tasks of any run in one of `stages` that work in this very tree (shared tree, not their own worktree)."""
        key = iso.norm(tree)
        out = []
        for st in self.runs.values():
            for n, t in st["tasks"].items():
                stage = t.get("stage")
                if stage not in stages or (me and (st["slug"], str(n)) == me):
                    continue
                if iso.norm(self._task_tree(st, t)) == key:
                    who = f"#{n} {ENGINE_STAGES.get(stage) or stage.lower()}"
                    out.append(who if not me or st["slug"] == me[0] else f"{st['slug']}{who}")
        return out

    def _set_wait(self, t: dict, why: str) -> None:
        if t.get("wait") != why:
            t["wait"] = why
            self._tlog(t, why)

    def _gate_slot(self, st: dict, t: dict) -> str | None:
        """One gate at a time in a shared tree; gates in worktrees share max_parallel_gates slots of the run tree."""
        main = iso.norm(self._tree(st))
        slots = [f"{main}#{i}" for i in range(self.max_gates)] if t.get("wt") else [f"{main}#0"]
        return next((s for s in slots if s not in self.gate_busy), None)

    def _ensure_tree(self, st: dict, num: int, t: dict, pt: pf.PlanTask | None) -> bool:
        """Before a writer (coder / QA / designer CLI / best-of) starts: give the task its own worktree (isolation=worktree)
        or check the shared-tree barrier. False = not now; t["wait"] says why (shown in the UI)."""
        if t.get("wt"):
            if Path(t["wt"]).is_dir():
                return True
            self._tlog(t, f"worktree пропал ({t['wt']}): создаю заново")
            for k in ("wt", "wt_base", "wt_snap"):
                t.pop(k, None)
        main = self._tree(st)
        me = (st["slug"], str(num))
        mode = self.isolation(st, num, pt)
        if mode == "worktree" and not t.get("iso_fallback") and not iso.is_git_tree(main):
            t["iso_fallback"] = "дерево прогона не git-репозиторий"
        if mode == "worktree" and not t.get("iso_fallback"):
            writers = self._busy_in_tree(main, iso.WRITER_STAGES, me)
            if writers:  # someone still writes in the shared tree (run started before worktrees): no half-written snapshot
                self._set_wait(t, f"ждёт снимок дерева: в общем дереве ещё пишет {', '.join(writers)}")
                return False
            wt = self.wt_root / f"{st['slug']}-t{num}"
            base = self.wt_root / f"{st['slug']}-t{num}.base"
            try:
                if wt.exists():
                    self.runner.worktree_remove(main, wt)
                    shutil.rmtree(wt, ignore_errors=True)
                wt.parent.mkdir(parents=True, exist_ok=True)
                code, out = self.runner.worktree_add(main, wt)
                if code != 0:
                    raise RuntimeError(f"git worktree add: exit {code}: {str(out).strip()[-300:]}")
                snap = iso.snapshot(main, wt, base)
            except Exception as ex:  # noqa: BLE001
                t["iso_fallback"] = clip(str(ex), 300)
                self.log(f"worktree for {st['slug']}#{num} failed: {ex!r}")
                try:
                    self.runner.worktree_remove(main, wt)
                except Exception:  # noqa: BLE001
                    pass
                self.emit("isolation", st, num, f"worktree не создан, работаю в общем дереве с барьером: {clip(str(ex), 160)}")
            else:
                t.update(wt=str(wt), wt_base=str(base), wt_snap=snap, isolation="worktree")
                t.pop("wait", None)
                t.pop("merged", None)
                self._tlog(t, f"свой worktree {wt} (HEAD {snap.get('head', '')[:8]} + снимок {len(snap.get('copied', []))} изменённых файлов)")
                self.emit("worktree", st, num, f"свой worktree: {wt}")
                return True
        # barrier: shared tree; no writer starts while a gate builds/tests this tree or waits for it
        t["isolation"] = "barrier"
        gates = self._busy_in_tree(main, iso.GATE_STAGES, me)
        if gates:
            self._set_wait(t, f"ждёт: в общем дереве идёт gate {', '.join(gates)} (isolation: barrier)")
            return False
        queued = self._busy_in_tree(main, {"GATE_PENDING", "RED_PENDING"}, me)
        if queued:
            self._set_wait(t, f"ждёт: gate {', '.join(queued)} в очереди на общее дерево (isolation: barrier)")
            return False
        t.pop("wait", None)
        return True

    # ------------------------------------------------------------------ leftover processes / engine watchdog (fix 1)
    def _sweep_wt(self, st: dict, t: dict, why: str) -> None:
        """Kill what still runs from the task's own worktree (never the shared run tree), started before now."""
        wt = t.get("wt")
        if not wt or not (self.threaded and self.sweep_procs):
            return
        cutoff = time.time()

        def run():
            try:
                hits = pr.sweep(wt, older_than=cutoff)
            except Exception as ex:  # noqa: BLE001
                self.log(f"sweep {wt} failed: {ex!r}")
                return
            if hits:
                with self.lock:
                    self._tlog(t, f"{why}: убиты оставшиеся процессы из worktree: "
                               + ", ".join(f"{n}:{pid}" for pid, n in hits[:10]))
        threading.Thread(target=run, daemon=True, name=f"sweep-{st['slug']}").start()

    def _kill_engine(self, st: dict, t: dict, why: str) -> None:
        """The lead decided not to wait for a running role: kill its run_engine worker tree (worker_pid) + worktree leftovers."""
        tag = t.get("tag")
        if not tag:
            return
        try:
            card = json.loads((Path(st["run_dir"]) / "participants" / f"{tag}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            card = {}
        pid = int(card.get("worker_pid") or 0)
        wt = t.get("wt")
        self._tlog(t, f"{why}: гашу движок {tag}" + (f" (worker pid {pid})" if pid else ""))
        if not (self.threaded and self.sweep_procs):
            return
        cutoff = time.time()

        def run():
            try:
                if pid:
                    me = next((p for p in pr.snapshot() if p["pid"] == pid), None)
                    if me and "run_engine.py" in me["cmd"] and tag in me["cmd"]:  # not a reused pid
                        pr.kill_tree(pid)
                if wt:
                    pr.sweep(wt, older_than=cutoff)
            except Exception as ex:  # noqa: BLE001
                self.log(f"kill engine {tag} failed: {ex!r}")
        threading.Thread(target=run, daemon=True, name=f"kill-{tag}").start()

    def _idle_check(self, st: dict, num: int, t: dict) -> None:
        lim = self.engine_idle_min
        tag = t.get("tag")
        if not lim or lim <= 0 or not tag or t.get("review_plan") or t.get("jobs"):
            return
        d = Path(st["run_dir"]) / "runs" / tag
        last = max(_ts(t.get("launched")), float(t.get("idle_ack") or 0))
        for f in ("stream.jsonl", "out.txt"):
            try:
                last = max(last, (d / f).stat().st_mtime)
            except OSError:
                pass
        idle = self.now() - last
        if not last or idle < lim * 60:
            return
        mins = int(idle // 60)
        excerpt = (f"Роль {tag} не пишет в {d}\\stream.jsonl / out.txt уже {mins} мин (порог engine_idle_min={lim:g}).\n"
                   "Частая причина: агент ждёт фоновый процесс (dotnet run, dev-сервер), который сам запустил.\n"
                   "- accept: ждать дальше (сторож перевзведётся на следующие engine_idle_min)\n"
                   "- retry_with_brief / edit_task / block: orchd убьёт движок (worker_pid) и процессы из worktree задачи")
        eid = self.escalate(st, num, "E8", f"движок молчит {mins} мин: {tag}", excerpt)
        st["escalations"][eid]["idle"] = tag
        self._persist_esc(st, st["escalations"][eid])


    def _drop_wt(self, st: dict, num: int, t: dict, keep: bool = False) -> None:
        """Remove the task's worktree (after the merge, or on close: keep=True copies the task's files to state/wt-keep)."""
        wt = t.get("wt")
        if not wt:
            return
        main = self._tree(st)
        if keep and Path(wt).is_dir():
            dest = Path(st["run_dir"]) / "state" / "wt-keep" / f"task-{num}-r{t.get('round', 1)}"
            try:
                kept = iso.keep_copy(wt, t.get("wt_base") or wt, t.get("wt_snap") or {}, main, dest)
                if kept:
                    self._tlog(t, f"файлы задачи из worktree сохранены в {dest} ({len(kept)})")
            except Exception as ex:  # noqa: BLE001
                self.log(f"keep copy {wt} failed: {ex!r}")
        base = t.get("wt_base")
        for k in ("wt", "wt_base", "wt_snap"):
            t.pop(k, None)
        t["wt_removed"] = wt

        def rm():
            try:
                self.runner.worktree_remove(main, Path(wt))
            except Exception as ex:  # noqa: BLE001
                self.log(f"worktree remove failed {wt}: {ex!r}")
            shutil.rmtree(wt, ignore_errors=True)
            if base:
                shutil.rmtree(base, ignore_errors=True)

        if self.threaded:  # bin/obj of a big solution: do not hold the lock while deleting
            threading.Thread(target=rm, daemon=True, name=f"wt-rm-{num}").start()
        else:
            rm()

    def _merge_back(self, st: dict, num: int, t: dict, force: bool = False) -> bool:
        """After the lead's acceptance: carry the task's own diff (worktree vs its snapshot) into the run tree."""
        main, wt = self._tree(st), Path(t["wt"])
        if not wt.is_dir():
            self._tlog(t, f"worktree {wt} не найден: переносить нечего")
            t["merged"] = "missing"
            self._drop_wt(st, num, t)
            return True
        try:
            res = iso.merge_back(main, wt, Path(t.get("wt_base") or wt), t.get("wt_snap") or {}, force=force)
        except Exception as ex:  # noqa: BLE001
            res = {"ok": False, "conflicts": [], "files": [], "applied": [], "error": repr(ex)}
        if res["ok"]:
            t["merged"] = utcnow()
            t["merge"] = {"applied": res["applied"][:200], "files": len(res["files"]), "kept_main": res["conflicts"][:50]}
            t.pop("merge_conflict", None)
            self._tlog(t, f"diff задачи перенесён в основное дерево: {len(res['applied'])} файл(ов)"
                       + (f"; как в основном дереве (свёл lead): {', '.join(res['conflicts'][:10])}" if res["conflicts"] else ""))
            self.emit("merged", st, num, f"worktree → основное дерево: {len(res['applied'])} файл(ов)")
            self._drop_wt(st, num, t)
            return True
        t["merge_conflict"] = res["conflicts"] or ["(ошибка переноса)"]
        why = (f"конфликт переноса diff задачи из worktree в основное дерево: {len(res['conflicts'])} файл(ов)" if res["conflicts"]
               else f"перенос diff задачи из worktree не удался: {res.get('error')}")
        self.escalate(st, num, "E8", why, brief=self._merge_brief(st, num, t, why, res))
        return False

    def _merge_brief(self, st: dict, num: int, t: dict, why: str, res: dict) -> str:
        main, wt, base = self._tree(st), t.get("wt"), t.get("wt_base")
        lines = [f"# E8 MERGE_CONFLICT — {st['slug']} #{num}", f"Почему: {why}",
                 "Задача принята (gate/ревью/приёмка прошли в её worktree), но основное дерево за это время изменилось в тех же файлах.",
                 "Ничего не записано: основное дерево не тронуто.",
                 f"- основное дерево: {main}", f"- worktree задачи: {wt}", f"- база (снимок на старте задачи): {base}",
                 "## Конфликтные файлы"]
        for f in res.get("conflicts", [])[:30]:
            lines.append(f"- {f}   ·  git merge-file -p \"{main}\\{f}\" \"{base}\\{f}\" \"{wt}\\{f}\"")
        other = [f for f in res.get("files", []) if f not in res.get("conflicts", [])]
        if other:
            lines.append(f"Без конфликта перенесутся: {', '.join(other[:20])}" + (" …" if len(other) > 20 else ""))
        lines += ["## Решения (resolve)",
                  "- accept: ты сам свёл конфликтные файлы в основном дереве; orchd перенесёт остальные файлы задачи, конфликтные оставит как есть, worktree удалит",
                  "- retry_with_brief: копия файлов задачи → state/wt-keep, worktree пересоздаётся от текущего дерева, кодер делает задачу заново (note = что учесть)",
                  "- edit_task: то же, но по исправленной секции PLAN",
                  "- block: задача стоит, worktree остаётся для разбора"]
        return clip("\n".join(lines), BRIEF_MAX)

    def running_engines(self) -> int:
        n = 0
        for st in self.runs.values():
            n += len(st.get("scouts") or []) if st.get("status") == "SCOUTING" else 0
            n += sum(len(b["areas"]) for b in st.get("scout_batches") or [] if b.get("status") == "running")
            for t in st["tasks"].values():
                if t.get("stage") in ENGINE_STAGES:
                    n += len(t.get("jobs") or []) or 1
        return n

    # ------------------------------------------------------------------ schemes
    def scheme_name(self, st: dict, num: int | None = None, pt: pf.PlanTask | None = None) -> str:
        t = st["tasks"].get(str(num), {}) if num else {}
        for cand in (t.get("scheme_override"), pt.scheme if pt else None, st.get("scheme"), self.default_scheme, "standard"):
            if cand and self.schemes.raw(cand) is not None:
                return cand
        return "standard"

    def scheme(self, st: dict, num: int | None = None, pt: pf.PlanTask | None = None) -> dict:
        return self.schemes.get(self.scheme_name(st, num, pt)) or self.schemes.get("standard")

    def set_scheme(self, ref: str, scheme: str, task: int | None = None) -> dict:
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        if self.schemes.raw(scheme) is None:
            return {"ok": False, "error": f"нет схемы {scheme}; есть: {self.schemes.names()}"}
        with self.lock:
            if task is None:
                st["scheme"] = scheme
            else:
                t = st["tasks"].get(str(task))
                if t is None:
                    return {"ok": False, "error": "no such task (submit_plan first)"}
                t["scheme_override"] = scheme
            self.save(st)
            self.emit("scheme", st, task, f"схема → {scheme}")
        self.tick(st)
        return {"ok": True, "run": st["slug"], "task": task, "scheme": scheme}

    def _job_done(self, st: dict, tag: str, since: str | None) -> int | None:
        done = Path(st["run_dir"]) / "runs" / tag / ".done"
        try:
            if not done.is_file() or done.stat().st_mtime + 2 < _ts(since):
                return None
            return int(_rd(done).strip() or "1")
        except (OSError, ValueError):
            return 1

    def _usage_of(self, rd: Path, tag: str) -> dict | None:
        try:
            d = json.loads((rd / "runs" / tag / "usage.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return {"tag": tag, "total": d.get("total_tokens"), "in": d.get("input_tokens"), "out": d.get("output_tokens"),
                "cache_read": d.get("cache_read_tokens"), "cache_write": d.get("cache_write_tokens"), "model": d.get("model"),
                "session": d.get("session_id")}

    def _add_job_usage(self, t: dict, rd: Path, tag: str) -> None:
        u = self._usage_of(rd, tag)
        if u:
            t["tokens"] = int(t.get("tokens") or 0) + int(u["total"] or 0)
            t.setdefault("usage", []).append(u)

    def _role_done(self, st: dict, t: dict) -> int | None:
        tag = t.get("tag")
        if not tag:
            return None
        done = Path(st["run_dir"]) / "runs" / tag / ".done"
        if not done.is_file():
            return None
        try:
            if done.stat().st_mtime + 2 < _ts(t.get("launched")):
                return None  # stale marker from an earlier launch
        except OSError:
            return None
        try:
            return int(_rd(done).strip() or "1")
        except ValueError:
            return 1

    def _add_usage(self, st: dict, t: dict) -> None:
        u = Path(st["run_dir"]) / "runs" / (t.get("tag") or "-") / "usage.json"
        try:
            d = json.loads(u.read_text(encoding="utf-8"))
            t["tokens"] = int(t.get("tokens") or 0) + int(d.get("total_tokens") or 0)
            t.setdefault("usage", []).append({"tag": t["tag"], "total": d.get("total_tokens"), "in": d.get("input_tokens"),
                                              "out": d.get("output_tokens"), "cache_read": d.get("cache_read_tokens"),
                                              "model": d.get("model"), "session": d.get("session_id")})
        except (OSError, ValueError):
            pass

    def _mails(self, st: dict, num: int, since: str | None, kinds: set[str] | None = None, open_only: bool = True) -> list[tuple[Path, dict, str]]:
        out = []
        mroot = Path(st["run_dir"]) / "mail"
        if not mroot.is_dir():
            return out
        for f in sorted(mroot.rglob("*.md")):
            text = _rd(f)
            h = dict(re.findall(r"(?m)^(from|kind|task|ts|Status):\s*(.+?)\s*$", text[:500]))
            if (h.get("task") or "").strip() != str(num):
                continue
            if open_only and (h.get("Status") or "").upper() != "OPEN":
                continue
            if kinds and (h.get("kind") or "").upper() not in kinds:
                continue
            if since and _ts(h.get("ts")) + 2 < _ts(since):
                continue
            out.append((f, h, text))
        return out

    def _ack(self, st: dict, num: int) -> None:
        for f, h, _ in self._mails(st, num, None, {"DONE", "ENGINE_DONE", "ENGINE_EXIT", "REVIEW", "ACCEPT", "QA"}):
            try:
                self.runner.ack(Path(st["run_dir"]), f)
            except Exception as ex:  # noqa: BLE001
                self.log(f"ack failed {f}: {ex}")

    def _archive(self, st: dict, num: int, t: dict) -> str:
        rep = Path(st["run_dir"]) / "reports"
        dst = rep / "history" / f"task-{num}-round-{t.get('round', 1)}"
        moved = []
        for pat in (f"review-{num}.md", f"review-{num}-*.md", f"accept-{num}.md", f"gate-{num}.md", f"coder-*-task-{num}.md"):
            for f in rep.glob(pat):
                dst.mkdir(parents=True, exist_ok=True)
                shutil.move(str(f), str(dst / f.name))
                moved.append(f.name)
        t["round"] = int(t.get("round", 1)) + 1
        return str(dst.relative_to(Path(st["run_dir"]))) if moved else ""

    # ------------------------------------------------------------------ excerpts / briefs
    def _gate_excerpt(self, st: dict, num: int, extra: str = "") -> str:
        text = _rd(Path(st["run_dir"]) / "reports" / f"gate-{num}.md") or extra
        lines = text.splitlines()
        out, take = [], False
        for l in lines[1:]:
            if l.startswith("###"):
                take = bool(re.search(r"FAIL|MODIFIED|ERROR", l))
                if take or "warning" in l:
                    out.append(l)
                continue
            if (take and l.strip()) or re.search(r"\berror\b|ERROR|\bfailed\b|Failed", l):
                out.append(l)
        return clip("\n".join(out[:30] or lines[:25]), 2500)

    def _review_excerpt(self, st: dict, num: int, name: str = "review") -> str:
        lines = _rd(Path(st["run_dir"]) / "reports" / f"{name}-{num}.md").splitlines()
        body = [l for l in lines[1:] if l.strip()]
        return clip("\n".join(body[:40]), 2500)

    def _verdicts(self, st: dict, num: int) -> str:
        rep = Path(st["run_dir"]) / "reports"
        v = []
        for name, p in (("gate", f"gate-{num}.md"), ("review", f"review-{num}.md"), ("accept", f"accept-{num}.md")):
            fl = first_line(rep / p)
            v.append(f"{name}: {fl or '—'}")
        return "; ".join(v)

    def build_brief(self, st: dict, num: int | None, code: str, why: str, excerpt: str = "", with_diff: bool = False) -> str:
        rd = Path(st["run_dir"])
        lines = [f"# {code} {ESC_KINDS[code]} — {st['slug']}" + (f" #{num}" if num else ""), f"Почему: {why}"]
        links = [f"- PLAN: {rd / 'PLAN.md'}" + (f" (секция `## Task {num}`)" if num else "")]
        if num:
            text, _, tasks = self._plan(st)
            pt = next((x for x in tasks if x.num == num), None)
            t = st["tasks"].get(str(num), {})
            lines.append(f"Задача: {pt.title if pt else '?'} | PLAN: {pt.status if pt else '?'} | этап до паузы: {t.get('paused_from') or t.get('stage')}"
                         f" | запусков кодера: {t.get('coder_runs', 0)} | авто-повторов: {t.get('auto_retries', 0)}/{self.max_auto}"
                         f" | токенов (точно): {fmt_n(t.get('tokens', 0))}")
            lines.append(f"Вердикты: {self._verdicts(st, num)}")
            rep = rd / "reports"
            for f in sorted(set(rep.glob(f"*-{num}.md")) | set(rep.glob(f"review-{num}-*.md")) | set(rep.glob(f"coder-*-task-{num}.md"))):
                links.append(f"- {f}")
            if t.get("tag"):
                links.append(f"- вывод роли: {rd / 'runs' / t['tag'] / 'out.txt'}")
            hist = rep / "history"
            if hist.is_dir():
                links.append(f"- прошлые раунды: {hist}")
            if t.get("wt"):
                lines.append(f"Код задачи — в её worktree {t['wt']} (isolation=worktree); в основное дерево {self._tree(st)} "
                             "orchd перенесёт diff после твоего accept (конфликт → E8).")
            if with_diff and pt and pt.paths:
                tree = self._task_tree(st, t)
                stat = self.runner.git(tree, "diff", "--stat", "--", *pt.paths).strip().splitlines()
                unt = self.runner.git(tree, "status", "--short", "--", *pt.paths).strip().splitlines()
                lines.append("Diff (" + f"git -C \"{tree}\" diff -- {' '.join(pt.paths)}" + "):")
                lines += ["    " + l for l in stat[-12:]] or ["    (нет изменений в git diff)"]
                new = [l for l in unt if l.startswith("??")]
                if new:
                    lines.append("Новые неотслеживаемые файлы: " + ", ".join(l[3:] for l in new[:10]))
        if excerpt:
            lines += ["## Выдержка", excerpt]
        lines += ["## Файлы"] + links
        opts = OPTIONS[code]
        lines += ["## Решения (resolve)"] + [f"- {o}: {DECISION_HELP[o]}" for o in opts]
        return clip("\n".join(lines), BRIEF_MAX)

    def escalate(self, st: dict, num: int | None, code: str, why: str, excerpt: str = "", with_diff: bool = False,
                 brief: str | None = None) -> str:
        eid = f"e{uuid.uuid4().hex[:6]}"
        t = st["tasks"].get(str(num)) if num else None
        if t is not None:
            t["paused_from"] = t.get("stage")
            t["stage"] = "ESCALATED"
            t["esc"] = eid
            self._tlog(t, f"escalated {code}: {why}")
        text = brief or self.build_brief(st, num, code, why, excerpt, with_diff)
        esc = {"id": eid, "code": code, "kind": ESC_KINDS[code], "task": num, "why": why, "created": utcnow(),
               "status": "open", "options": OPTIONS[code], "brief": text,
               # Telegram after tg_delay_sec unless resolved/acked by then (delivery to the lead does not cancel it);
               # kept in orch.json, so a service restart inside the delay neither loses nor duplicates the message
               "tg_pending": True, "tg_due": self.now() + max(0.0, self.tg_delay_sec)}
        st["escalations"][eid] = esc
        self._persist_esc(st, esc)
        d = Path(st["run_dir"]) / "state" / "escalations"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{eid}.md").write_text(text, encoding="utf-8")
        self.save(st)
        self.emit("escalation", st, num, f"{code} {ESC_KINDS[code]}: {why}", eid)
        self._wh(lambda: whk.escalation_payload(st, esc))
        if self.notifier:
            self.notify_ev.set()
            if not self.threaded:
                self.notify_tick()
        return eid

    def _wh(self, build: Callable[[], dict]) -> None:
        """External lead webhook (non-blocking queue; any error is swallowed so orchd never stalls on it)."""
        h = self.lead_webhook
        if h is None:
            return
        try:
            h.enqueue(build())
        except Exception as ex:  # noqa: BLE001
            self.log(f"lead_webhook enqueue failed: {type(ex).__name__}")

    # ------------------------------------------------------------------ telegram: queue, retries with backoff, reminders
    def _tg_enqueue(self, key: str, text: str) -> None:
        self.tg_outbox.append({"key": key, "text": text, "attempts": 0, "next_at": 0.0})
        self.notify_ev.set()
        if not self.threaded:
            self.notify_tick()

    def _notify_run_finished(self, st: dict, outcome: str, ended: str | None = None) -> None:
        if st.get("flags", {}).get("tg_run_finished"):
            return
        if not self.notifier:
            return
        ended = ended or utcnow()
        try:
            _, _, tasks = self._plan(st)
        except OSError:
            tasks = []
        text = format_run_done_from_state(st, tasks, outcome, str(st.get("status") or outcome), ended, self.cost_fn)
        st.setdefault("flags", {})["tg_run_finished"] = True
        self._tg_enqueue(f"run-finished:{st.get('slug')}", text)

    def notify_tick(self) -> int:
        """Called by the service every few seconds (and right after an escalation). Sends due messages outside the lock;
        a failed send is retried with exponential backoff (5 s … 10 min, tg_max_attempts). Reminder for an open escalation
        that nobody acked: after tg_reminder_min minutes, repeated up to tg_max_reminders times."""
        if not self.notifier:
            return 0
        now = self.now()
        with self.lock:
            for st in self.runs.values():  # first message of an escalation: after tg_delay_sec, only if still open + unacked
                for e in st["escalations"].values():
                    if not e.get("tg_pending"):
                        continue
                    if e["status"] != "open" or e.get("acked"):
                        e.pop("tg_pending", None)
                        e["tg_skipped"] = "resolved" if e["status"] != "open" else "acked"
                        self.save(st)
                        continue
                    if now >= float(e.get("tg_due") or 0):
                        e.pop("tg_pending", None)
                        e["tg_sent"] = utcnow()
                        self.save(st)
                        num = e.get("task")
                        self.tg_outbox.append({"key": e["id"], "esc": True, "attempts": 0, "next_at": 0.0, "text":
                                               f"team-orch: {e['code']} {e.get('kind')}\n{st['slug']}" + (f" #{num}" if num else "")
                                               + f"\n{e.get('why', '')}\nesc_id={e['id']}"})
            if self.tg_reminder_min > 0:
                for st in self.runs.values():
                    for e in st["escalations"].values():
                        n = int(e.get("reminded") or 0)
                        if e["status"] != "open" or e.get("acked") or n >= self.tg_max_reminders:
                            continue
                        if now >= _ts(e.get("created")) + self.tg_reminder_min * 60 * (n + 1):
                            e["reminded"] = n + 1
                            self._persist_esc(st, e)
                            self.save(st)
                            mins = int((now - _ts(e.get("created"))) // 60)
                            seen = f"доставлена lead {e['delivered'][11:16]}Z, " if e.get("delivered") else "lead её ещё не видел, "
                            self.tg_outbox.append({"key": e["id"], "esc": True, "attempts": 0, "next_at": 0.0, "text":
                                                   f"⏰ team-orch: эскалация ждёт {mins} мин ({seen}не подтверждена)\n"
                                                   f"{e['code']} {e.get('kind')} {st['slug']}" + (f" #{e['task']}" if e.get("task") else "")
                                                   + f"\n{e.get('why', '')}\nesc_id={e['id']}"})
            for m in list(self.tg_outbox):  # an escalation resolved/acked while its message waited for a retry: drop it
                if m.get("esc"):
                    _st, e = self._find_esc(m["key"])
                    if e is None or e["status"] != "open" or e.get("acked"):
                        self.tg_outbox.remove(m)
            due = [m for m in self.tg_outbox if m["next_at"] <= now]
        sent = 0
        for m in due:
            err = None
            try:
                self.notifier(m["text"])
            except Exception as ex:  # noqa: BLE001  (notifier errors never contain the token: notify.py scrubs them)
                err = f"{type(ex).__name__}: {ex}"[:200]
            with self.lock:
                if err is None:
                    if m in self.tg_outbox:
                        self.tg_outbox.remove(m)
                    sent += 1
                    continue
                m["attempts"] += 1
                if m["attempts"] >= self.tg_max_attempts:
                    if m in self.tg_outbox:
                        self.tg_outbox.remove(m)
                    self.log(f"telegram: gave up after {m['attempts']} attempts ({m['key']}): {err}")
                else:
                    m["next_at"] = self.now() + min(600.0, 5.0 * 2 ** (m["attempts"] - 1))
                    self.log(f"telegram send failed (attempt {m['attempts']}, {m['key']}), retry in {int(m['next_at'] - self.now())}s: {err}")
        return sent

    # ------------------------------------------------------------------ public API
    def start_run(self, repo: str, name: str, title: str = "", goal: str = "", worktree: bool = False, base: str | None = None,
                  scheme: str | None = None, paths: list[str] | None = None, ub: str | None = None) -> dict:
        if scheme and self.schemes.raw(scheme) is None:
            return {"ok": False, "error": f"нет схемы {scheme}; есть: {self.schemes.names()}"}
        if ub not in (None, "", "on", "off", "scheme"):
            return {"ok": False, "error": "ub: on|off|scheme"}
        kw = {"runs_root": str(self.runs_root)} if self.runs_root is not None else {}
        code, out = self.runner.init_run(repo, name, title, goal, worktree, base, **kw)
        rd = run_dir_from_output(out)
        if code != 0 or not rd:
            return {"ok": False, "error": "init_run failed", "output": out[-2000:]}
        self._strip_template_ub(rd / "PLAN.md")
        meta_p = rd / "run.json"
        meta = json.loads(_rd(meta_p) or "{}")
        meta["driver"] = "orch"
        meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        st = self.register(rd)
        with self.lock:
            st.update(goal=goal, hint_paths=paths or [], scheme=scheme or self.default_scheme)
            if ub in ("on", "off"):
                st["ub"] = ub
            tree = self._tree(st)
            sch = self.scheme(st)
            areas, why = sw.scout_decision(sch, tree, goal, paths)
            rec, rwhy = sw.recommend(goal + " " + title, paths or [], n_areas=len(sw.areas_for(tree, goal, paths)))
            st["recommendation"] = {"scheme": rec, "why": rwhy}
            # scouting is lead-driven now: the area rule is only a hint in E1 (call scout(...) yourself if useful)
            st["scout_hint"] = {"areas": areas, "why": why}
            eid = self.escalate(st, None, "E1", "новый прогон: нужен PLAN.md", brief=self._e1_brief(st))
        return {"ok": True, "run": st["slug"], "run_dir": str(rd), "plan": str(rd / "PLAN.md"), "esc_id": eid,
                "scheme": st["scheme"], "ub": st.get("ub") or "scheme", "ub_resolved": self._ub_resolved(st), "recommendation": st["recommendation"], "scout_hint": st["scout_hint"],
                "next": "прочитай цель/ADR; при необходимости scout(run, areas=[...]) и дождись E9 SCOUT_DONE; потом PLAN.md → submit_plan"}

    # ------------------------------------------------------------------ lead-driven scouting
    def scout(self, ref: str, areas: list[dict], cli: str | None = None, model: str | None = None, goal: str | None = None) -> dict:
        """Lead asks for read-only scouts: one per area {name, paths[], questions[]}. Runs in parallel; when all are done orchd
        opens E9 SCOUT_DONE with a merged compact brief + links to reports/scout-*.md."""
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        if not isinstance(areas, list) or not areas:
            return {"ok": False, "error": "areas: непустой список {name, paths, questions}"}
        with self.lock:
            sch = self.scheme(st)
            sc = sch.get("scout") or {}
            mx = int(sc.get("max") or 5)
            if len(areas) > mx:
                return {"ok": False, "error": f"не больше {mx} областей за вызов (scout.max схемы {sch['name']})"}
            if any(b["status"] == "running" for b in st.get("scout_batches") or []):
                return {"ok": False, "error": "предыдущая разведка ещё идёт; дождись E9 SCOUT_DONE"}
            stage = {"cli": cli or sc.get("cli") or "cursor", "model": model or (sc.get("model") if not cli else None)}
            ecli, emodel = self._eng(stage, "scout")
            if not emodel:
                return {"ok": False, "error": f"нет модели для {ecli}: укажи model= или задай модель по умолчанию на странице «Движки»"}
            if self.engines is not None:
                warn = self.engines.check_stage("scout", {"cli": ecli, "model": emodel}, "scout")
                bad = [w for w in warn if "не найден" in w or "нет адаптера" in w or "не поддерживается" in w]
                if bad:
                    return {"ok": False, "error": "; ".join(bad)}
            rd, tree = Path(st["run_dir"]), self._tree(st)
            bid = f"s{len(st.get('scout_batches') or []) + 1}"
            batch = {"id": bid, "status": "running", "started": utcnow(), "cli": ecli, "model": emodel, "areas": []}
            used = set()
            for a in areas:
                name = str((a or {}).get("name") or "").strip() if isinstance(a, dict) else str(a)
                if not name:
                    return {"ok": False, "error": "у каждой области нужен name"}
                paths = [str(p) for p in ((a.get("paths") if isinstance(a, dict) else None) or [])][:20]
                qs = [str(q) for q in ((a.get("questions") if isinstance(a, dict) else None) or [])][:10]
                slug = re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-").lower() or "area"
                while slug in used:
                    slug += "-x"
                used.add(slug)
                tag = f"scout-{bid}-{slug}"
                report = rd / "reports" / f"scout-{slug}.md"
                prompt = sw.scout_prompt(tree, name, goal or st.get("goal") or "", paths, qs)
                ok, _, out = self.runner.launch_job(rd, tag, emodel, tree, prompt, report, "scout", "-", cli=ecli, context=paths or [name])
                if not ok:
                    return {"ok": False, "error": f"разведчик {name} не стартовал", "output": clip(out, 1500)}
                batch["areas"].append({"name": name, "paths": paths, "questions": qs, "tag": tag, "report": str(report)})
            st.setdefault("scout_batches", []).append(batch)
            self.save(st)
            self.emit("scouts_started", st, None, f"{len(batch['areas'])} разведчиков ({ecli}:{emodel}): "
                      + ", ".join(x["name"] for x in batch["areas"]))
        return {"ok": True, "run": st["slug"], "batch": bid, "cli": ecli, "model": emodel, "areas": [x["name"] for x in batch["areas"]],
                "reports": [x["report"] for x in batch["areas"]], "next": "wait_for_escalation: придёт E9 SCOUT_DONE с выжимкой"}

    def _check_scout_batches(self, st: dict) -> None:
        rd = Path(st["run_dir"])
        for b in st.get("scout_batches") or []:
            if b["status"] != "running":
                continue
            if not all(self._job_done(st, x["tag"], b["started"]) is not None for x in b["areas"]):
                continue
            parts, per = [], max(400, 3200 // max(1, len(b["areas"])))
            for x in b["areas"]:
                u = self._usage_of(rd, x["tag"])
                if u:
                    st.setdefault("run_usage", []).append(u | {"role": "scout"})
                    x["tokens"] = u.get("total")
                x["exit"] = self._job_done(st, x["tag"], b["started"])
                rep = Path(x["report"])
                ok = first_line(rep).upper().startswith("SCOUT")
                x["ok"] = ok
                body = clip("\n".join(l for l in _rd(rep).splitlines()[1:] if l.strip()), per) if ok else \
                    "(разведчик не дал отчёт; см. " + str(rd / "runs" / x["tag"] / "out.txt") + ")"
                parts.append(f"### {x['name']} — {rep}\n{body}")
            b.update(status="done", finished=utcnow())
            self.emit("scouts_done", st, None, f"{len(b['areas'])} разведчиков готовы ({sum(1 for x in b['areas'] if x.get('ok'))} с отчётом)")
            brief = clip("\n".join([f"# E9 SCOUT_DONE — {st['slug']} (разведка {b['id']}, {b['cli']}:{b['model']})",
                                     "Выжимки ниже; полные отчёты — по ссылкам (открывай точечно). Дальше: PLAN.md → submit_plan "
                                     "(E9 закроется сам) или resolve(id, accept).", ""] + parts), BRIEF_MAX)
            self.escalate(st, None, "E9", f"разведка {b['id']} готова: " + ", ".join(x["name"] for x in b["areas"]), brief=brief)

    def submit_plan(self, ref: str, scheme: str | None = None, ub: str | None = None, isolation: str | None = None) -> dict:
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        if isolation not in (None, "", "worktree", "barrier", "settings"):
            return {"ok": False, "error": "isolation: worktree|barrier|settings"}
        if ub not in (None, "", "on", "off", "scheme"):
            return {"ok": False, "error": "ub: on|off|scheme"}
        if scheme and self.schemes.raw(scheme) is None:
            return {"ok": False, "error": f"нет схемы {scheme}; есть: {self.schemes.names()}"}
        if st.get("status") == "SCOUTING" or any(b.get("status") == "running" for b in st.get("scout_batches") or []):
            return {"ok": False, "error": "разведчики ещё работают; дождись E9 SCOUT_DONE"}
        rd = Path(st["run_dir"])
        code, out = self.runner.lint(rd)
        if code not in (0,):
            return {"ok": False, "error": "plan_lint errors", "lint": out[-3000:]}
        with self.lock:
            if scheme:
                st["scheme"] = scheme
            if ub == "scheme":
                st.pop("ub", None)
            elif ub in ("on", "off"):
                st["ub"] = ub
            if isolation == "settings":
                st.pop("isolation", None)
            elif isolation in iso.MODES:
                st["isolation"] = isolation
            _, _, tasks = self._plan(st)
            for pt in tasks:
                st["tasks"].setdefault(str(pt.num), self._new_task(pt))
            st["status"] = "RUNNING"
            st["rules"] = RULES
            for e in st["escalations"].values():
                if e["status"] == "open" and e["code"] in ("E1", "E9"):
                    e.update(status="resolved", resolution={"decision": "submitted", "ts": utcnow()})
                    self._persist_esc(st, e)
            oc, oout = self.runner.overlap(rd)
            if oc == 10 and not st["flags"].get("overlap_ack"):
                self.escalate(st, None, "E5", "teams_overlap: пути задач пересекаются с другими активными прогонами/незакоммиченными файлами",
                              clip(oout, 2000))
            recs = []
            for pt in tasks:
                r, why = sw.recommend(pt.title + "\n" + pt.body, pt.paths, pt.qa)
                tsch = self.scheme(st, pt.num, pt)
                ubs = {role: self.ub_for(st, pt.num, pt, tsch, role, stg)[0]
                       for role, stg in (("coder", tsch.get("coder")), ("reviewer", (tsch["review"].get("reviewers") or [{}])[0]),
                                         ("accepter", tsch.get("accepter")))}
                recs.append({"task": pt.num, "scheme": self.scheme_name(st, pt.num, pt), "recommended": r, "why": why,
                             "ub": {k: "on" if v else "off" for k, v in ubs.items()}})
            hints = dn.lint_hints(tasks)
            queue = [{"task": b, "after": a, "why": why} for b, ws in sorted(cf.implicit_waits(tasks, self.shared_paths).items())
                     for a, why in sorted(ws.items())]
            hints += [f"очередь: #{q['task']} пойдёт после #{q['after']} ({q['why']})" for q in queue]
            if hints:
                out = (out.rstrip() + "\n" + "\n".join(hints)).strip()
            self.save(st)
            self.emit("plan_submitted", st, None, f"{len(tasks)} задач; схема {st.get('scheme')}; lint: "
                      f"{out.strip().splitlines()[-1] if out.strip() else 'ok'}")
        self.tick(st)
        return {"ok": True, "run": st["slug"], "tasks": len(tasks), "scheme": st.get("scheme"), "ub": st.get("ub") or "scheme", "ub_resolved": self._ub_resolved(st), "per_task": recs,
                "isolation": self.isolation(st),
                "lint": out[-2000:], "ui_hints": hints, "overlap_exit": oc, "queue": queue}

    def submit_design(self, ref: str, task: int | None, path: str | None = None, summary: str | None = None) -> dict:
        """Lead (or after CLI review) submits the design for a task; the coder was waiting on E10."""
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        try:
            num = int(task)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return {"ok": False, "error": "task: номер задачи"}
        path = (path or "").strip() or None
        summary = (summary or "").strip() or None
        if not path and not summary:
            return {"ok": False, "error": "укажи path (спека/макет) и/или summary (решения дизайна)"}
        with self.lock:
            t = st["tasks"].get(str(num))
            if not t:
                return {"ok": False, "error": f"нет задачи {num}"}
            tree = self._tree(st)
            resolved = None
            if path:
                cand = Path(path)
                resolved = cand if cand.is_file() else (tree / path)
                if not resolved.is_file():
                    resolved = None
            note = summary or (f"спека: {path}" if path else "")
            ts = utcnow()
            rep = dn.write_report(Path(st["run_dir"]), num, "lead session", path, summary or "", ts)
            try:
                self._append_plan(st, num, f"### Дизайн lead ({ts})\n"
                                  + (f"Path: {path}\n" if path else "")
                                  + (f"{summary}\n" if summary else "")
                                  + f"Отчёт: {rep}\n")
            except KeyError:
                pass
            t["design"] = {"path": path, "resolved": str(resolved) if resolved else None, "report": str(rep),
                           "summary": clip(note, 500), "ts": ts, "source": "lead"}
            closed = []
            for e in st["escalations"].values():
                if e["status"] == "open" and e["code"] == "E10" and e.get("task") == num:
                    e.update(status="resolved", resolution={"decision": "submitted", "note": clip(note, 500), "ts": ts})
                    e.setdefault("acked", ts)
                    e.setdefault("delivered", ts)
                    self._persist_esc(st, e)
                    closed.append(e["id"])
                    if t.get("esc") == e["id"]:
                        t["esc"] = None
            t["stage"] = "READY"
            self._tlog(t, "design submitted by lead")
            self.save(st)
            self.emit("design_submitted", st, num, (path or note)[:200], closed[-1] if closed else None)
        self.tick(st)
        return {"ok": True, "run": st["slug"], "task": num, "report": str(rep), "path": path,
                "path_found": bool(resolved), "closed": closed, "next": "кодер этой задачи может стартовать"}

    def _new_task(self, pt: pf.PlanTask) -> dict:
        stage = {"ACCEPTED": "ACCEPTED", "BLOCKED": "BLOCKED", "DONE": "GATE_PENDING"}.get(pt.status, "WAIT")
        return {"stage": stage, "lane": pt.lane, "tag": None, "launched": None, "coder_runs": 0, "auto_retries": 0,
                "engine_fails": 0, "round": 1, "tokens": 0, "esc": None, "log": []}

    def pause(self, ref: str, task: int | None = None) -> dict:
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        with self.lock:
            if task is None:
                if st["status"] == "RUNNING":
                    st["status"] = "PAUSED"
                    self._wh(lambda: whk.run_status_payload(st, "PAUSED"))
            else:
                t = st["tasks"].get(str(task))
                if not t:
                    return {"ok": False, "error": "no such task"}
                if t["stage"] not in ("PAUSED", "ACCEPTED", "ESCALATED"):
                    t["paused_from"], t["stage"] = t["stage"], "PAUSED"
            self.save(st)
            self.emit("paused", st, task)
        return {"ok": True, "note": "уже идущие роли доработают; новых запусков не будет"}

    def close_run(self, ref: str, note: str = "", force: bool = False) -> dict:
        """Cancel/close a run: no more launches, open escalations closed, run.json CLOSED and the dir moved to _closed
        (team-feature registry.py close), dropped from orchd. Refuses while roles/gates are in flight unless force."""
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        with self.lock:
            busy = [n for n, t in st["tasks"].items() if t.get("stage") in ENGINE_STAGES or t.get("stage") in ("GATING", "REDCHECK", "BESTOF_GATING", "DESIGNING")]
            busy_scouts = st.get("status") == "SCOUTING" or any(b.get("status") == "running" for b in st.get("scout_batches") or [])
            if (busy or busy_scouts) and not force:
                return {"ok": False, "error": f"в работе задачи {busy or 'scout'}; дождись или force=true"}
            prev = st.get("status")
            ts = utcnow()
            closed_esc = []
            for e in st["escalations"].values():
                if e["status"] == "open":
                    e.update(status="resolved", resolution={"decision": "closed", "note": note or "run closed", "ts": ts})
                    e.setdefault("acked", ts)
                    e.setdefault("delivered", ts)
                    self._persist_esc(st, e)
                    closed_esc.append(e["id"])
            dropped = []
            for n, t in st["tasks"].items():  # isolation=worktree: unmerged work is copied to state/wt-keep, then removed
                if t.get("wt"):
                    dropped.append(t["wt"])
                    self._drop_wt(st, int(n), t, keep=True)
            st["status"] = "CLOSED"
            st["closed"] = ts
            st["close_note"] = note
            self._notify_run_finished(st, "CLOSED", ended=ts)
            self._wh(lambda: whk.run_status_payload(st, "CLOSED", note=clip(note or "", 200)))
            self.save(st)
            self.emit("closed", st, None, f"прогон закрыт ({prev} → CLOSED)" + (f": {note[:120]}" if note else ""))
        rd = Path(st["run_dir"])
        moved, out = None, ""
        closer = getattr(self.runner, "close_run", None)
        if closer is not None:
            code, out = closer(rd)
            lines = [l.strip() for l in out.splitlines() if l.strip()]
            if code == 0 and lines and Path(lines[-1]).is_dir():
                moved = lines[-1]
        with self.lock:
            self.runs.pop(str(rd), None)
            self._save_registry()
        return {"ok": True, "run": st["slug"], "was": prev, "closed_escalations": closed_esc, "moved_to": moved, "worktrees_removed": dropped,
                "output": None if moved else out[-800:]}

    def resume(self, ref: str, task: int | None = None) -> dict:
        st = self.find_run(ref)
        if not st:
            return {"ok": False, "error": f"run not found: {ref}"}
        with self.lock:
            if task is None:
                if st["status"] == "PAUSED":
                    st["status"] = "RUNNING"
            else:
                t = st["tasks"].get(str(task))
                if t and t["stage"] == "PAUSED":
                    t["stage"] = t.pop("paused_from", None) or "WAIT"
            self.save(st)
            self.emit("resumed", st, task)
        self.tick(st)
        return {"ok": True}

    def escalations(self, ref: str | None, brief: bool = True, include_resolved: bool = False) -> list[dict]:
        out = []
        with self.lock:
            for st in self.runs.values():
                if ref and st is not self.find_run(ref):
                    continue
                for e in st["escalations"].values():
                    if e["status"] == "open" or include_resolved:
                        d = {k: v for k, v in e.items() if brief or k != "brief"}
                        d["run"] = st["slug"]
                        d["run_dir"] = st["run_dir"]
                        out.append(d)
        return sorted(out, key=lambda e: e["created"])

    @staticmethod
    def esc_summary(st: dict, e: dict, now: float | None = None) -> dict:
        age = int(((now or time.time()) - _ts(e.get("created"))) // 60)
        return {"id": e["id"], "code": e["code"], "kind": e.get("kind"), "run": st["slug"], "task": e.get("task"),
                "why": str(e.get("why") or "")[:160], "created": e.get("created"), "age_min": age,
                "delivered": e.get("delivered"), "acked": e.get("acked")}

    def unacked(self) -> list[dict]:
        """Open escalations the lead has not acked (resolve also acks): what the hooks and orch_wait push."""
        with self.lock:
            out = [self.esc_summary(st, e) for st in self.runs.values() for e in st["escalations"].values()
                   if e["status"] == "open" and not e.get("acked")]
        return sorted(out, key=lambda x: x["created"] or "")

    def mark_delivered(self, ids: list[str], via: str) -> None:
        with self.lock:
            for eid in ids:
                st, e = self._find_esc(eid)
                if st is not None and e and not e.get("delivered"):
                    e["delivered"] = utcnow()
                    e["delivered_via"] = via
                    self._persist_esc(st, e)
                    self.save(st)

    def ack(self, ids: list[str] | None, note: str = "", via: str = "mcp") -> dict:
        """Explicit ack: "seen, I am on it / later". Stops orch_wait from waking on it and Telegram reminders; the escalation
        stays open until resolve. ids None / ["all"] = every open unacked escalation."""
        acked, already, unknown = [], [], []
        with self.lock:
            if not ids or ids == ["all"]:
                ids = [x["id"] for x in self.unacked()]
            for eid in ids:
                st, e = self._find_esc(eid)
                if st is None or not e:
                    unknown.append(eid)
                elif e.get("acked") or e["status"] != "open":
                    already.append(eid)
                else:
                    e["acked"] = utcnow()
                    e["ack_note"] = (note or "")[:300]
                    e.setdefault("delivered", e["acked"])
                    self._persist_esc(st, e)
                    self.save(st)
                    self.emit("acked", st, e.get("task"), f"{e['code']} ack ({via})" + (f": {note[:80]}" if note else ""), eid)
                    acked.append(eid)
        return {"ok": not unknown, "acked": acked, "already": already, "unknown": unknown, "unacked_left": len(self.unacked())}

    def active_runs(self) -> list[dict]:
        """Runs where orchd is still producing events: RUNNING or scouting. Used by the Stop hook / orch_wait idle exit."""
        out = []
        with self.lock:
            for st in self.runs.values():
                scouting = st.get("status") == "SCOUTING" or any(b.get("status") == "running" for b in st.get("scout_batches") or [])
                if st.get("status") != "RUNNING" and not scouting:
                    continue
                stages = [t.get("stage") for t in st["tasks"].values()]
                out.append({"run": st["slug"], "status": st.get("status"), "scouting": scouting,
                            "in_flight": sum(1 for x in stages if x in ENGINE_STAGES or x in ("GATING", "REDCHECK", "BESTOF_GATING", "DESIGNING")),
                            "waiting_lead": sum(1 for x in stages if x == "ESCALATED"),
                            "open_tasks": sum(1 for x in stages if x not in ("ACCEPTED", "BLOCKED"))})
        return out

    def lead_state(self) -> dict:
        """Everything a hook / orch_wait needs in one cheap call."""
        with self.lock:
            ev_since = None
            try:
                g, s_ = self.lead_cursor.split(":")
                ev_since = self.seq - int(s_) if int(g) == self.gen else None
            except ValueError:
                pass
            unacked = self.unacked()
            return {"cursor": self.cursor(), "lead_cursor": self.lead_cursor, "events_since_lead_cursor": ev_since,
                    "active_runs": self.active_runs(), "unacked": unacked,
                    "open": sum(1 for st in self.runs.values() for e in st["escalations"].values() if e["status"] == "open"),
                    "bg_wait": {"live": bool(self.live_waiters()), "waiters": self.live_waiters()},
                    "mcp_waiting": self.waiters > 0, "telegram": self.notifier is not None,
                    "events_queued": len(self._pending_events)}

    def _find_esc(self, eid: str) -> tuple[dict, dict] | tuple[None, None]:
        for st in self.runs.values():
            if eid in st["escalations"]:
                return st, st["escalations"][eid]
        return None, None

    def resolve(self, eid: str, decision: str, note: str = "") -> dict:
        if decision not in DECISIONS:
            return {"ok": False, "error": f"decision must be one of {sorted(DECISIONS)}"}
        with self.lock:
            st, e = self._find_esc(eid)
            if not e:
                return {"ok": False, "error": f"escalation not found: {eid}"}
            if e["status"] != "open":
                return {"ok": False, "error": "already resolved", "resolution": e.get("resolution")}
            if decision not in e["options"]:
                return {"ok": False, "error": f"для {e['code']} допустимо: {e['options']}"}
            num = e.get("task")
            t = st["tasks"].get(str(num)) if num else None
            res = self._apply(st, e, t, num, decision, note or "")
            if not res.get("ok"):
                return res
            e.update(status="resolved", resolution={"decision": decision, "note": note, "ts": utcnow()})
            e.setdefault("acked", e["resolution"]["ts"])
            e.setdefault("delivered", e["resolution"]["ts"])
            self._persist_esc(st, e)
            if t is not None and t.get("esc") == eid:
                t["esc"] = None
            self.save(st)
            self.emit("resolved", st, num, f"{e['code']} → {decision}", eid)
        self.tick(st)
        return {"ok": True, "run": st["slug"], "task": num, "decision": decision, **res}

    def _apply(self, st: dict, e: dict, t: dict | None, num: int | None, decision: str, note: str) -> dict:
        rd = Path(st["run_dir"])
        code = e["code"]
        if t is None:  # run-level escalations
            if code == "E5":
                if decision == "accept":
                    st["flags"]["overlap_ack"] = True
                else:
                    st["status"] = "PAUSED"
                    self._wh(lambda: whk.run_status_payload(st, "PAUSED", note="E5 overlap: block"))
            elif code == "E7":
                st["status"] = "DONE"
                self._notify_run_finished(st, "DONE")
                self._wh(lambda: whk.run_status_payload(st, "DONE"))
            return {"ok": True}
        if decision != "accept" and t.get("paused_from") in ENGINE_STAGES and code == "E8":
            self._kill_engine(st, t, f"lead: {decision} по {code}")
        if decision == "accept":
            if code in ("E2", "E4", "E6"):
                (rd / "reports").mkdir(exist_ok=True)
                body = (f"ACCEPT: task #{num} — PASS\n\nВторая приёмка lead через team-orch ({utcnow()}).\n"
                        f"Вердикты на момент решения: {self._verdicts(st, num)}\n\n"
                        f"Not verified: {note.strip() or 'lead не указал'}\n")
                (rd / "reports" / f"accept-{num}-lead.md").write_text(body, encoding="utf-8")
                self._set_plan_status(st, num, "ACCEPTED")
                t["stage"] = "ACCEPTED"
            elif code == "E8" and t.get("merge_conflict"):
                if t.get("wt"):
                    self._merge_back(st, int(num), t, force=True)  # the lead resolved the conflicting files by hand
                else:
                    t.pop("merge_conflict", None)
                    t["merged"] = "manual"
                if not t.get("merge_conflict"):
                    t["stage"] = "ACCEPTED"
            elif code == "E8" and e.get("idle"):
                t["idle_ack"] = self.now()  # keep waiting; the watchdog re-arms after engine_idle_min
                t["stage"] = t.get("paused_from") or "WAIT"
            elif code == "E8":
                st["flags"].setdefault("budget_ack", []).append(num)
                t["stage"] = t.get("paused_from") or "WAIT"
            elif code == "E10":
                n = int(num)  # E10 is always task-level
                t["design"] = t.get("design") or {"skipped": True, "note": note, "ts": utcnow(), "source": "skipped"}
                if not dn.report_ready(rd, n) and not (t.get("design") or {}).get("report"):
                    dn.write_report(rd, n, "skipped by lead", None, note or "дизайнер пропущен", utcnow())
                t["stage"] = "READY"
                self._tlog(t, "lead skipped/approved design (E10 accept)")
            else:
                t["stage"] = t.get("paused_from") or "WAIT"
        elif decision == "block":
            self._set_plan_status(st, num, "BLOCKED")
            t["stage"] = "BLOCKED"
            self._wh(lambda: whk.run_status_payload(st, "BLOCKED", task=int(num), note=clip(note or "", 200)))
        elif decision in ("retry_with_brief", "answer", "edit_task"):
            if decision in ("retry_with_brief", "answer") and not note.strip():
                return {"ok": False, "error": "note обязателен: что именно сделать кодеру"}
            if t.get("merge_conflict"):  # accepted work did not merge: keep a copy, start over from the current run tree
                self._drop_wt(st, int(num), t, keep=True)
                t.pop("merge_conflict", None)
                t.pop("merged", None)
            if decision == "answer":
                role = "coder"
                try:
                    self.runner.mail(rd, role, "ANSWER", num, note)
                except Exception as ex:  # noqa: BLE001
                    self.log(f"mail failed: {ex}")
                for f, h, _ in self._mails(st, num, None, {"QUESTION", "ESCALATION", "SENSITIVE"}):
                    self.runner.ack(rd, f)
            arch = self._archive(st, num, t)
            if decision != "edit_task":
                title = "Ответ lead" if decision == "answer" else "Указание lead"
                self._append_plan(st, num, f"### {title} (раунд {t['round']}, {utcnow()})\n{note.strip()}\n"
                                  + (f"\nПрошлые отчёты: {arch}\n" if arch else ""))
            self._set_plan_status(st, num, "TODO")
            t.update(stage="WAIT", auto_retries=0, engine_fails=0, tag=None)
            self._tlog(t, f"lead: {decision}")
        elif decision == "split":
            _, _, tasks = self._plan(st)
            for pt in tasks:
                if str(pt.num) not in st["tasks"]:
                    st["tasks"][str(pt.num)] = self._new_task(pt)
            pt = next((x for x in tasks if x.num == num), None)
            if pt is None:
                st["tasks"].pop(str(num), None)
            else:
                t.update(self._new_task(pt) | {"coder_runs": t.get("coder_runs", 0), "tokens": t.get("tokens", 0),
                                                "round": t.get("round", 1), "log": t.get("log", [])})
        return {"ok": True}

    # ------------------------------------------------------------------ the state machine
    def tick_all(self) -> None:
        if self._pending_events:
            self.flush_events()
        for st in list(self.runs.values()):
            self.tick(st)

    def tick(self, st: dict) -> None:
        with self.lock:
            try:
                self._tick(st)
            except Exception as ex:  # keep the daemon alive, surface the problem
                self.log(f"tick error {st.get('slug')}: {ex!r}")
                if not st["flags"].get("tick_error"):
                    st["flags"]["tick_error"] = repr(ex)
                    self.emit("error", st, None, repr(ex))
            finally:
                self.save(st)

    def _tick(self, st: dict) -> None:
        rd = Path(st["run_dir"])
        if st["status"] == "SCOUTING":  # runs started before lead-driven scouting
            self._check_scouts(st)
            return
        self._check_scout_batches(st)
        if st["status"] in ("DRAFT", "DONE", "CLOSED") or not (rd / "PLAN.md").is_file():
            return
        st["flags"].pop("tick_error", None)
        text, _, tasks = self._plan(st)
        plan_by = {pt.num: pt for pt in tasks}
        for pt in tasks:  # sync with PLAN (lead may edit it any time)
            t = st["tasks"].setdefault(str(pt.num), self._new_task(pt))
            t["lane"] = pt.lane
            if pt.status == "ACCEPTED" and t["stage"] not in ("ACCEPTED",) and t["stage"] not in ENGINE_STAGES \
                    and not t.get("merge_conflict"):
                if t.get("esc") and t["esc"] in st["escalations"] and st["escalations"][t["esc"]]["status"] == "open":
                    st["escalations"][t["esc"]].update(status="resolved", resolution={"decision": "accept", "note": "PLAN: ACCEPTED вручную", "ts": utcnow()})
                    self.emit("resolved", st, pt.num, "PLAN ACCEPTED вручную", t["esc"])
                    t["esc"] = None
                t["stage"] = "ACCEPTED"
            elif pt.status == "BLOCKED" and t["stage"] in ("WAIT", "READY"):
                t["stage"] = "BLOCKED"
            elif t["stage"] == "BLOCKED" and pt.status in ("TODO", "FAILED"):
                t["stage"] = "WAIT"
        for n, t in sorted(st["tasks"].items(), key=lambda kv: int(kv[0])):  # isolation=worktree: accepted -> run tree
            if t.get("stage") == "ACCEPTED" and t.get("wt") and not t.get("merged") and int(n) in plan_by:
                self._merge_back(st, int(n), t)

        def landed(n: Any) -> bool:  # accepted AND its diff is in the run tree (dependents snapshot the run tree)
            tt = st["tasks"].get(str(n)) or {}
            return not tt.get("merge_conflict") and not (tt.get("wt") and not tt.get("merged"))

        accepted = {n for n, pt in plan_by.items() if pt.status == "ACCEPTED" and landed(n)} | \
                   {int(n) for n, t in st["tasks"].items() if t["stage"] == "ACCEPTED" and landed(n)}
        run_blocked = any(e["status"] == "open" and e["code"] == "E5" for e in st["escalations"].values())

        # 1) observe completions (always, even when paused)
        for n, t in sorted(st["tasks"].items(), key=lambda kv: int(kv[0])):
            num = int(n)
            if num not in plan_by:
                continue
            stage = t["stage"]
            if t.get("wait") and stage not in ("WAIT", "READY", "GATE_PENDING", "RED_PENDING", "QA_PENDING", "DESIGN_PENDING", "BESTOF_PENDING"):
                t.pop("wait", None)
            if stage == "REVIEWING" and t.get("review_plan"):
                if all(self._job_done(st, r["tag"], t.get("launched")) is not None for r in t["review_plan"]):
                    self._on_reviews_done(st, num, t, plan_by[num])
            elif stage == "BESTOF_CODING":
                if all(self._job_done({"run_dir": c["mirror"]}, c["tag"], t.get("launched")) is not None
                       for c in t["bestof"]["cands"]):
                    for c in t["bestof"]["cands"]:
                        c["exit"] = self._job_done({"run_dir": c["mirror"]}, c["tag"], t.get("launched"))
                        c["finished"] = time.time()
                        self._add_job_usage(t, Path(c["mirror"]), c["tag"])
                    t["stage"] = "BESTOF_GATE_PENDING"
                    t.pop("jobs", None)
                    self.emit("bestof_coded", st, num, f"{len(t['bestof']['cands'])} кандидатов готовы, gate по каждому")
            elif stage == "BESTOF_GATING" and t.get("bestof_gates") is not None:
                self._on_bestof_gated(st, num, t, plan_by[num])
            elif stage == "BESTOF_GATING" and not t.get("_gate_live"):
                t["stage"] = "BESTOF_GATE_PENDING"
            elif stage == "DESIGNING":
                code = self._job_done(st, t.get("tag") or "", t.get("launched"))
                if code is not None:
                    self._add_job_usage(t, Path(st["run_dir"]), t.get("tag") or "")
                    self._on_design_done(st, num, t, plan_by[num], code)
            elif stage in ENGINE_STAGES:
                code = self._role_done(st, t)
                if code is None:
                    self._idle_check(st, num, t)
                    continue
                self._sweep_wt(st, t, f"{t.get('role') or ENGINE_STAGES[stage]} завершился")
                self._add_usage(st, t)
                self._ack(st, num)
                self._on_role_done(st, num, t, plan_by[num], code)
            elif stage == "GATING" and t.get("gate_exit") is not None:
                self._on_gate_done(st, num, t)
            elif stage == "GATING" and not t.get("_gate_live"):
                t["stage"] = "GATE_PENDING"  # orchd restarted during a gate: run it again
            elif stage == "REDCHECK" and t.get("gate_exit") is not None:
                gx, gout = t.pop("gate_exit"), t.pop("gate_out", "")
                t.pop("_gate_live", None)
                if gx == 0 and (rd / "state" / f"qa-{num}.lock.json").is_file():
                    t["stage"] = self._after_qa_stage(st, num, plan_by[num], self.scheme(st, num, plan_by[num]))
                    self._tlog(t, "QA tests red-checked and locked")
                else:
                    self.escalate(st, num, "E8", f"gate.py --red: тесты QA не красные или дерево не собирается (exit {gx})", clip(gout, 2000))
            elif stage == "REDCHECK" and not t.get("_gate_live"):
                t["stage"] = "RED_PENDING"
            budget = self.scheme(st, num, plan_by[num]).get("token_budget") or self.budget
            if budget and t.get("tokens", 0) > budget and num not in st["flags"].get("budget_ack", []) \
                    and t["stage"] not in ("ESCALATED", "ACCEPTED"):
                self.escalate(st, num, "E8", f"задача съела {fmt_n(t['tokens'])} токенов > бюджета схемы {fmt_n(budget)}")

        # 2) all done -> handoff + E7
        if tasks and all(st["tasks"][str(pt.num)]["stage"] == "ACCEPTED" for pt in tasks):
            if not st["flags"].get("run_done_esc"):
                st["flags"]["run_done_esc"] = True
                code, out = self.runner.handoff(rd, "все задачи ACCEPTED; интеграция/стенд/E2E и слияние — решение lead")
                self.escalate(st, None, "E7", "все задачи ACCEPTED: интеграционная сборка, стенд/E2E, слияние ветки — на тебе",
                              brief=(f"# E7 RUN_DONE — {st['slug']}\nВсе задачи ACCEPTED. HANDOFF: {rd / 'HANDOFF.md'} (handoff.py exit {code}).\n"
                                     "Гейты задач были лёгкими (WpfApp.Tests только если задача трогала WpfApp/). Один раз запусти ПОЛНЫЙ гейт:\n"
                                     f"python <tf_scripts>/gate.py {rd} --full  (сборка всего решения + все тест-проекты целиком; отчёт reports/gate-full.md,\n"
                                     "первая строка `GATE: full — PASS|FAIL`; flaky и падающие на базовом коммите тесты помечены и не валят гейт).\n"
                                     "Дальше по team-feature: стенд и E2E, слияние — только по слову пользователя.\n"
                                     "resolve(accept) пометит прогон DONE для оркестратора (каталог не закрывается)."))
            return
        if st["status"] != "RUNNING" or run_blocked:
            return

        # 3) advance + launch (finish work first: accept > review > gate > qa > designer > coder)
        waits = cf.implicit_waits(tasks, self.shared_paths) if self._rules(st) >= 2 else {}
        order = ["ACCEPT_PENDING", "REVIEW_PENDING", "GATE_PENDING", "BESTOF_GATE_PENDING", "RED_PENDING", "QA_PENDING", "WAIT",
                 "DESIGN_PENDING", "BESTOF_PENDING", "READY"]
        for stage_name in order:
            for n, t in sorted(st["tasks"].items(), key=lambda kv: int(kv[0])):
                num = int(n)
                pt = plan_by.get(num)
                if not pt or t["stage"] != stage_name:
                    continue
                sch = self.scheme(st, num, pt)
                if "scheme_used" not in t:
                    t["scheme_used"] = self.scheme_name(st, num, pt)
                if stage_name == "WAIT":
                    missing = [f"#{d} (Blocked by)" for d in pt.blocked_by if d not in accepted]
                    if self._rules(st) >= 2:
                        missing += [f"#{a}: {why}" for a, why in sorted(waits.get(num, {}).items()) if a not in accepted]
                    if missing:
                        self._set_wait(t, "ждёт " + "; ".join(missing[:3]) + (" …" if len(missing) > 3 else ""))
                    else:
                        t.pop("wait", None)
                        qa_on = pt.qa if sch["qa"] == "plan" else sch["qa"] == "on"
                        if qa_on != pt.qa:  # scheme overrides the task's QA field: keep PLAN consistent for run_engine/gate
                            self._set_plan_field(st, num, "QA", "on" if qa_on else "off")
                            self._tlog(t, f"схема {sch['name']}: QA {'on' if qa_on else 'off'}")
                        if qa_on and not (rd / "state" / f"qa-{num}.lock.json").is_file():
                            t["stage"] = "QA_PENDING"
                        else:
                            t["stage"] = self._after_qa_stage(st, num, pt, sch)
                    if t["stage"] == "WAIT":
                        continue
                free = self.max_parallel - self.running_engines()
                if t["stage"] == "READY":
                    if free <= 0 or self._lane_busy(st, num, pt.lane):
                        continue
                    if not self._ensure_tree(st, num, t, pt):
                        continue
                    self._set_plan_status(st, num, "IN_PROGRESS")
                    self._launch(st, num, t, "coder", "CODING", sch.get("coder"), ub=self.ub_for(st, num, pt, sch, "coder", sch.get("coder")))
                elif t["stage"] == "BESTOF_PENDING":
                    if free >= min(sch["bestof"]["n"], self.max_parallel) and not self._lane_busy(st, num, pt.lane) \
                            and self._ensure_tree(st, num, t, pt):
                        self._start_bestof(st, num, t, pt, sch)
                elif t["stage"] == "QA_PENDING":
                    if free > 0 and self._ensure_tree(st, num, t, pt):
                        self._launch(st, num, t, "qa", "QAING", sch.get("qa_engine"))
                elif t["stage"] == "DESIGN_PENDING":
                    self._advance_design(st, num, t, pt, sch, free)
                elif t["stage"] == "REVIEW_PENDING":
                    self._start_review(st, num, t, pt, sch, free)
                elif t["stage"] == "ACCEPT_PENDING":
                    if not sch["accepter"]["enabled"]:
                        self._lead_accept(st, num, "приёмка Cursor отключена схемой " + sch["name"])
                    elif free > 0:
                        self._launch(st, num, t, "accepter", "ACCEPTING", sch.get("accepter"),
                                     ub=self.ub_for(st, num, pt, sch, "accepter", sch.get("accepter")))
                elif t["stage"] == "GATE_PENDING" and not sch["gate"]:
                    t["stage"] = "REVIEW_PENDING"
                    self._tlog(t, f"gate выключен схемой {sch['name']}")
                    self._start_review(st, num, t, pt, sch, free)
                elif t["stage"] in ("GATE_PENDING", "RED_PENDING"):
                    self._start_gate(st, num, t, red=t["stage"] == "RED_PENDING")
                elif t["stage"] == "BESTOF_GATE_PENDING":
                    self._start_bestof_gate(st, num, t)

    @staticmethod
    def _rules(st: dict) -> int:
        return int(st.get("rules") or 1)

    def _lane_busy(self, st: dict, num: int, lane: str) -> bool:
        """Runs before rules 2 only: one coder per `Role:` lane. Since rules 2 the order comes from Paths (conflicts.py)."""
        if lane == "parallel" or self._rules(st) >= 2:
            return False
        return any(t["stage"] in ("CODING", "DESIGNING") and t.get("lane", "none") == lane and int(n) != num for n, t in st["tasks"].items())

    def _after_qa_stage(self, st: dict, num: int, pt: pf.PlanTask, sch: dict) -> str:
        if dn.needed(pt, sch) and not dn.report_ready(Path(st["run_dir"]), num) and not (st["tasks"].get(str(num)) or {}).get("design"):
            return "DESIGN_PENDING"
        return "READY"

    def _advance_design(self, st: dict, num: int, t: dict, pt: pf.PlanTask, sch: dict, free: int) -> None:
        if dn.report_ready(Path(st["run_dir"]), num) or t.get("design"):
            t["stage"] = "READY"
            return
        if dn.mode(pt, sch) == "cli":
            if free <= 0 or self._lane_busy(st, num, pt.lane):
                return
            if not self._ensure_tree(st, num, t, pt):
                return
            self._start_design_cli(st, num, t, pt, sch)
        else:
            self._ask_design(st, num, t, pt)

    def _ask_design(self, st: dict, num: int, t: dict, pt: pf.PlanTask) -> None:
        if any(e["status"] == "open" and e["code"] == "E10" and e.get("task") == num for e in st["escalations"].values()):
            return
        why, reasons = dn.heuristic(pt.title, pt.body, pt.paths)
        reason = (", ".join(reasons) if why else "в задаче стоит Design/UI")
        acc = "\n".join(l for l in pt.body.splitlines() if l.strip().startswith("- [") )[:800]
        paths = ", ".join(pt.paths) or "—"
        brief = clip("\n".join([
            f"# E10 DESIGN_NEEDED — {st['slug']} #{num}: {pt.title}",
            f"Почему: {reason}.",
            f"Paths: {paths}",
            "Acceptance:", acc or "—",
            "",
            "Сделай дизайн в ЭТОЙ сессии (не запускай отдельного CLI, если не просили): спека/макет, состояния, темы, ширины.",
            "По опыту прошлых спринтов так надежнее — можно сравнить PNG стенда с макетом и поправить мелкий XAML самому.",
            f"Потом: submit_design(run={st['slug']!r}, task={num}, path=«спека или макет», summary=«кратко что решил»).",
            "Кодер этой задачи ждёт, пока не будет отчёта reports/design-N.md.",
            "resolve(accept) — пропустить дизайнера (или принять уже готовый CLI-дизайн).",
        ]), BRIEF_MAX)
        self.escalate(st, num, "E10", f"нужен дизайнер для задачи #{num}: {pt.title}", brief=brief)

    def _start_design_cli(self, st: dict, num: int, t: dict, pt: pf.PlanTask, sch: dict) -> None:
        rd, tree = Path(st["run_dir"]), self._task_tree(st, t)
        tag = f"designer-task-{num}"
        report = dn.report_path(rd, num)
        eng = sch.get("designer") or {}
        cli, model = self._eng(eng, "designer")
        if not model:
            self.escalate(st, num, "E8", f"дизайнер CLI: нет модели для {cli} (задай на странице «Движки» или в схеме)")
            return
        prompt = dn.prompt(tree, num, pt.title, pt.body, pt.paths, report, st.get("goal") or "")
        ok, _, out = self.runner.launch_job(rd, tag, model, tree, prompt, report, "designer", num, cli=cli,
                                            context=pt.paths, write=True)
        if not ok:
            self.escalate(st, num, "E8", f"дизайнер CLI ({cli}:{model}) не стартовал", clip(out, 2000))
            return
        t.update(stage="DESIGNING", tag=tag, launched=utcnow(), role="designer", engine=f"{cli}/{model}")
        self._tlog(t, f"launched designer {tag}")
        self.emit("launched", st, num, f"designer {tag}")

    def _on_design_done(self, st: dict, num: int, t: dict, pt: pf.PlanTask, code: int) -> None:
        rd = Path(st["run_dir"])
        self._tlog(t, f"designer finished exit {code}")
        self.emit("role_done", st, num, f"designer {t.get('tag')} exit {code}")
        if code != 0:
            t["engine_fails"] = int(t.get("engine_fails", 0)) + 1
            if t["engine_fails"] <= 1:
                t["stage"] = "DESIGN_PENDING"
                self._tlog(t, f"designer exit {code}: relaunch")
                return
            out = _rd(rd / "runs" / (t.get("tag") or "-") / "out.txt")[-1500:]
            self.escalate(st, num, "E8", f"дизайнер: движок дважды завершился с ошибкой (exit {code})", out)
            return
        t["engine_fails"] = 0
        if not dn.report_ready(rd, num):
            self.escalate(st, num, "E8", "дизайнер не дал вердикт DESIGN в первой строке reports/design-N.md",
                          self._file_excerpt(dn.report_path(rd, num)))
            return
        t["design"] = {"report": str(dn.report_path(rd, num)), "source": "cli", "tag": t.get("tag"), "ts": utcnow()}
        sch = self.scheme(st, num, pt)
        if (sch.get("designer") or {}).get("lead_review"):
            body = clip(_rd(dn.report_path(rd, num)), 1800)
            brief = clip("\n".join([
                f"# E10 DESIGN_NEEDED — {st['slug']} #{num}: ревью CLI-дизайна",
                f"Отчёт: {dn.report_path(rd, num)}",
                "Просмотри, поправь если нужно, затем submit_design(...) с итоговым path/summary — или resolve(accept), чтобы принять как есть.",
                "", body,
            ]), BRIEF_MAX)
            self.escalate(st, num, "E10", f"ревью CLI-дизайна задачи #{num}", brief=brief)
            return
        t["stage"] = "READY"

    def _set_plan_field(self, st: dict, num: int, field: str, value: str) -> None:
        p = Path(st["run_dir"]) / "PLAN.md"
        text, crlf = pf.read(p)
        t = pf.task(text, num)
        if not t:
            return
        if re.search(rf"(?mi)^{field}:.*$", t.body):
            body = re.sub(rf"(?mi)^{field}:.*$", f"{field}: {value}", t.body, count=1)
        else:
            body = re.sub(r"(?m)^(Status:.*)$", rf"\1\n{field}: {value}", t.body, count=1)
        pf.write(p, text[:t.start] + text[t.start:t.end].replace(t.body, body, 1) + text[t.end:], crlf)

    def _eng(self, stage: dict | None, role: str) -> tuple[str, str | None]:
        """Scheme stage -> (cli, model). Model None = registry default for that CLI/role (never engines.json)."""
        stage = stage or {}
        if self.engines is not None:
            return self.engines.resolve(stage, role)
        m = stage.get("model")
        if isinstance(m, str) and m.startswith("@"):  # no registry (tests/CLI): built-in tiers
            from .engines import SEED_DEFAULTS
            t = SEED_DEFAULTS["tiers"].get(m[1:]) or {}
            return t.get("cli") or "cursor", t.get("model")
        if m is None and role == "scout":
            from .engines import SEED_DEFAULTS
            return stage.get("cli") or "cursor", SEED_DEFAULTS["tiers"]["fast"]["model"]
        return stage.get("cli") or "cursor", m

    # ------------------------------------------------------------------ ub-mode
    def repo_rule(self, st: dict) -> dict:
        """Repo-level ub-mode: override from orch config (Settings → repos) beats the repo's own file (.team-orch.json / AGENTS.md)."""
        tree = self._tree(st)
        main = ubr.main_repo(tree)
        rule = ubr.read(tree)
        if rule["src"] is None and main != tree:
            rule = ubr.read(main) | {"skill": rule["skill"] or ubr.read(main)["skill"]}
        ov = self.repo_ub or {}
        for key in (ubr.norm(tree), ubr.norm(main)):
            v = next((x for k, x in ov.items() if ubr.norm(k) == key), None)
            if v in ("on", "off"):
                return rule | {"override": v, "repo": str(main)}
        return rule | {"override": None, "repo": str(main)}

    def ub_enabled(self, st: dict, pt: pf.PlanTask | None, sch: dict) -> tuple[bool, str]:
        """Is ub-mode on for this task at all. Order: PLAN `UB: on|off` → lead's run option → repo override in orch config
        → repo file (.team-orch.json / `ub-mode:` in AGENTS.md|CLAUDE.md) → scheme `ub` (default off)."""
        if pt is not None and pt.ub is not None:
            return pt.ub, f"PLAN UB: {'on' if pt.ub else 'off'}"
        if st.get("ub") in ("on", "off"):
            return st["ub"] == "on", "lead (прогон)"
        rule = self.repo_rule(st)
        if rule.get("override") in ("on", "off"):
            return rule["override"] == "on", "настройки репозитория"
        if rule.get("ub") is not None:
            return bool(rule["ub"]), f"репозиторий: {rule['src']}"
        return (sch.get("ub") or "off") == "on", f"схема {sch.get('name')}"

    def ub_for(self, st: dict, num: int, pt: pf.PlanTask | None, sch: dict, role: str, stage: dict | None = None) -> tuple[bool, str]:
        """Effective ub-mode for one role of a task + where it came from. PLAN `UB-roles:` decides outright; otherwise UB must be
        enabled (ub_enabled) and the role must be in the mask: repo file `ub_roles` → scheme stage `"ub": "off"` drops the role."""
        if role not in UB_ROLES:
            return False, "нет у роли"
        if pt is not None:
            v = pt.ub_roles.get(role, pt.ub_roles.get("all"))
            if v is not None:
                return v, "PLAN UB-roles"
        on, src = self.ub_enabled(st, pt, sch)
        if not on:
            return False, src
        rule = self.repo_rule(st)
        if role in (rule.get("roles") or {}):
            return bool(rule["roles"][role]), f"{src}; роли — {rule['src']}"
        if (stage or {}).get("ub") == "off":
            return False, f"{src}; этап схемы {sch.get('name')} без UB"
        return True, src

    @contextmanager
    def _ub_plan(self, plan: Path, num: int, on: bool):
        """team-feature reads ub-mode only from the task's `UB:` line (missing = on) while building the prompt, which
        run_engine/engine_job do before they return. Make the line say what we want for this launch, then put it back."""
        try:
            text, crlf = pf.read(plan)
            t = pf.task(text, num)
        except OSError:
            t = None
        cur = pf.field_value(t.body, "UB") if t else None
        want = "on" if on else "off"
        if t is None or (cur or "").lower() == want:  # always explicit: team-feature treats a missing line as on
            yield
            return
        pf.write(plan, pf.set_field(text, num, "UB", want), crlf)
        try:
            yield
        finally:
            try:
                text2, crlf2 = pf.read(plan)
                t2 = pf.task(text2, num)
                if t2 and (pf.field_value(t2.body, "UB") or "").lower() == want:  # untouched by anyone else meanwhile
                    pf.write(plan, pf.set_field(text2, num, "UB", cur), crlf2)
            except (OSError, KeyError):
                pass

    def _ub_resolved(self, st: dict) -> dict:
        on, src = self.ub_enabled(st, None, self.scheme(st))
        return {"on": on, "src": src}

    def _ub_view(self, st: dict, pt: pf.PlanTask, sch: dict) -> dict:
        """What ub-mode each role of the task gets now (UI badges / MCP status); `launched` in state.ub = what actually ran."""
        if not sch:
            return {}
        rv = sch.get("review") or {}
        revs = rv.get("pool") if rv.get("mode") == "risk" else rv.get("reviewers")
        on, src = self.ub_enabled(st, pt, sch)
        rule = self.repo_rule(st)
        out: dict = {"enabled": {"on": on, "src": src}, "plan": "off" if pt.ub is False else ("on" if pt.ub else None),
                     "plan_roles": pt.ub_roles, "run": st.get("ub"),
                     "repo": {k: rule.get(k) for k in ("ub", "roles", "src", "override", "skill", "repo")}}
        for role, stage in (("coder", sch.get("coder")), ("accepter", sch.get("accepter"))):
            r_on, r_src = self.ub_for(st, pt.num, pt, sch, role, stage)
            out[role] = {"on": r_on, "src": r_src}
        out["reviewers"] = [{"focus": r.get("focus"), **dict(zip(("on", "src"), self.ub_for(st, pt.num, pt, sch, "reviewer", r)))}
                            for r in revs or [] if isinstance(r, dict)]
        return out

    def _ub_note(self, t: dict, role: str, ub: tuple[bool, str], key: str | None = None) -> None:
        t.setdefault("ub", {})[key or role] = {"on": ub[0], "src": ub[1]}

    def _launch(self, st: dict, num: int, t: dict, role: str, stage: str, eng: dict | None = None,
                ub: tuple[bool, str] | None = None) -> None:
        cli, model = self._eng(eng, role)
        if ub is not None:
            with self._ub_plan(Path(st["run_dir"]) / "PLAN.md", num, ub[0]):
                ok, tag, out = self.runner.launch_role(Path(st["run_dir"]), role, num, model, cli=cli, **self._tree_kw(t))
        else:
            ok, tag, out = self.runner.launch_role(Path(st["run_dir"]), role, num, model, cli=cli, **self._tree_kw(t))
        if not ok:
            if role == "coder":
                self._set_plan_status(st, num, "TODO")
            via = "run_engine.py" if cli == "cursor" else f"engine_job ({cli})"
            self.escalate(st, num, "E8", f"{via} --role {role} не стартовал (lint/охрана/движок)", clip(out, 2000))
            return
        t.update(stage=stage, tag=tag, launched=utcnow(), role=role, engine=f"{cli}/{model or 'по умолчанию'}")
        t.pop("wait", None)
        if role == "coder":
            t["coder_runs"] = int(t.get("coder_runs", 0)) + 1
        if ub is not None:
            self._ub_note(t, role, ub)
        self._tlog(t, f"launched {role} {tag}" + (f" (UB {'on' if ub[0] else 'off'}: {ub[1]})" if ub is not None else ""))
        self.emit("launched", st, num, f"{role} {tag}")

    def _start_gate(self, st: dict, num: int, t: dict, red: bool) -> None:
        tree = self._task_tree(st, t)
        if not t.get("wt"):  # shared tree (isolation=barrier): never build/test while another task's writer edits this tree
            writers = self._busy_in_tree(tree, iso.WRITER_STAGES, (st["slug"], str(num)))
            if writers:
                self._set_wait(t, f"gate ждёт: в общем дереве ещё пишет {', '.join(writers)} (isolation: barrier)")
                return
        key = self._gate_slot(st, t)
        if key is None:
            self._set_wait(t, f"gate ждёт слот: идёт другой gate (max_parallel_gates={self.max_gates})" if t.get("wt")
                           else "gate ждёт: в этом дереве уже идёт другой gate")
            return
        self.gate_busy.add(key)
        t.pop("wait", None)
        t["stage"] = "REDCHECK" if red else "GATING"
        t["_gate_live"] = True
        t.pop("gate_exit", None)
        gate_cmd = self._orch_meta(st).get("gate_cmd")
        rd = Path(st["run_dir"])
        self.emit("gate_started", st, num, ("red check" if red else "gate") + (" (свой worktree)" if t.get("wt") else ""))
        tkw = self._tree_kw(t)

        def work():
            try:
                code, out = self.runner.red_check(rd, num, **tkw) if red else self.runner.gate(rd, num, gate_cmd, tree)
            except Exception as ex:  # noqa: BLE001
                code, out = 99, repr(ex)
            if tkw and self.threaded and self.sweep_procs:  # leftover test hosts / servers of this gate (own worktree only)
                try:
                    pr.sweep(str(tree), older_than=time.time())
                except Exception as ex:  # noqa: BLE001
                    self.log(f"gate sweep {tree} failed: {ex!r}")
            with self.lock:
                self.gate_busy.discard(key)
                t["gate_exit"], t["gate_out"] = code, out[-4000:]
            if self.threaded:
                self.tick_all()  # this run + other runs waiting for this repo's gate slot

        if self.threaded:
            threading.Thread(target=work, daemon=True, name=f"gate-{st['slug']}-{num}").start()
        else:
            work()  # tests: result is picked up by the next tick

    def _on_gate_done(self, st: dict, num: int, t: dict) -> None:
        gx, gout = t.pop("gate_exit"), t.pop("gate_out", "")
        t.pop("_gate_live", None)
        v = verdict(Path(st["run_dir"]) / "reports" / f"gate-{num}.md", ("PASS", "FAIL"))
        self._tlog(t, f"gate exit {gx} verdict {v}")
        self.emit("gate_done", st, num, f"GATE {v} (exit {gx})")
        if v == "PASS" and gx == 0:
            stray = self._scope_violations(st, num, t)
            if stray:
                self._tlog(t, f"вне Paths задачи: {', '.join(stray[:10])}")
                self.emit("scope_fail", st, num, f"изменены файлы вне Paths: {len(stray)}")
                self._retry_or_escalate(st, num, t, "scope", "изменены файлы вне `Paths:` задачи", self._scope_excerpt(st, num, stray))
                return
            t["stage"] = "REVIEW_PENDING"
        else:
            self._retry_or_escalate(st, num, t, "gate", f"gate FAIL (exit {gx})", self._gate_excerpt(st, num, gout))

    # ------------------------------------------------------------------ task scope (rules 2, own worktree)
    def _task_changes(self, st: dict, t: dict) -> list[str]:
        """Files the task itself changed in its worktree (vs its snapshot); [] in a shared tree."""
        if not t.get("wt") or not Path(t["wt"]).is_dir():
            return []
        return iso.plan_merge(self._tree(st), Path(t["wt"]), Path(t.get("wt_base") or t["wt"]), t.get("wt_snap") or {})["files"]

    def _scope_violations(self, st: dict, num: int, t: dict) -> list[str]:
        if not self.strict_scope or self._rules(st) < 2 or not t.get("wt"):
            return []
        pt = pf.task(self._plan(st)[0], num)
        if not pt:
            return []
        own = cf.task_paths(pt.body)
        if not own:
            return []
        extra: list[str] = []
        lock = Path(st["run_dir"]) / "state" / f"qa-{num}.lock.json"
        try:
            extra = list(json.loads(lock.read_text(encoding="utf-8")).get("files") or []) if lock.is_file() else []
        except (OSError, ValueError):
            pass
        try:
            files = self._task_changes(st, t)
        except Exception as ex:  # noqa: BLE001
            self.log(f"scope check {st['slug']}#{num} failed: {ex!r}")
            return []
        stray = cf.out_of_scope(files, own, extra)
        main, wt = self._tree(st), Path(t["wt"])
        same = []
        for f in stray:
            a, b = iso._read(wt / f), iso._read(main / f)
            if a == b or (a is not None and b is not None and iso._lf(a) == iso._lf(b)):
                same.append(f)
        if same:
            self._tlog(t, f"вне Paths, но как в основном дереве (не нарушение): {', '.join(same[:10])}")
        return [f for f in stray if f not in same]

    def _scope_excerpt(self, st: dict, num: int, stray: list[str]) -> str:
        """Only the stray files are listed as files to revert; the task's own Paths come separately, as written in PLAN,
        with an explicit "do not revert inside them" (export-parity-s3 #5: the coder read the old parenthesised Paths
        list as the files to revert and threw away its own e2e/ADR work)."""
        pt = pf.task(self._plan(st)[0], num)
        own = ", ".join(pt.paths) if pt and pt.paths else "?"
        lines = ["Gate PASS, но задача изменила файлы ВНЕ своих `Paths:`. Верни к исходному виду ТОЛЬКО эти файлы:"]
        lines += [f"- {f}" for f in stray[:30]] + ([f"- … ещё {len(stray) - 30}"] if len(stray) > 30 else [])
        lines += [f"Твои `Paths:` — {own}. Всё внутри них — твоя работа: не откатывай внутри них ничего.",
                  "Откат одного файла: `git checkout -- <файл>` (версия на старте задачи) или удали новый файл; "
                  "не делай `git checkout .` / `git stash` / `git reset` на всё дерево.",
                  "Параллельные задачи разведены по Paths: правка чужого файла ломает их работу и даёт конфликт при переносе.",
                  "Если без этих файлов задачу не решить — не трогай их, а напиши lead QUESTION: он расширит Paths."]
        return "\n".join(lines)

    def _on_role_done(self, st: dict, num: int, t: dict, pt: pf.PlanTask, code: int) -> None:
        role = t.get("role") or ENGINE_STAGES[t["stage"]]
        rd = Path(st["run_dir"])
        self._tlog(t, f"{role} finished exit {code}")
        self.emit("role_done", st, num, f"{role} {t.get('tag')} exit {code}")
        if code != 0:
            t["engine_fails"] = int(t.get("engine_fails", 0)) + 1
            if t["engine_fails"] <= 1:
                t["stage"] = {"coder": "READY", "reviewer": "REVIEW_PENDING", "accepter": "ACCEPT_PENDING", "qa": "QA_PENDING"}[role]
                self._tlog(t, f"engine exit {code}: relaunch {role}")
                return
            out = _rd(rd / "runs" / (t.get("tag") or "-") / "out.txt")[-1500:]
            self.escalate(st, num, "E8", f"{role}: движок дважды завершился с ошибкой (exit {code})", out)
            return
        t["engine_fails"] = 0
        if role == "coder":
            if self._mails(st, num, t.get("launched"), {"SENSITIVE"}, open_only=False):
                t["sensitive"] = True
                self._tlog(t, "кодер пометил изменение SENSITIVE (+2 к риску, lead увидит в E6)")
            qs = self._mails(st, num, t.get("launched"), {"QUESTION", "ESCALATION"})
            if qs:
                f, h, body = qs[-1]
                self.escalate(st, num, "E3", f"{h.get('from')} спрашивает ({h.get('kind')})", clip(body, 2000))
                return
            text, _, _ = self._plan(st)
            cur = pf.task(text, num)
            if cur and cur.status != "DONE":
                self._set_plan_status(st, num, "DONE")
                self._tlog(t, f"coder left Status {cur.status}; orchd set DONE")
            t["stage"] = "GATE_PENDING"
        elif role == "qa":
            v = verdict(rd / "reports" / f"qa-{num}.md", ("READY", "BLOCKED"))
            if v == "READY":
                t["stage"] = "RED_PENDING"
            elif v == "BLOCKED":
                self.escalate(st, num, "E3", "QA: пункт Acceptance нельзя честно проверить тестом", self._review_excerpt(st, num, "qa"))
            else:
                self.escalate(st, num, "E8", "QA не написал reports/qa-N.md с вердиктом")
        elif role == "reviewer":
            v = verdict(rd / "reports" / f"review-{num}.md", ("BLOCKERS", "OK"))
            if v == "OK":
                t["stage"] = "ACCEPT_PENDING"
            elif v == "BLOCKERS":
                self._retry_or_escalate(st, num, t, "review", "ревью нашло BLOCKERS", self._review_excerpt(st, num))
            else:
                self.escalate(st, num, "E8", "ревьюер не дал вердикт в первой строке review-N.md", self._review_excerpt(st, num))
        elif role == "accepter":
            v = verdict(rd / "reports" / f"accept-{num}.md", ("PASS", "FAIL"))
            if v == "PASS":
                self._lead_accept(st, num, "gate PASS, ревью OK, приёмка Cursor PASS: нужна вторая приёмка lead")
            elif v == "FAIL":
                self.escalate(st, num, "E4", "ревью OK, но приёмщик Cursor дал FAIL", self._review_excerpt(st, num, "accept"), with_diff=True)
            else:
                self.escalate(st, num, "E8", "приёмщик не дал вердикт в первой строке accept-N.md", self._review_excerpt(st, num, "accept"))

    def _retry_or_escalate(self, st: dict, num: int, t: dict, source: str, reason: str, excerpt: str) -> None:
        pt = pf.task(self._plan(st)[0], num)
        sch = self.scheme(st, num, pt)
        max_auto = int(sch.get("auto_retries", self.max_auto))
        if int(t.get("auto_retries", 0)) < max_auto:
            k = int(t.get("auto_retries", 0)) + 1
            bo = sch["bestof"]
            use_bo = False
            if bo["enabled"] and k == bo["at_retry"]:
                coder_tok = [u["total"] or 0 for u in t.get("usage", []) if str(u.get("tag", "")).startswith("coder")]
                est = (sum(coder_tok) // len(coder_tok)) if coder_tok else 300000
                budget = sch.get("token_budget") or 0
                fits = not budget or t.get("tokens", 0) + bo["n"] * est + bo.get("min_budget_left", 0) <= budget
                mech = sw.mechanical(reason + "\n" + excerpt)
                use_bo = fits and mech
                if not use_bo:
                    self._tlog(t, "best-of пропущен: " + ("провал похож на неясную постановку" if not mech else "не хватает бюджета токенов"))
            t["auto_retries"] = k
            arch = self._archive(st, num, t)
            block = (f"### Повтор {k} — orchd, {utcnow()}\nПричина: {reason}.\n"
                     f"Исправь именно это (прошлые отчёты: {arch or 'reports/history'}), остальные требования задачи прежние:\n"
                     f"```\n{excerpt.strip()}\n```")
            self._append_plan(st, num, block)
            self._set_plan_status(st, num, "TODO")
            t.update(stage="BESTOF_PENDING" if use_bo else "READY", tag=None)
            self._tlog(t, f"auto retry {k}/{max_auto} after {source}" + (f" (best-of-{bo['n']})" if use_bo else ""))
            self.emit("auto_retry", st, num, f"{reason}; повтор {k}/{max_auto}" + (f", best-of-{bo['n']}" if use_bo else ""))
        else:
            self.escalate(st, num, "E2", f"{reason} после {max_auto} авто-повторов кодера (схема {sch['name']})", excerpt, with_diff=True)

    # ------------------------------------------------------------------ lead acceptance (always)
    def _lead_accept(self, st: dict, num: int, why: str) -> None:
        t = st["tasks"][str(num)]
        check = self._merge_precheck(st, num, t) if self._rules(st) >= 2 and t.get("wt") else "clean"
        if check == "retry":
            return  # the coder redoes the task from the current run tree
        if check == "conflict":
            why += f"; ВНИМАНИЕ: перенос в основное дерево даст конфликт в {', '.join(t.get('merge_risk', [])[:5])} (после accept будет E8)"
        ex = self._review_excerpt(st, num, "accept") or self._review_excerpt(st, num)
        self.escalate(st, num, "E6", why, ex, with_diff=True)

    def _merge_precheck(self, st: dict, num: int, t: dict) -> str:
        """Before E6: would the task's diff merge into the run tree as it is now? Conflict -> re-snapshot + coder retry
        (the old worktree files are kept in state/wt-keep); out of retries -> E6 with a warning.
        Returns clean | retry | conflict."""
        try:
            plan = iso.plan_merge(self._tree(st), Path(t["wt"]), Path(t.get("wt_base") or t["wt"]), t.get("wt_snap") or {})
        except Exception as ex:  # noqa: BLE001
            self.log(f"merge precheck {st['slug']}#{num} failed: {ex!r}")
            return "clean"
        conflicts = plan["conflicts"]
        if not conflicts:
            t.pop("merge_risk", None)
            return "clean"
        t["merge_risk"] = conflicts[:50]
        pt = pf.task(self._plan(st)[0], num)
        sch = self.scheme(st, num, pt)
        if int(t.get("auto_retries", 0)) >= int(sch.get("auto_retries", self.max_auto)):
            return "conflict"
        keep = Path(st["run_dir"]) / "state" / "wt-keep" / f"task-{num}-r{t.get('round', 1)}"
        self._drop_wt(st, num, t, keep=True)  # next coder start creates a fresh worktree from the current run tree
        self._tlog(t, f"проверка переноса перед E6: конфликт в {', '.join(conflicts[:10])}; worktree пересоздаётся")
        self.emit("merge_precheck", st, num, f"конфликт переноса ({len(conflicts)} файл(ов)): повтор от свежего дерева")
        excerpt = ("Основное дерево прогона изменилось в тех же файлах, пока шла задача (ручная правка или другая задача/прогон):\n"
                   + "\n".join(f"- {f}" for f in conflicts[:30])
                   + f"\nТвоё прошлое решение сохранено в {keep} — перенеси его на текущую версию этих файлов.")
        self._retry_or_escalate(st, num, t, "merge", "diff задачи не переносится в основное дерево без конфликта", excerpt)
        return "retry"

    # ------------------------------------------------------------------ multi-review
    FOCUS = {
        "general": "",
        "logic": "FOCUS: correctness and logic — wrong conditions, edge cases, null/empty, off-by-one, error handling, concurrency.",
        "tests": "FOCUS: tests — is every Acceptance item covered by a test that really asserts the behavior; missing negative cases; "
                 "tests that pass trivially or were weakened.",
        "scope": "FOCUS: scope — edits outside the task Paths, unrelated refactors, Contract violations, leftover debug code, TODOs.",
        "security": "FOCUS: security — secrets, injection, unsafe deserialization, path traversal, authz.",
        "perf": "FOCUS: performance — N+1, needless allocations, blocking calls on UI thread, big loops.",
        "api": "FOCUS: public API/contracts — breaking changes, versioning, DTO/DB schema compatibility.",
    }

    def _past_blockers(self, st: dict, pt: pf.PlanTask) -> bool:
        if not pt.paths:
            return False
        rd = Path(st["run_dir"])
        mine = {p.replace("\\", "/").rstrip("/*") for p in pt.paths}
        for f in rd.glob(f"reports/history/task-{pt.num}-round-*/review-{pt.num}*.md"):
            if "BLOCKERS" in first_line(f).upper():
                return True
        teams = rd.parent
        for other in list(teams.glob("*/PLAN.md")) + list(teams.glob("_closed/*/PLAN.md")):
            if other.parent == rd:
                continue
            try:
                otasks = pf.parse(pf.read(other)[0])
            except OSError:
                continue
            for ot in otasks:
                theirs = {p.replace("\\", "/").rstrip("/*") for p in ot.paths}
                if not any(a.startswith(b) or b.startswith(a) for a in mine for b in theirs if a and b):
                    continue
                for f in list(other.parent.glob(f"reports/review-{ot.num}*.md")) + list(other.parent.glob(f"reports/history/*/review-{ot.num}*.md")):
                    if "BLOCKERS" in first_line(f).upper():
                        return True
        return False

    def _start_review(self, st: dict, num: int, t: dict, pt: pf.PlanTask, sch: dict, free: int) -> None:
        rd, tree = Path(st["run_dir"]), self._task_tree(st, t)
        if "risk" not in t or t.get("risk_round") != t.get("round"):
            sensitive = bool(t.get("sensitive") or self._mails(st, num, None, {"SENSITIVE"}, open_only=False))
            score, why = sw.risk_score(pt, tree, self.runner, sensitive, self._past_blockers(st, pt), sch["review"],
                                       auto_retries=int(t.get("auto_retries", 0)),
                                       real_test_failures=gate_had_real_failures(rd, num))
            t["risk"], t["risk_round"] = {"score": score, "why": why}, t.get("round")
        revs = sw.reviewers_for(sch, t["risk"]["score"])[: self.max_parallel]
        if not revs:
            self._tlog(t, f"ревью выключено схемой {sch['name']}")
            t["stage"] = "ACCEPT_PENDING"
            return
        if free < len(revs):
            return
        launched = utcnow()
        t["launched"] = launched
        p0 = revs[0]
        cli0, m0 = self._eng(p0, "reviewer")
        ub0 = self.ub_for(st, num, pt, sch, "reviewer", p0)
        with self._ub_plan(rd / "PLAN.md", num, ub0[0]):
            ok, tag, out = self.runner.launch_role(rd, "reviewer", num, m0, cli=cli0, **self._tree_kw(t))
        if not ok:
            self.escalate(st, num, "E8", "run_engine.py --role reviewer не стартовал", clip(out, 2000))
            return
        plan = [{"tag": tag, "focus": p0["focus"], "cli": cli0, "model": m0 or "по умолчанию", "report": f"review-{num}.md", "primary": True,
                 "ub": ub0[0], "ub_src": ub0[1]}]
        if len(revs) > 1:
            bases: dict[bool, str] = {}
            for r in revs[1:]:
                tag = f"swarm-review-{r['focus']}-task-{num}"
                report = f"review-{num}-{r['focus']}.md"
                cli, model = self._eng(r, "reviewer")
                model = model or "composer-2.5"
                ub = self.ub_for(st, num, pt, sch, "reviewer", r)
                if ub[0] not in bases:  # same prompt run_engine gives its reviewer, with/without the ub-mode block
                    with self._ub_plan(rd / "PLAN.md", num, ub[0]):
                        bases[ub[0]] = self.runner.reviewer_prompt(rd, num, **self._tree_kw(t))
                self.runner.launch_job(rd, tag, model, tree, bases[ub[0]] + "\n\n" + self.FOCUS.get(r["focus"], ""), rd / "reports" / report,
                                       "reviewer", num, cli=cli, context=pt.paths)
                plan.append({"tag": tag, "focus": r["focus"], "cli": cli, "model": model, "report": report, "primary": False,
                             "ub": ub[0], "ub_src": ub[1]})
        for x in plan:
            self._ub_note(t, "reviewer", (x["ub"], x["ub_src"]), f"reviewer:{x['focus']}")
        t.update(stage="REVIEWING", review_plan=plan, jobs=[x["tag"] for x in plan], role="reviewer", tag=plan[0]["tag"])
        self._tlog(t, f"ревью ×{len(plan)} (риск {t['risk']['score']}: {', '.join(t['risk']['why']) or '0'})")
        self.emit("launched", st, num, f"reviewers ×{len(plan)}: " + ", ".join(f"{x['focus']}/{x['cli']}:{x['model']}{' UB' if x['ub'] else ''}" for x in plan))

    def _file_excerpt(self, p: Path, n: int = 1500) -> str:
        lines = [l for l in _rd(p).splitlines()[1:] if l.strip()]
        return clip("\n".join(lines[:30]), n)

    def _on_reviews_done(self, st: dict, num: int, t: dict, pt: pf.PlanTask) -> None:
        rd = Path(st["run_dir"])
        plan = t.get("review_plan") or []
        for r in plan:
            self._add_job_usage(t, rd, r["tag"])
            r["verdict"] = verdict(rd / "reports" / r["report"], ("BLOCKERS", "OK"))
            r["exit"] = self._job_done(st, r["tag"], t.get("launched"))
        self._ack(st, num)
        vs = [r["verdict"] for r in plan]
        prim = next((r for r in plan if r["primary"]), plan[0])
        caught = prim["verdict"] == "OK" and any(r["verdict"] == "BLOCKERS" for r in plan if not r["primary"])
        t.setdefault("reviews", []).append({"round": t.get("round", 1), "risk": t.get("risk"), "caught_by_extra": caught,
                                            "reviewers": [{k: r.get(k) for k in ("focus", "model", "verdict", "primary", "exit", "ub")} for r in plan]})
        if caught:
            t["extra_catches"] = int(t.get("extra_catches", 0)) + 1
        t.pop("jobs", None)
        t["review_plan"] = []
        sch = self.scheme(st, num, pt)
        self._tlog(t, "ревью: " + ", ".join(f"{r['focus']}={r['verdict']}" for r in plan))
        self.emit("role_done", st, num, "ревью: " + ", ".join(f"{r['focus']}={r['verdict']}" for r in plan))
        ex = "\n".join(f"#### {r['focus']} ({r['model']}): {r['verdict']}\n" + self._file_excerpt(rd / "reports" / r["report"], 2400 // len(plan))
                       for r in plan if r["verdict"] != "OK")
        if any(v not in ("OK", "BLOCKERS") for v in vs):
            fails = int(t.get("engine_fails", 0)) + 1
            t["engine_fails"] = fails
            if fails <= 1:
                t["stage"] = "REVIEW_PENDING"
                self._tlog(t, "ревьюер без вердикта/упал: перезапуск ревью")
            else:
                self.escalate(st, num, "E8", "ревьюер не дал вердикт в первой строке (дважды)", ex)
            return
        t["engine_fails"] = 0
        if all(v == "OK" for v in vs):
            t["stage"] = "ACCEPT_PENDING"
        elif all(v == "BLOCKERS" for v in vs) or not sch["escalate"].get("verdict_conflict", True):
            self._retry_or_escalate(st, num, t, "review", "ревью нашло BLOCKERS", ex)
        else:
            self.escalate(st, num, "E4", "ревьюеры разошлись: " + ", ".join(f"{r['focus']}={r['verdict']}" for r in plan), ex, with_diff=True)

    # ------------------------------------------------------------------ best-of-N (separate git worktrees)
    def _bestof_cleanup(self, st: dict, t: dict) -> None:
        bo = t.get("bestof") or {}
        repo = self._task_tree(st, t)
        for c in bo.get("cands", []):
            try:
                self.runner.worktree_remove(repo, Path(c["wt"]))
            except Exception as ex:  # noqa: BLE001
                self.log(f"worktree remove failed {c['wt']}: {ex}")
            shutil.rmtree(c["wt"], ignore_errors=True)
        if bo.get("base"):
            shutil.rmtree(bo["base"], ignore_errors=True)

    def _start_bestof(self, st: dict, num: int, t: dict, pt: pf.PlanTask, sch: dict) -> None:
        rd, repo = Path(st["run_dir"]), self._task_tree(st, t)
        n = sch["bestof"]["n"]
        base = self.wt_root / f"{st['slug']}-t{num}-r{t.get('round', 1)}"
        start_files = self.runner.changed(repo, pt.paths)
        self._set_plan_status(st, num, "IN_PROGRESS")
        t["launched"] = utcnow()
        t["bestof"] = {"cands": [], "base": str(base), "n": n, "start_files": start_files}
        try:
            rel = rd.relative_to(repo)
        except ValueError:
            rel = Path(".cursor") / "teams" / rd.name
        for k in range(1, n + 1):
            wt = base / f"c{k}"
            if wt.exists():
                self.runner.worktree_remove(repo, wt)
                shutil.rmtree(wt, ignore_errors=True)
            code, out = self.runner.worktree_add(repo, wt)
            if code != 0:
                self._bestof_cleanup(st, t)
                self.escalate(st, num, "E8", "best-of: git worktree add не удался", clip(out, 1500))
                return
            sw.sync_paths(repo, wt, start_files)  # same starting point as a normal retry
            mirror = wt / rel
            for sub in ("mail", "reports", "runs", "participants", "state"):
                (mirror / sub).mkdir(parents=True, exist_ok=True)
            shutil.copy2(rd / "PLAN.md", mirror / "PLAN.md")
            ub = self.ub_for(st, num, pt, sch, "coder", sch.get("coder"))
            mtext, mcrlf = pf.read(mirror / "PLAN.md")  # throwaway copy: the coder's ub-mode stays in it
            pf.write(mirror / "PLAN.md", pf.set_field(mtext, num, "UB", "on" if ub[0] else "off"), mcrlf)
            self._ub_note(t, "coder", ub)
            for extra in ["engines.json"] + [f"state/{x.name}" for x in (rd / "state").glob("qa-*.lock.json")]:
                if (rd / extra).is_file():
                    shutil.copy2(rd / extra, mirror / extra)
            meta = json.loads(_rd(rd / "run.json") or "{}")
            meta.update(repo=str(wt), driver="orch-bestof", parent_run=str(rd))
            (mirror / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            cli, model = self._eng(sch.get("coder"), "coder")
            ok, tag, out = self.runner.launch_role(mirror, "coder", num, model, cli=cli)
            if not ok:
                self._bestof_cleanup(st, t)
                self.escalate(st, num, "E8", "best-of: кодер в worktree не стартовал", clip(out, 1500))
                return
            t["bestof"]["cands"].append({"k": k, "wt": str(wt), "mirror": str(mirror), "tag": tag})
        t.update(stage="BESTOF_CODING", jobs=[c["tag"] for c in t["bestof"]["cands"]], role="coder",
                 coder_runs=int(t.get("coder_runs", 0)) + n)
        self._tlog(t, f"best-of-{n}: кодеры в {base}")
        self.emit("launched", st, num, f"best-of-{n}: {n} кодера в отдельных worktree")

    def _start_bestof_gate(self, st: dict, num: int, t: dict) -> None:
        key = self._gate_slot(st, {"wt": "best-of candidates"})
        if key is None:
            return
        self.gate_busy.add(key)
        t["stage"], t["_gate_live"] = "BESTOF_GATING", True
        t.pop("bestof_gates", None)
        gate_cmd = self._orch_meta(st).get("gate_cmd")
        cands = list(t["bestof"]["cands"])
        pt = pf.task(self._plan(st)[0], num)

        def work():
            res = []
            for c in cands:
                if c.get("exit") != 0:
                    res.append({"k": c["k"], "exit": c.get("exit"), "verdict": "CODER_FAILED", "lines": 0})
                    continue
                try:
                    code, out = self.runner.gate(Path(c["mirror"]), num, gate_cmd, Path(c["wt"]))
                except Exception as ex:  # noqa: BLE001
                    code, out = 99, repr(ex)
                v = verdict(Path(c["mirror"]) / "reports" / f"gate-{num}.md", ("PASS", "FAIL"))
                lines, files = self.runner.diff_lines(Path(c["wt"]), pt.paths if pt else [])
                res.append({"k": c["k"], "exit": code, "verdict": v, "lines": lines, "files": files, "out": out[-1500:]})
            with self.lock:
                self.gate_busy.discard(key)
                t["bestof_gates"] = res
            if self.threaded:
                self.tick_all()

        self.emit("gate_started", st, num, f"best-of gate ×{len(cands)}")
        if self.threaded:
            threading.Thread(target=work, daemon=True, name=f"bestof-gate-{st['slug']}-{num}").start()
        else:
            work()

    def _on_bestof_gated(self, st: dict, num: int, t: dict, pt: pf.PlanTask) -> None:
        rd, repo = Path(st["run_dir"]), self._task_tree(st, t)
        res = t.pop("bestof_gates")
        t.pop("_gate_live", None)
        passing = [r for r in res if r["verdict"] == "PASS" and r["exit"] == 0]
        hist = {"round": t.get("round"), "results": [{k: v for k, v in r.items() if k != "out"} for r in res]}
        t.setdefault("bestof_history", []).append(hist)
        if passing:
            win = min(passing, key=lambda r: (r["lines"], r["k"]))
            c = next(x for x in t["bestof"]["cands"] if x["k"] == win["k"])
            files = set(t["bestof"].get("start_files", [])) | set(self.runner.changed(repo, pt.paths)) | set(self.runner.changed(Path(c["wt"]), pt.paths))
            touched = sw.sync_paths(Path(c["wt"]), repo, sorted(files))
            for f in (Path(c["mirror"]) / "reports").glob(f"coder-*-task-{num}.md"):
                shutil.copy2(f, rd / "reports" / f.name)
            hist["winner"] = win["k"]
            self._set_plan_status(st, num, "DONE")
            self._bestof_cleanup(st, t)
            t["stage"] = "GATE_PENDING"  # re-run the gate in the task's tree (its worktree or the shared tree)
            self._tlog(t, f"best-of: победил кандидат {win['k']} (diff {win['lines']} строк), файлы: {', '.join(touched)}")
            self.emit("bestof_winner", st, num, f"кандидат {win['k']} из {len(res)} (diff {win['lines']} строк); gate в основном дереве")
        else:
            arch = rd / "reports" / "history" / f"task-{num}-round-{t.get('round', 1)}-bestof"
            arch.mkdir(parents=True, exist_ok=True)
            ex = []
            for r, c in zip(res, t["bestof"]["cands"]):
                g = Path(c["mirror"]) / "reports" / f"gate-{num}.md"
                if g.is_file():
                    shutil.copy2(g, arch / f"c{c['k']}-gate-{num}.md")
                ex.append(f"#### кандидат {r['k']}: {r['verdict']}\n" + self._file_excerpt(g, 900))
            self._bestof_cleanup(st, t)
            self._retry_or_escalate(st, num, t, "bestof", f"best-of-{len(res)}: ни один кандидат не прошёл gate", "\n".join(ex))

    # ------------------------------------------------------------------ scouts
    def _check_scouts(self, st: dict) -> None:
        rd = Path(st["run_dir"])
        sc = st.get("scouts") or []
        if not all(self._job_done(st, s["tag"], st.get("scout_started")) is not None for s in sc):
            return
        parts = []
        per = max(400, 3000 // max(1, len(sc)))
        for s in sc:
            u = self._usage_of(rd, s["tag"])
            if u:
                st.setdefault("run_usage", []).append(u)
            rep = rd / "reports" / f"scout-{s['area']}.md"
            ok = first_line(rep).upper().startswith("SCOUT")
            parts.append(f"### {s['area']} — {rep}\n" + (clip("\n".join(l for l in _rd(rep).splitlines()[1:] if l.strip()), per) if ok
                                                        else "(разведчик не дал отчёт; см. " + str(rd / "runs" / s["tag"] / "out.txt") + ")"))
        st["status"] = "DRAFT"
        st["scouts_done"] = utcnow()
        self.emit("scouts_done", st, None, f"{len(sc)} разведчиков готовы")
        self.escalate(st, None, "E1", "новый прогон: разведка готова, нужен PLAN.md", brief=self._e1_brief(st, "\n\n".join(parts)))

    def _scout_hint_line(self, st: dict) -> str:
        if st.get("scout_reason"):  # legacy auto-scout runs
            return f"Разведка: {st['scout_reason']}"
        h = st.get("scout_hint") or {}
        sc = (self.scheme(st).get("scout") or {})
        dflt = "{}:{}".format(*self._eng(sc, "scout"))
        areas = ", ".join(h.get("areas") or []) or "—"
        return (f"Разведка (решаешь ты): подсказка правила схемы — {h.get('why', '—')}; области-кандидаты: {areas}. "
                f"Если нужно: scout(run, areas=[{{name, paths, questions}}]) — по умолчанию {dflt}, до {sc.get('max', 5)} областей; придёт E9.")

    @staticmethod
    def _strip_template_ub(plan: Path) -> None:
        """init_run's template carries `UB: on` in every task; ub-mode is opt-in in orchd, so an explicit line must mean the
        lead wants it. Only the fresh template is touched (start_run), never a PLAN the lead wrote."""
        try:
            text, crlf = pf.read(plan)
        except OSError:
            return
        new = re.sub(r"(?mi)^UB:[ \t]*on[ \t]*\n", "", text)
        if new != text:
            pf.write(plan, new, crlf)

    def _ub_line(self, st: dict) -> str:
        sch = self.scheme(st)
        on, src = self.ub_enabled(st, None, sch)
        rule = self.repo_rule(st)
        skill = " В репозитории есть skill ub-mode." if rule.get("skill") else ""
        return (f"ub-mode (тест до кода · UB-BLOCKER · [ub]): **{'вкл' if on else 'выкл'}** — {src}.{skill} "
                "Включай только если пользователь просил («с UB», «по UB», TDD) или так велит правило репозитория: "
                "submit_plan(run, ub=\"on\") на весь прогон или `UB: on` / `UB-roles: coder=on` в задаче; `UB: off` — выключить задаче.")

    def _e1_brief(self, st: dict, scout_part: str = "") -> str:
        rd = Path(st["run_dir"])
        rec = st.get("recommendation") or {}
        lines = [f"# E1 PLAN_REQUIRED — {st['slug']}",
                 f"Цель: {st.get('goal') or '—'}",
                 f"Схема прогона сейчас: {st.get('scheme') or self.default_scheme}. Рекомендация orchd: **{rec.get('scheme', '—')}** — "
                 + "; ".join(rec.get("why", [])) + " (решаешь ты: submit_plan(run, scheme=...) или `Scheme:` в задаче).",
                 self._scout_hint_line(st),
                 self._ub_line(st),
                 f"Напиши {rd / 'PLAN.md'} (шаблон там): `## Task N`, Status TODO, Blocked by, Role, Paths, Acceptance `- [ ]`, QA, UB (только если нужен), "
                 "для UI-задач `Design: required|optional|none` (или `UI: true`) и при необходимости `Design-mode: lead|cli`; "
                 "необязательно `Scheme: <имя>`; раздел `## Contract` для полос. Потом submit_plan(run). Эскалация закроется сама. "
                 "Если пути или текст задачи похожи на UI (*.xaml, Views/, Pages/, frontend/, макет/экран) — в lint будет "
                 "подсказка «похоже на UI — нужен дизайнер?»; без явного тега дизайнер сам не стартует (схема when=plan)."]
        if scout_part:
            lines += ["## Разведка (выжимки, полные отчёты по ссылкам)", scout_part]
        return clip("\n".join(lines), BRIEF_MAX)

    # ------------------------------------------------------------------ scheme stats (for list_schemes / UI)
    def scheme_stats(self) -> dict:
        out: dict[str, dict] = {}
        with self.lock:
            for st in self.runs.values():
                for n, t in st["tasks"].items():
                    name = t.get("scheme_used")
                    if not name:
                        continue
                    a = out.setdefault(name, {"runs": set(), "tasks": 0, "accepted": 0, "tokens": 0, "cost": 0.0, "cost_unknown": 0,
                                              "escalations": 0, "retries": 0, "reviewer_runs": 0, "extra_reviewer_runs": 0,
                                              "extra_catches": 0, "bestof_rounds": 0, "bestof_wins": 0})
                    a["runs"].add(st["slug"])
                    a["tasks"] += 1
                    a["accepted"] += t.get("stage") == "ACCEPTED"
                    a["tokens"] += int(t.get("tokens") or 0)
                    for u in t.get("usage", []):
                        c = self.cost_fn(u.get("model"), u.get("in") or 0, u.get("cache_write") or 0, u.get("cache_read") or 0, u.get("out") or 0) \
                            if self.cost_fn else None
                        if c is None:
                            a["cost_unknown"] += 1
                        else:
                            a["cost"] += c
                    a["escalations"] += sum(1 for e in st["escalations"].values()
                                            if str(e.get("task")) == n and e["code"] not in ("E1", "E6", "E7"))
                    a["retries"] += int(t.get("auto_retries", 0))
                    for r in t.get("reviews", []):
                        a["reviewer_runs"] += len(r["reviewers"])
                        a["extra_reviewer_runs"] += max(0, len(r["reviewers"]) - 1)
                        a["extra_catches"] += bool(r.get("caught_by_extra"))
                    for b in t.get("bestof_history", []):
                        a["bestof_rounds"] += 1
                        a["bestof_wins"] += "winner" in b
        for name, a in out.items():
            a["runs"] = len(a["runs"])
            a["avg_cost_per_task"] = round(a["cost"] / a["tasks"], 4) if a["tasks"] else None
            a["avg_tokens_per_task"] = a["tokens"] // a["tasks"] if a["tasks"] else None
            a["escalation_rate"] = round(a["escalations"] / a["tasks"], 2) if a["tasks"] else None
            a["cost"] = round(a["cost"], 4)
        return out

    # ------------------------------------------------------------------ views
    def run_detail(self, ref: str) -> dict | None:
        """Full JSON-safe view of one run for the web UI: orchd state per task, PLAN fields, schemes, escalations, events."""
        import copy
        with self.lock:
            st = self.find_run(ref)
            if not st:
                return None
            try:
                _, _, tasks = self._plan(st)
            except OSError:
                tasks = []
            out_tasks = []
            for pt in tasks:
                t = copy.deepcopy(st["tasks"].get(str(pt.num), {}))
                for k in ("bestof_gates", "_gate_live"):
                    t.pop(k, None)
                sname = self.scheme_name(st, pt.num, pt)
                sch = self.schemes.get(sname) or {}
                dg = sch.get("designer") or {}
                out_tasks.append({"n": pt.num, "title": pt.title, "plan": pt.status, "lane": pt.lane,
                                  "paths": pt.paths, "qa": pt.qa, "blocked_by": getattr(pt, "blocked_by", None),
                                  "ui": pt.ui, "design": pt.design, "design_mode": pt.design_mode or dg.get("mode"),
                                  "scheme": sname, "scheme_summary": summary_of(sch),
                                  "scheme_cfg": {"gate": sch.get("gate", True), "accepter": (sch.get("accepter") or {}).get("enabled", True),
                                                 "reviewers": len((sch.get("review") or {}).get("reviewers") or []),
                                                 "review_mode": (sch.get("review") or {}).get("mode"),
                                                 "bestof": (sch.get("bestof") or {}).get("enabled", False),
                                                 "auto_retries": sch.get("auto_retries"), "qa": sch.get("qa"),
                                                 "designer": {"when": dg.get("when"), "mode": dg.get("mode"),
                                                              "lead_review": dg.get("lead_review", False)}},
                                  "budget": int(sch.get("token_budget") or self.budget or 0), "state": t,
                                  "isolation": t.get("isolation") or self.isolation(st, pt.num, pt),
                                  "ub": self._ub_view(st, pt, sch)})
            meta = {k: v for k, v in st.items() if k not in ("tasks", "escalations")}
            meta["isolation_mode"] = self.isolation(st)
            meta["isolation_src"] = "run" if st.get("isolation") in iso.MODES else "settings/scheme"
            try:
                meta["ub_resolved"] = self._ub_resolved(st) | {"repo": {k: v for k, v in self.repo_rule(st).items() if k != "error"}}
            except Exception:  # noqa: BLE001
                pass
            try:
                evs = self.store.recent(200, st["slug"])
            except Exception:  # noqa: BLE001
                evs = [e for e in self.events if e.get("run") == st["slug"]][-200:]
            return {"run": json.loads(json.dumps(meta, default=str)), "tasks": json.loads(json.dumps(out_tasks, default=str)),
                    "escalations": self.escalations(st["slug"], brief=True, include_resolved=True),
                    "events": evs, "cursor": self.cursor(), "lead_connected": self.lead_connected()}

    def status(self, ref: str | None = None) -> dict:
        with self.lock:
            runs = []
            for st in self.runs.values():
                if ref and st is not self.find_run(ref):
                    continue
                try:
                    _, _, tasks = self._plan(st)
                except OSError:
                    tasks = []
                tl = []
                for pt in tasks:
                    t = st["tasks"].get(str(pt.num), {})
                    try:
                        sname = self.scheme_name(st, pt.num, pt)
                        budget = int((self.schemes.get(sname) or {}).get("token_budget") or self.budget or 0)
                    except Exception:  # noqa: BLE001
                        sname, budget = None, self.budget
                    tl.append({"n": pt.num, "title": pt.title[:70], "plan": pt.status, "stage": t.get("stage"), "lane": pt.lane,
                               "scheme": sname, "budget": budget, "ub": {k: ("on" if v.get("on") else "off") for k, v in (t.get("ub") or {}).items()},
                               "coder_runs": t.get("coder_runs", 0), "auto_retries": t.get("auto_retries", 0),
                               "tokens": t.get("tokens", 0), "esc": t.get("esc"), "tag": t.get("tag"),
                               "wait": t.get("wait"), "isolation": t.get("isolation"), "wt": t.get("wt"),
                               "last": (t.get("log") or [[None, None]])[-1]})
                runs.append({"run": st["slug"], "run_dir": st["run_dir"], "status": st["status"], "tasks": tl,
                             "open_escalations": sum(1 for e in st["escalations"].values() if e["status"] == "open"),
                             "error": st["flags"].get("tick_error")})
            return {"cursor": self.cursor(), "engines_running": self.running_engines(), "max_parallel": self.max_parallel,
                    "isolation": self.isolation_default, "max_parallel_gates": self.max_gates,
                    "lead_connected": self.lead_connected(), "runs": runs}
