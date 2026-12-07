"""Archive tab: run_index listing, slug/key lookup, read-only detail for unregistered runs."""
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
import runs_store as rs  # noqa: E402
from orch.archive_view import detail_from_index  # noqa: E402
from orch.core import Orchestrator  # noqa: E402
from test_orch import PLAN, FakeRunner  # noqa: E402


def _index(con, d: Path, kind: str = "import") -> dict:
    idn = rs.ident(d)
    sig, n, size = rs.signature(d)
    rs._upsert(con, idn, d, kind, None, sig, n, size)
    con.commit()
    return idn


class PrefixTest(unittest.TestCase):
    def test_examples(self):
        self.assertEqual(rs.slug_prefix("client-s8-r-view"), "client-s8")
        self.assertEqual(rs.slug_prefix("client-s2-phase24"), "client-s2")
        self.assertEqual(rs.slug_prefix("rsn-ifc-mapping-bugs"), "rsn-ifc")
        self.assertEqual(rs.slug_prefix("fm-ifc-export"), "fm-ifc")
        self.assertEqual(rs.slug_prefix("polish-s10"), "polish-s10")
        self.assertEqual(rs.slug_prefix("client-refactor-s0"), "client-refactor")
        self.assertEqual(rs.slug_prefix("people-b1"), "people")
        self.assertEqual(rs.slug_prefix("three-fixes"), "three")
        self.assertEqual(rs.slug_prefix(""), "")


class ArchiveListTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        b = Path(self.tmp.name)
        self.root = b / "runs"
        self.repo = b / "YourRepo"
        self.repo.mkdir()
        self.dbp = b / "orch.db"
        db.init(self.dbp)
        self.con = db.connect(self.dbp)
        rs.ensure_schema(self.con)
        # older import
        d1 = self.root / "_archive" / "YourRepo" / "wt-a" / "_closed" / "client-s8-r-view"
        d1.mkdir(parents=True)
        (d1 / "PLAN.md").write_text("# PLAN: s8\n\nCreated: 2026-11-10T17:35:00Z\n\n## Task 1: a\nStatus: ACCEPTED\n", encoding="utf-8")
        (d1 / "run.json").write_text(json.dumps({
            "repo": str(self.repo), "slug": "client-s8-r-view", "status": "CLOSED",
            "created": "2026-11-10T17:35:00Z", "title": "Вид RSN",
        }), encoding="utf-8")
        id1 = _index(self.con, d1, "import")
        self.key1, self.dir1 = id1["key"], d1
        # newer legacy, same slug on another tree (collision)
        d2 = self.root / "_archive" / "YourRepo" / "YourRepo" / "_closed" / "client-s8-r-view"
        d2.mkdir(parents=True)
        (d2 / "PLAN.md").write_text("# PLAN: s8-old\n\nCreated: 2026-11-12T08:00:00Z\n\n## Task 1: b\nStatus: TODO\n", encoding="utf-8")
        (d2 / "run.json").write_text(json.dumps({
            "repo": str(self.repo / "other") if False else str(b / "OtherRepo"),
            "slug": "client-s8-r-view", "status": "CLOSED", "created": "2026-11-12T08:00:00Z",
        }), encoding="utf-8")
        # force a different tree via ident: OtherRepo name
        id2 = _index(self.con, d2, "legacy")
        self.key2, self.dir2 = id2["key"], d2
        # native, later
        d3 = self.root / "YourRepo" / "main" / "wpf-build-warnings"
        d3.mkdir(parents=True)
        (d3 / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (d3 / "run.json").write_text(json.dumps({
            "repo": str(self.repo), "slug": "wpf-build-warnings", "status": "ACTIVE",
            "created": "2026-11-21T08:12:00Z", "driver": "orch",
        }), encoding="utf-8")
        id3 = _index(self.con, d3, "native")
        self.key3, self.dir3 = id3["key"], d3
        # usage counts for the first import
        self.con.execute(
            "INSERT INTO runs(run_id, slug, title, status, closed, sprint, created, tasks_total, tasks_accepted) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (str(d1), "client-s8-r-view", "Вид RSN", "CLOSED", 1, "без спринта",
             "2026-11-10 17:35:00", 2, 2),
        )
        self.con.commit()

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_newest_first_and_counts(self):
        out = rs.list_archive(self.con)
        self.assertEqual(out["all"], 3)
        slugs = [i["slug"] for i in out["items"]]
        # wpf (21st) then colliding s8 of Nov 12, then Nov 10
        self.assertEqual(slugs[0], "wpf-build-warnings")
        self.assertEqual(out["items"][0]["kind"], "native")
        s8 = [i for i in out["items"] if i["slug"] == "client-s8-r-view"]
        self.assertEqual(len(s8), 2)
        self.assertTrue(all(i["ambiguous"] for i in s8))
        older = next(i for i in s8 if i["key"] == self.key1)
        self.assertEqual((older["tasks_total"], older["tasks_accepted"]), (2, 2))
        self.assertEqual(older["title"], "Вид RSN")
        prefs = {p["prefix"]: p["n"] for p in out["prefixes"]}
        self.assertEqual(prefs["client-s8"], 2)
        self.assertEqual(prefs["wpf-build"], 1)

    def test_created_formats_sort_together(self):
        # space-separated UTC from the usage table vs T-separated index created
        items = rs.list_archive(self.con)['items']
        created = [i['created'] for i in items]
        self.assertTrue(all('T' in c and c.endswith('Z') for c in created if c))
        self.assertEqual(created, sorted(created, reverse=True))
        self.assertEqual(items[0]['slug'], 'wpf-build-warnings')

    def test_filters(self):

        self.assertEqual(rs.list_archive(self.con, q="wpf-build")["total"], 1)
        self.assertEqual(rs.list_archive(self.con, kind="import")["total"], 1)
        self.assertEqual(rs.list_archive(self.con, kind="legacy")["total"], 1)
        self.assertEqual(rs.list_archive(self.con, prefix="client-s8")["total"], 2)
        self.assertEqual(rs.list_archive(self.con, date_from="2026-11-21")["total"], 1)
        self.assertEqual(rs.list_archive(self.con, date_to="2026-11-11")["total"], 1)
        # live overlay: native dir is DONE → status filter sees DONE
        live = {str(self.dir3): "DONE"}
        out = rs.list_archive(self.con, status="DONE", live=live)
        self.assertEqual(out["total"], 1)
        self.assertTrue(out["items"][0]["live"])
        self.assertEqual(out["items"][0]["status"], "DONE")

    def test_lookup_key_and_collision(self):
        self.assertEqual(len(rs.lookup_index(self.con, "client-s8-r-view")), 2)
        one = rs.lookup_index(self.con, key=self.key1)
        self.assertEqual(len(one), 1)
        self.assertEqual(one[0]["dir"], str(self.dir1))
        # unique slug
        u = rs.lookup_index(self.con, "wpf-build-warnings")
        self.assertEqual(len(u), 1)
        # key as ref
        self.assertEqual(rs.lookup_index(self.con, self.key3)[0]["slug"], "wpf-build-warnings")


class ArchiveDetailTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        b = Path(self.tmp.name)
        self.con = db.connect(b / "orch.db")
        db.init(b / "orch.db")
        rs.ensure_schema(self.con)
        self.o = Orchestrator({"max_parallel": 2, "lead_idle_sec": 0, "worktrees_dir": str(b / "wt")},
                              b / "data", FakeRunner(), threaded_gates=False, schemes_dir=b / "schemes")
        self.root = b / "runs"
        self.repo = b / "repo"
        self.repo.mkdir()

    def tearDown(self):
        self.o.store.close()
        self.con.close()
        self.tmp.cleanup()

    def test_detail_from_orch_json_does_not_register(self):
        d = self.root / "repo" / "repo" / "_closed" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (d / sub).mkdir(parents=True)
        (d / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (d / "run.json").write_text(json.dumps({
            "slug": "demo", "repo": str(self.repo), "driver": "orch",
            "status": "CLOSED", "created": "2026-11-21T08:12:00Z",
        }), encoding="utf-8")
        (d / "state" / "orch.json").write_text(json.dumps({
            "version": 1, "status": "CLOSED", "slug": "demo", "repo": str(self.repo),
            "created": "2026-11-21T08:12:00Z", "scheme": "standard",
            "tasks": {"1": {"stage": "ACCEPTED", "coder_runs": 2, "tokens": 100,
                            "log": [["2026-11-21T08:20:00Z", "gate PASS"],
                                    ["2026-11-21T08:25:00Z", "lead принял"]]},
                      "2": {"stage": "BLOCKED", "log": [["2026-11-21T08:30:00Z", "blocked"]]}},
            "escalations": {}, "flags": {},
        }), encoding="utf-8")
        idn = _index(self.con, d, "native")
        self.assertEqual(self.o.runs, {})
        view = detail_from_index(self.o, self.con, dict(self.con.execute("SELECT * FROM run_index WHERE key=?", (idn["key"],)).fetchone()))
        self.assertIsNotNone(view)
        self.assertEqual(self.o.runs, {})  # not registered
        self.assertTrue(view["run"]["archived"])
        self.assertEqual(view["run"]["slug"], "demo")
        self.assertEqual(view["run"]["status"], "CLOSED")
        self.assertEqual(len(view["tasks"]), 2)
        t1 = next(t for t in view["tasks"] if t["n"] == 1)
        self.assertEqual(t1["state"]["stage"], "ACCEPTED")
        logs = " ".join(x[1] for x in t1["state"]["log"])
        self.assertIn("gate PASS", logs)
        self.assertIn("принял", logs)

    def test_detail_without_orch_json_builds_timeline(self):
        d = self.root / "_archive" / "YourRepo" / "wt" / "_closed" / "fm-ifc-export"
        for sub in ("reports", "runs", "state", "mail/lead", "participants"):
            (d / sub).mkdir(parents=True)
        (d / "PLAN.md").write_text(
            "# PLAN: fm\n\nCreated: 2026-10-28T08:03:00Z\n\n"
            "## Task 1: export\nStatus: ACCEPTED\nBlocked by: none\nRole: none\nUB: off\nQA: off\nPaths: a/\nTests: all\n\n"
            "Body is long enough for the plan parser to treat this as a real task with acceptance notes.\n\n"
            "Acceptance:\n- [x] done\n",
            encoding="utf-8",
        )
        (d / "run.json").write_text(json.dumps({
            "slug": "fm-ifc-export", "repo": str(self.repo), "status": "CLOSED",
            "created": "2026-10-28T08:03:00Z", "title": "FM IFC",
        }), encoding="utf-8")
        (d / "participants" / "coder-1-task-1.json").write_text(json.dumps({
            "status": "done", "role": "coder-1", "task": "1",
            "started": "2026-10-28T09:00:00Z", "finished": "2026-10-28T09:10:00Z", "exit": 0,
        }), encoding="utf-8")
        (d / "mail" / "lead" / "2026-10-28T09-10-00Z_coder-1_1.md").write_text(
            "from: coder-1\nkind: DONE\ntask: 1\nts: 2026-10-28T09:10:00Z\nStatus: OPEN\n\nok\n",
            encoding="utf-8",
        )
        self.con.execute(
            "INSERT INTO participants(run_id, tag, role, task, status, started, finished, exit_code, has_done) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (str(d), "reviewer-task-1", "reviewer", "1", "done",
             "2026-10-28 09:20:00", "2026-10-28 09:25:00", "0", 1),
        )
        self.con.commit()
        idn = _index(self.con, d, "legacy")
        row = dict(self.con.execute("SELECT * FROM run_index WHERE key=?", (idn["key"],)).fetchone())
        view = detail_from_index(self.o, self.con, row)
        self.assertTrue(view["run"]["archived"])
        self.assertEqual(view["run"]["kind"], "legacy")
        self.assertEqual(self.o.find_run("fm-ifc-export"), None)
        t1 = next(t for t in view["tasks"] if t["n"] == 1)
        self.assertEqual(t1["plan"], "ACCEPTED")
        text = " ".join(x[1] for x in t1["state"]["log"])
        self.assertIn("кодер", text)
        self.assertIn("DONE", text)
        self.assertIn("ревью", text)
        self.assertTrue(any("09:00" in x[0] or "09:00:00" in x[0] for x in t1["state"]["log"]) or "запущен" in text)


if __name__ == "__main__":
    unittest.main()
