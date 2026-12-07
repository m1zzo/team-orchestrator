"""Central runs root: legacy mirror, folder import, dedupe, dashboard import, orchd close_run / discover."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import importers  # noqa: E402
import runs_store as rs  # noqa: E402
from orch.core import Orchestrator  # noqa: E402
from test_orch import PLAN, FakeRunner  # noqa: E402


def mkrun(d: Path, slug: str, repo: Path | None, created: str = "2026-11-01T10:00:00Z", status: str = "ACTIVE", extra: dict | None = None) -> Path:
    for sub in ("mail/lead", "reports", "runs/coder-backend-task-1", "state", "participants"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    (d / "PLAN.md").write_text(f"# PLAN: {slug}\n\nCreated: {created}\n\n## Task 1: x\nStatus: ACCEPTED\n", encoding="utf-8")
    if repo is not None:
        (d / "run.json").write_text(json.dumps({"repo": str(repo), "slug": slug, "status": status, "created": created, **(extra or {})}), encoding="utf-8")
    (d / "reports" / "review-1.md").write_text("ACCEPT\n", encoding="utf-8")
    return d


def tree_mtimes(d: Path) -> dict:
    return {str(p.relative_to(d)): (p.stat().st_mtime, p.stat().st_size) for p in d.rglob("*")}


class RunsStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        b = Path(self.tmp.name)
        self.repo = b / "YourRepo"
        self.wt = self.repo / ".claude" / "worktrees" / "wt1"
        self.root = b / "runs"
        self.cfg = {"team_repos": [str(self.repo)], "runs_root": str(self.root)}
        self.dbp = b / "orch.db"
        db.init(self.dbp)
        self.con = db.connect(self.dbp)
        rs._tree_cache.clear()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_legacy_mirror_incremental_readonly_and_closed_follow(self):
        a = mkrun(self.repo / ".cursor" / "teams" / "feat-a", "feat-a", self.repo)
        w = mkrun(self.wt / ".cursor" / "teams" / "feat-w", "feat-w", self.wt)
        before = tree_mtimes(a)
        st = rs.sync_all(self.con, self.cfg)
        self.assertEqual((st["legacy"], st["copied"]), (2, 2))
        ca = self.root / "_archive" / "YourRepo" / "YourRepo" / "feat-a"
        cw = self.root / "_archive" / "YourRepo" / "wt1" / "feat-w"
        self.assertTrue((ca / "PLAN.md").is_file() and (cw / "reports" / "review-1.md").is_file())
        self.assertEqual(tree_mtimes(a), before)  # source untouched
        st2 = rs.sync_all(self.con, self.cfg)
        self.assertEqual((st2["copied"], st2["unchanged"]), (0, 2))
        # worktree removed -> the copy and the index row stay
        shutil.rmtree(self.repo / ".claude")
        rs.sync_all(self.con, self.cfg)
        self.assertTrue(cw.is_dir())
        dirs = rs.index_dirs(self.con, self.cfg)
        self.assertEqual(sorted(d.name for d, _, _ in dirs), ["feat-a", "feat-w"])
        # legacy run closed (moved to _closed by registry.py) -> our copy follows into _closed, no duplicate
        shutil.move(str(a), str(self.repo / ".cursor" / "teams" / "_closed" / "feat-a"))
        (self.repo / ".cursor" / "teams" / "_closed" / "feat-a" / "mail" / "lead" / "new.md").write_text("x", encoding="utf-8")
        rs.sync_all(self.con, self.cfg)
        closed = self.root / "_archive" / "YourRepo" / "YourRepo" / "_closed" / "feat-a"
        self.assertTrue((closed / "mail" / "lead" / "new.md").is_file())
        self.assertFalse(ca.exists())
        self.assertEqual(self.con.execute("SELECT count(*) FROM run_index").fetchone()[0], 2)

    def test_import_folder_dedupes_with_mirror_and_keeps_newer(self):
        a = mkrun(self.repo / ".cursor" / "teams" / "feat-a", "feat-a", self.repo)
        rs.sync_all(self.con, self.cfg)
        backup = Path(self.tmp.name) / "backup" / "teams"
        shutil.copytree(a, backup / "feat-a")
        old = mkrun(backup / "_closed" / "old-run", "old-run", None, created="2026-10-01T09:00:00Z")
        mkrun(backup / "rf-1", "rf-1", self.repo / ".claude" / "worktrees" / "refactor-s1")
        copy = self.root / "_archive" / "YourRepo" / "YourRepo" / "feat-a"
        (copy / "PLAN.md").write_text("# PLAN: newer in archive\n", encoding="utf-8")
        future = time.time() + 100
        os.utime(copy / "PLAN.md", (future, future))
        res = rs.import_folder(self.con, self.cfg, backup.parent, repo="YourRepo", tree="refactor-s1")
        self.assertTrue(res["ok"])
        self.assertEqual(res["found"], 3)
        self.assertIn("newer in archive", (copy / "PLAN.md").read_text(encoding="utf-8"))  # newer target kept
        self.assertTrue((self.root / "_archive" / "YourRepo" / "refactor-s1" / "_closed" / "old-run" / "PLAN.md").is_file())
        self.assertTrue((self.root / "_archive" / "YourRepo" / "refactor-s1" / "rf-1").is_dir())
        self.assertTrue((old / "PLAN.md").is_file())  # source kept
        self.assertEqual(self.con.execute("SELECT count(*) FROM run_index").fetchone()[0], 3)
        bad = rs.import_folder(self.con, self.cfg, self.root / "_archive")
        self.assertFalse(bad["ok"])
        # an archived copy closed in place (registry.py close moves it to _closed): the index follows
        rf = self.root / "_archive" / "YourRepo" / "refactor-s1" / "rf-1"
        shutil.move(str(rf), str(rf.parent / "_closed" / "rf-1"))
        dirs = rs.index_dirs(self.con)
        self.assertIn(rf.parent / "_closed" / "rf-1", [d for d, _, _ in dirs])
        self.assertEqual(len(dirs), 3)

    def test_same_slug_different_run_gets_suffix(self):
        mkrun(self.repo / ".cursor" / "teams" / "feat-a", "feat-a", self.repo, created="2026-11-01T10:00:00Z")
        rs.sync_all(self.con, self.cfg)
        other = Path(self.tmp.name) / "imp"
        mkrun(other / "feat-a", "feat-a", self.repo, created="2026-11-05T10:00:00Z")
        rs.import_folder(self.con, self.cfg, other)
        names = sorted(p.name for p in (self.root / "_archive" / "YourRepo" / "YourRepo").iterdir())
        self.assertEqual(names, ["feat-a", "feat-a~2026-11-05T1000"])

    def test_native_wins_and_dashboard_import(self):
        native = mkrun(self.root / "YourRepo" / "YourRepo" / "feat-n", "feat-n", self.repo)
        legacy = mkrun(self.repo / ".cursor" / "teams" / "feat-n", "feat-n", self.repo)  # same run seen twice
        mkrun(self.repo / ".cursor" / "teams" / "feat-b", "feat-b", self.repo)
        rs.sync_all(self.con, self.cfg)
        self.assertFalse((self.root / "_archive" / "YourRepo" / "YourRepo" / "feat-n").exists())
        dirs = rs.index_dirs(self.con, self.cfg)
        self.assertEqual(len(dirs), 2)
        self.assertIn(native, [d for d, _, _ in dirs])
        res = importers.import_runs(self.con, [], dirs)
        self.assertEqual(res["runs"], 2)
        repos = {r[0] for r in self.con.execute("SELECT repo FROM runs")}
        self.assertEqual(repos, {str(self.repo)})
        self.assertTrue(legacy.is_dir())

    def test_status_and_skill_config(self):
        rs.sync_all(self.con, self.cfg)
        cfgp = Path(self.tmp.name) / "home" / ".team-feature" / "config.json"
        old = rs.TF_CONFIG
        rs.TF_CONFIG = cfgp
        try:
            r1 = rs.write_skill_config(self.root)
            self.assertIsNone(r1["backup"])
            r2 = rs.write_skill_config(self.root)
            self.assertTrue(Path(r2["backup"]).is_file())
            st = rs.status(self.con, self.cfg)
            self.assertTrue(st["skill_root_matches"])
            self.assertEqual(st["root"], str(self.root))
        finally:
            rs.TF_CONFIG = old


class CloseRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.root = base / "runs"
        self.rd = self.root / "repo" / "repo" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.rd / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = FakeRunner()
        closed_to = self.root / "repo" / "repo" / "_closed" / "demo"

        def close_run(rd):
            closed_to.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(rd), str(closed_to))
            return 0, str(closed_to) + "\n"
        self.r.close_run = close_run
        self.o = Orchestrator({"max_parallel": 4, "lead_idle_sec": 0, "worktrees_dir": str(base / "wt")}, base / "data", self.r,
                              threaded_gates=False, schemes_dir=base / "schemes")
        self.o.runs_root = self.root

    def tearDown(self):
        self.o.store.close()
        self.tmp.cleanup()

    def test_discover_root_and_close(self):
        self.o.discover([])
        st = self.o.find_run("demo")
        self.assertIsNotNone(st)
        st["status"] = "RUNNING"
        self.o.escalate(st, None, "E1", "test", "brief")
        self.assertEqual(len(self.o.unacked()), 1)
        st["tasks"].setdefault("1", {"stage": "CODING"})["stage"] = "CODING"
        self.assertFalse(self.o.close_run("demo")["ok"])  # a role in flight
        st["tasks"]["1"]["stage"] = "WAIT"
        res = self.o.close_run("demo", "stale e2e")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["moved_to"], str(self.root / "repo" / "repo" / "_closed" / "demo"))
        self.assertIsNone(self.o.find_run("demo"))
        self.assertEqual(self.o.unacked(), [])
        self.assertEqual(self.o.active_runs(), [])
        saved = json.loads((self.root / "repo" / "repo" / "_closed" / "demo" / "state" / "orch.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["status"], "CLOSED")
        self.o.discover([])  # _closed is not rediscovered
        self.assertIsNone(self.o.find_run("demo"))

    def test_start_run_passes_runs_root(self):
        seen = {}

        def init_run(repo, name, title, goal, worktree, base, runs_root=None):
            seen["runs_root"] = runs_root
            return 1, "no"
        self.r.init_run = init_run
        self.o.start_run(str(self.repo), "x")
        self.assertEqual(seen["runs_root"], str(self.root))


if __name__ == "__main__":
    unittest.main()
