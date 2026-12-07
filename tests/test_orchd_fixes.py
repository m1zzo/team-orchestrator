"""orchd fixes after export-parity-s3: engine idle watchdog (E8), scope message, snapshot commit, process helpers."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orch import isolation as iso  # noqa: E402
from orch import procs as pr  # noqa: E402
import test_orch as T  # noqa: E402


class OrchBase(unittest.TestCase):
    """test_orch.OrchTest fixtures without re-running its tests."""
    setUp = T.OrchTest.setUp
    tearDown = T.OrchTest.tearDown
    stage = T.OrchTest.stage
    ticks = T.OrchTest.ticks
    open_esc = T.OrchTest.open_esc


class _Hook:
    def __init__(self):
        self.sent = []

    def enqueue(self, payload):
        self.sent.append(payload)


class IdleWatchdogTest(OrchBase):
    def test_idle_engine_raises_e8_with_webhook_then_accept_waits_and_retry_relaunches(self):
        hook = _Hook()
        self.o.lead_webhook = hook
        self.o.submit_plan("demo")
        self.assertEqual(self.stage(1), "CODING")
        self.ticks()
        self.assertEqual(self.open_esc(), [])           # default 20 min: nothing yet
        self.o.engine_idle_min = 0.001                  # 0.06 s
        time.sleep(0.15)
        self.o.tick(self.st)
        esc = self.open_esc()
        self.assertEqual([e["code"] for e in esc], ["E8"])
        self.assertIn("движок молчит", esc[0]["why"])
        self.assertTrue(hook.sent, "lead webhook must fire for the idle escalation")
        res = self.o.resolve(esc[0]["id"], "accept", "")
        self.assertTrue(res["ok"], res)
        self.assertIn(self.stage(1), ("CODING", "ESCALATED"))
        self.assertNotIn(1, self.st["flags"].get("budget_ack", []))  # an idle accept is not a budget acknowledgement
        self.o.engine_idle_min = 0.001
        time.sleep(0.15)
        self.o.tick(self.st)
        esc = self.open_esc()
        self.assertEqual([e["code"] for e in esc], ["E8"])
        n = len(self.r.launched)
        self.o.engine_idle_min = 0
        res = self.o.resolve(esc[0]["id"], "retry_with_brief", "останови FakeAgents перед DONE")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.r.launched[n:], [("coder", 1, "coder-x-task-1")])
        log = " ".join(m for _, m in self.st["tasks"]["1"]["log"])
        self.assertIn("гашу движок", log)

    def test_written_stream_keeps_watchdog_quiet(self):
        self.o.submit_plan("demo")
        self.o.engine_idle_min = 0.01                   # 0.6 s
        tag = self.st["tasks"]["1"]["tag"]
        for _ in range(4):
            time.sleep(0.25)
            (self.rd / "runs" / tag / "stream.jsonl").write_text(str(time.time()), encoding="utf-8")
            self.o.tick(self.st)
        self.assertEqual(self.open_esc(), [])


class ScopeExcerptTest(OrchBase):
    def test_lists_only_stray_files_and_keeps_own_paths_separate(self):
        plan = (self.rd / "PLAN.md").read_text(encoding="utf-8").replace("Paths: calc.py", "Paths: src/Calc.py, Docs/Guide.md", 1)
        (self.rd / "PLAN.md").write_text(plan, encoding="utf-8")
        ex = self.o._scope_excerpt(self.st, 1, ["src/Other.cs"])
        lines = ex.splitlines()
        self.assertIn("ТОЛЬКО эти файлы", lines[0])
        self.assertEqual(lines[1], "- src/Other.cs")
        self.assertFalse(any(l.startswith("- ") and "Calc.py" in l for l in lines))  # own Paths never in the revert list
        own = next(l for l in lines if l.startswith("Твои `Paths:`"))
        self.assertIn("src/Calc.py, Docs/Guide.md", own)                              # original case, as in PLAN
        self.assertIn("не откатывай внутри них", own)
        self.assertNotIn("src/calc.py", ex)                                            # no lowercased copy


def _git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *a],
                          capture_output=True, text=True, check=True).stdout


class SnapshotCommitTest(unittest.TestCase):
    def test_snapshot_is_committed_so_the_task_sees_only_its_own_changes(self):
        with tempfile.TemporaryDirectory() as d:
            main, wt, base = Path(d) / "main", Path(d) / "wt", Path(d) / "base"
            main.mkdir()
            _git(main, "init", "-q")
            (main / "a.txt").write_text("a1\n")
            (main / "Coordinator.slnx").write_text("<Solution/>\n")
            _git(main, "add", "-A")
            _git(main, "commit", "-qm", "base")
            (main / "Coordinator.slnx").write_text("<Solution><Project Path=\"Contracts\"/></Solution>\n")  # accepted task 1
            (main / "Contracts.cs").write_text("class C {}\n")
            _git(main, "worktree", "add", "-q", "--detach", str(wt), "HEAD")
            snap = iso.snapshot(main, wt, base)
            self.assertTrue(snap.get("commit"))
            self.assertTrue(_git(wt, "log", "-1", "--format=%s").startswith(iso.SNAPSHOT_SUBJECT))
            self.assertEqual(iso.dirty_files(wt), [])                       # the coder's git status is clean
            self.assertEqual(_git(wt, "diff", "HEAD").strip(), "")
            self.assertEqual(iso.plan_merge(main, wt, base, snap)["files"], [])
            (wt / "a.txt").write_text("a2\n")                               # the task's own change
            self.assertEqual(iso.dirty_files(wt), ["a.txt"])
            plan = iso.plan_merge(main, wt, base, snap)
            self.assertEqual(plan["files"], ["a.txt"])
            iso.apply_writes(main, plan["writes"])
            self.assertEqual((main / "a.txt").read_text(), "a2\n")
            self.assertIn("Contracts", (main / "Coordinator.slnx").read_text())  # accepted work survives
            _git(main, "worktree", "remove", "--force", str(wt))


class ProcsTest(unittest.TestCase):
    def test_under_and_descendants(self):
        wt = r"G:\orch\worktrees\run-t5"
        procs = [
            {"pid": 10, "ppid": 1, "name": "pwsh.exe", "exe": r"C:\pwsh.exe", "cmd": "pwsh --workspace " + wt, "cwd": "", "ct": 100.0},
            {"pid": 11, "ppid": 10, "name": "dotnet.exe", "exe": r"C:\dotnet\dotnet.exe", "cmd": f"dotnet run --project {wt}\\src\\Fake", "cwd": "", "ct": 101.0},
            {"pid": 12, "ppid": 11, "name": "coordinator.fakeagents.exe", "exe": wt + r"\src\Fake\bin\Coordinator.FakeAgents.exe", "cmd": "x", "cwd": "", "ct": 102.0},
            {"pid": 13, "ppid": 10, "name": "old.exe", "exe": r"C:\old.exe", "cmd": "", "cwd": "", "ct": 50.0},   # reused ppid
            {"pid": 14, "ppid": 1, "name": "cursor.exe", "exe": r"C:\Cursor.exe", "cmd": "Cursor " + wt, "cwd": "", "ct": 1.0},
            {"pid": 15, "ppid": 1, "name": "dotnet.exe", "exe": r"C:\dotnet\dotnet.exe", "cmd": "dotnet MSBuild.dll /nodemode:1", "cwd": wt, "ct": 1.0},
            {"pid": 16, "ppid": 1, "name": "node.exe", "exe": r"C:\node.exe", "cmd": r"node G:\orch\worktrees\run-t50\vite.js", "cwd": "", "ct": 1.0},
        ]
        self.assertEqual(sorted(pr.descendants(10, procs)), [11, 12])
        self.assertEqual(sorted(p["pid"] for p in pr.under(wt, procs, {10})), [11, 12])


if __name__ == "__main__":
    unittest.main()
