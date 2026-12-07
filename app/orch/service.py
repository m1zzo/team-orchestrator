"""Glue: builds the Orchestrator from config.json, watches orch run dirs (watchdog) and ticks them; 30s safety rescan."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from .core import Orchestrator
from .engines import Registry
from .notify import make_notifier
from .webhook import make_lead_webhook
from .runner import ScriptRunner

DEFAULT_TF = os.environ.get("TEAM_FEATURE_SCRIPTS") or str(Path.home() / ".cursor" / "skills" / "team-feature" / "scripts")  # config orch.tf_scripts wins
DEFAULT_PY = r"C:\Program Files\Python312\python.exe"
TRIGGER_NAMES = {".done", "PLAN.md", "run.json", "usage.json"}


class OrchService:
    def __init__(self, base: Path, cfg: dict, log):
        self.base, self.cfg, self.log = base, cfg, log
        ocfg = dict(cfg.get("orch") or {})
        runner = ScriptRunner(Path(ocfg.get("tf_scripts") or DEFAULT_TF), ocfg.get("python") or DEFAULT_PY)
        cost_fn = None
        try:
            import sys as _s
            _s.path.insert(0, str(base / "app"))
            from pricing import Prices
            prices = Prices(base / "prices.json")
            cost_fn = lambda m, i, cw, cr, o: prices.cursor_cost(m, cw, i, cr, o)  # noqa: E731
        except Exception as ex:  # noqa: BLE001
            log(f"prices unavailable: {ex}")
        ej = Path(runner.tf).parent / "engines.json"
        try:
            from .engines import ADAPTERS
            ADAPTERS["claude"].prices_path = base / "prices.json"  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
        self.engines = Registry(base / "data", hint={"cursor_agent": runner.cursor_agent()}, log=log, seed_from=ej)
        runner.engines = self.engines
        self.o = Orchestrator(ocfg, base / "data", runner, notifier=make_notifier(cfg, log), log=log,
                              schemes_dir=base / "schemes", cost_fn=cost_fn, engines=self.engines)
        self.o.on_register = self.watch
        self.o.lead_webhook = make_lead_webhook(cfg, base, log)
        try:
            from runs_store import runs_root
            self.o.runs_root = runs_root(cfg)
        except Exception as ex:  # noqa: BLE001
            log(f"runs root unavailable: {ex}")
        self.o.repo_ub = dict(cfg.get("repo_ub") or {})  # per-repo ub-mode override (Settings → repos)
        self.rescan = int(ocfg.get("rescan_sec", 30))
        self.pending: set[str] = set()
        self.ev = threading.Event()
        self.obs = None
        self.watched: set[str] = set()
        self.plock = threading.Lock()

    def start(self) -> None:
        self.engines.refresh_async()  # discovery on every start (cached list is used meanwhile)
        try:
            from watchdog.observers import Observer
            self.obs = Observer()
            self.obs.daemon = True
            self.obs.start()
        except Exception as ex:  # noqa: BLE001
            self.log(f"watchdog unavailable ({ex}); falling back to {min(self.rescan, 5)}s rescans")
            self.rescan = min(self.rescan, 5)
        try:
            self.o.discover([Path(r) for r in self.cfg.get("team_repos", [])])
        except Exception as ex:  # noqa: BLE001
            self.log(f"discover failed: {ex}")
        for rd in list(self.o.runs):
            self.watch(Path(rd))
        threading.Thread(target=self.loop, daemon=True, name="orchd").start()
        threading.Thread(target=self.notify_loop, daemon=True, name="orchd-notify").start()
        self.log(f"orchd started: {len(self.o.runs)} orch run(s), watchdog={'on' if self.obs else 'off'}")

    def watch(self, rd: Path) -> None:
        key = str(rd)
        if not self.obs or key in self.watched:
            return
        from watchdog.events import FileSystemEventHandler
        svc = self

        class H(FileSystemEventHandler):
            def on_any_event(self, event):  # noqa: N802
                p = Path(getattr(event, "dest_path", "") or event.src_path)
                parts = p.parts
                if "state" in parts[-3:-1] or p.suffix in (".orchtmp", ".tmp"):
                    return
                if p.name in TRIGGER_NAMES or (p.suffix == ".md" and ("mail" in parts or "reports" in parts)):
                    svc.poke(key)

        try:
            self.obs.schedule(H(), key, recursive=True)
            self.watched.add(key)
        except Exception as ex:  # noqa: BLE001
            self.log(f"watch failed {key}: {ex}")

    def poke(self, key: str) -> None:
        with self.plock:
            self.pending.add(key)
        self.ev.set()

    def loop(self) -> None:
        last_full = 0.0
        while True:
            fired = self.ev.wait(timeout=self.rescan)
            if fired:
                time.sleep(0.5)  # debounce bursts (report + .done + mail)
                self.ev.clear()
            with self.plock:
                keys, self.pending = self.pending, set()
            try:
                if not fired or time.time() - last_full >= self.rescan:
                    self.o.tick_all()
                    last_full = time.time()
                else:
                    for k in keys:
                        st = self.o.runs.get(k)
                        if st:
                            self.o.tick(st)
            except Exception as ex:  # noqa: BLE001
                self.log(f"orchd loop error: {ex!r}")

    def notify_loop(self) -> None:
        """Telegram outbox: escalations + run-finished (DONE/CLOSED) via notify_ev; retries with backoff, 10-min reminders."""
        while True:
            self.o.notify_ev.wait(timeout=5)
            self.o.notify_ev.clear()
            try:
                self.o.notify_tick()
            except Exception as ex:  # noqa: BLE001
                self.log(f"notify loop error: {ex!r}")
