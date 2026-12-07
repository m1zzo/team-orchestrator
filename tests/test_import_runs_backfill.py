"""Backfill: runs only under runs/_archive (and native _closed) must reach run_index + import_runs."""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import importers  # noqa: E402
import runs_store as rs  # noqa: E402


def _mk_archive_closed(root: Path, repo: str, tree: str, slug: str, created: str, *, with_run_json: bool = True) -> Path:
    d = root / "_archive" / repo / tree / "_closed" / slug
    for sub in ("mail/lead", "reports", "state"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    (d / "PLAN.md").write_text(
        f"# PLAN: {slug}\n\nCreated: {created}\n\n## Task 1: probe\nStatus: ACCEPTED\n",
        encoding="utf-8",
    )
    if with_run_json:
        (d / "run.json").write_text(
            json.dumps({"slug": slug, "created": created, "status": "CLOSED", "repo": f"G:/fake/{tree}"}),
            encoding="utf-8",
        )
    return d


def _mk_native_closed(root: Path, repo: str, tree: str, slug: str, created: str) -> Path:
    d = root / repo / tree / "_closed" / slug
    d.mkdir(parents=True, exist_ok=True)
    (d / "PLAN.md").write_text(f"# PLAN: {slug}\n\nCreated: {created}\n\n## Task 1: x\nStatus: DONE\n", encoding="utf-8")
    return d


class ImportRunsBackfillTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "runs"
        self.cfg = {"runs_root": str(self.root), "team_repos": []}
        self.dbp = Path(self.tmp.name) / "orch.db"
        db.init(self.dbp)
        self.con = db.connect(self.dbp)
        rs._tree_cache.clear()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_archive_only_e2e_closed_run_indexed_and_imported(self):
        """As 2026-11-20 e2e: copy in runs/_archive/.../_closed/slug without legacy source."""
        created = "2026-11-20T16:32:54Z"
        d = _mk_archive_closed(self.root, "e2e", "e2e", "orch-e2e-2032", created)
        st = rs.sync_all(self.con, self.cfg)
        self.assertGreaterEqual(st["archive"], 1, st)
        key = rs.ident(d, names_hint=rs._layout_names(d, self.root))["key"]
        row = self.con.execute("SELECT dir, kind FROM run_index WHERE key=?", (key,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["kind"], "legacy")
        self.assertTrue((Path(row["dir"]) / "PLAN.md").is_file())

        dirs = rs.index_dirs(self.con, self.cfg)
        self.assertEqual(len(dirs), 1)
        res = importers.import_runs(self.con, [], dirs)
        self.assertEqual(res["runs"], 1)
        slug = self.con.execute("SELECT slug, created FROM runs").fetchone()
        self.assertEqual(slug["slug"], "orch-e2e-2032")
        self.assertIn("2026-11-20", slug["created"])

    def test_native_closed_layout_without_run_json(self):
        """2026-11-21-style native run: repo/tree/_closed/slug (names from path, not parent bug)."""
        d = _mk_native_closed(self.root, "YourRepo", "wpf-build-warnings", "wpf-build-warnings", "2026-11-21T08:12:50Z")
        rs.sync_all(self.con, self.cfg)
        idn = rs.ident(d, names_hint=rs._layout_names(d, self.root))
        self.assertEqual((idn["repo"], idn["tree"]), ("YourRepo", "wpf-build-warnings"))
        row = self.con.execute("SELECT 1 FROM run_index WHERE key=?", (idn["key"],)).fetchone()
        self.assertIsNotNone(row)

    def test_archive_backfill_idempotent(self):
        d = _mk_archive_closed(self.root, "revit", "revit", "rsn-ifc-plugin", "2026-11-21T07:38:41Z")
        st1 = rs.sync_all(self.con, self.cfg)
        st2 = rs.sync_all(self.con, self.cfg)
        self.assertGreaterEqual(st1["archive"], 1)
        self.assertEqual(st2.get("archive", 0), 0)
        self.assertEqual(self.con.execute("SELECT count(*) FROM run_index").fetchone()[0], 1)

    def test_run_index_table_on_db_init(self):
        con = db.connect(self.dbp)
        cols = {r[1] for r in con.execute("PRAGMA table_info(run_index)")}
        con.close()
        self.assertIn("dir", cols)
        self.assertIn("kind", cols)


if __name__ == "__main__":
    unittest.main()