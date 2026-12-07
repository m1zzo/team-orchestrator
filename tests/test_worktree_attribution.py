"""Claude turns of a lead sitting in the main checkout are attributed to runs living in its worktrees."""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db  # noqa: E402
import importers  # noqa: E402


class WorktreeAttributionTest(unittest.TestCase):
    def test_lead_in_main_checkout_is_attributed_to_worktree_run(self):
        con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript(db.SCHEMA)
        # native separators: the importer works on os.path semantics (Windows paths on Windows, POSIX paths on Linux)
        base = os.path.join(os.path.abspath(os.sep), "src")
        main = os.path.join(base, "App")
        wt = os.path.join(base, "App.wt", "feat")
        con.execute("INSERT INTO runs(run_id, slug, repo, created, last_ts) VALUES ('r1','feat',?,'2026-11-21 13:45:00','2026-11-21 18:00:00')", (wt,))
        for mid, cwd, ts in (("a", main, "2026-11-21 14:00:00"), ("b", wt, "2026-11-21 14:01:00"),
                             ("c", main, "2026-11-21 23:30:00"), ("d", os.path.join(base, "Other"), "2026-11-21 14:00:00")):
            con.execute("INSERT INTO claude_turns(msg_id, ts, cwd, inp, cache_w, cache_w5, cache_w1h, cache_r, out, thinking) "
                        "VALUES (?,?,?,0,0,0,0,0,0,0)", (mid, ts, cwd))
        importers.attribute_claude(con)
        got = {r["msg_id"]: r["run_id"] for r in con.execute("SELECT msg_id, run_id FROM claude_turns")}
        self.assertEqual(got, {"a": "r1", "b": "r1", "c": None, "d": None})


if __name__ == "__main__":
    unittest.main()

