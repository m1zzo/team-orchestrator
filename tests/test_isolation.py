"""Isolation of parallel tasks (step 17): own git worktree per task (default) or a gate barrier in a shared tree.
Real git in temp dirs, no engines, no LLM: python -m unittest tests.test_isolation"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from orch import isolation as iso  # noqa: E402
from orch.core import Orchestrator  # noqa: E402
from orch.runner import ScriptRunner  # noqa: E402
from orch.schemes import DEFAULT, merge, validate  # noqa: E402
from test_orch import PLAN, FakeRunner, finish  # noqa: E402

PARALLEL = PLAN.replace("Blocked by: 1", "Blocked by: none")


def git(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(p.stderr)
    return p.stdout


def make_repo(path: Path, autocrlf: str = "false") -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "core.autocrlf", autocrlf)
    (path / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\n# tail\n", encoding="utf-8")
    (path / "README.md").write_text("# demo\n", encoding="utf-8")
    (path / "other.py").write_text("x = 1\n", encoding="utf-8")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    return path


class GitRunner(FakeRunner):
    """FakeRunner with real `git worktree` and a record of the tree every role/gate got."""

    def __init__(self):
        super().__init__()
        self.sr = ScriptRunner(Path("."), sys.executable)
        self.trees: list[tuple[str, int, str | None]] = []
        self.gate_trees: list[tuple[int, str]] = []

    def worktree_add(self, repo, path):
        return self.sr.worktree_add(repo, path)

    def worktree_remove(self, repo, path):
        self.sr.worktree_remove(repo, path)

    def launch_role(self, rd, role, task, model=None, cli="cursor", tree=None):
        self.trees.append((role, task, str(tree) if tree else None))
        return super().launch_role(rd, role, task, model, cli)

    def gate(self, rd, task, gate_cmd, repo):
        self.gate_trees.append((task, str(repo)))
        return super().gate(rd, task, gate_cmd, repo)

    def red_check(self, rd, task, tree=None):
        return super().red_check(rd, task)

    def reviewer_prompt(self, rd, task, tree=None):
        return "REVIEWER PROMPT"


class IsoModuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _wt(self, main: Path, name="wt"):
        wt = self.base / name
        code, out = ScriptRunner(Path("."), sys.executable).worktree_add(main, wt)
        self.assertEqual(code, 0, out)
        return wt, iso.snapshot(main, wt, self.base / f"{name}.base")

    def test_snapshot_copies_uncommitted_and_untracked(self):
        main = make_repo(self.base / "main")
        (main / "other.py").write_text("x = 2  # accepted earlier, not committed\n", encoding="utf-8")
        (main / "new.txt").write_text("untracked\n", encoding="utf-8")
        (main / "README.md").unlink()
        wt, snap = self._wt(main)
        self.assertEqual((wt / "other.py").read_text(encoding="utf-8"), "x = 2  # accepted earlier, not committed\n")
        self.assertTrue((wt / "new.txt").is_file())
        self.assertFalse((wt / "README.md").exists())
        self.assertEqual(sorted(snap["copied"]), ["new.txt", "other.py"])
        self.assertEqual(snap["deleted"], ["README.md"])
        self.assertEqual(snap["head"], git(main, "rev-parse", "HEAD").strip())

    def test_merge_back_carries_only_the_task_diff(self):
        main = make_repo(self.base / "main")
        (main / "other.py").write_text("x = 2\n", encoding="utf-8")  # in the snapshot, task does not touch it
        wt, snap = self._wt(main)
        (wt / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n# tail\n", encoding="utf-8")
        (wt / "mul_test.py").write_text("assert True\n", encoding="utf-8")
        (wt / "README.md").unlink()
        # meanwhile another task was accepted into the run tree: other.py changed again, calc.py untouched
        (main / "other.py").write_text("x = 3\n", encoding="utf-8")
        res = iso.merge_back(main, wt, self.base / "wt.base", snap)
        self.assertTrue(res["ok"], res)
        self.assertEqual(sorted(res["applied"]), ["README.md", "calc.py", "mul_test.py"])
        self.assertIn("def mul", (main / "calc.py").read_text(encoding="utf-8"))
        self.assertTrue((main / "mul_test.py").is_file())
        self.assertFalse((main / "README.md").exists())
        self.assertEqual((main / "other.py").read_text(encoding="utf-8"), "x = 3\n")  # the other task's change is kept

    def test_three_way_merge_of_different_regions(self):
        main = make_repo(self.base / "main")
        wt, snap = self._wt(main)
        (wt / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\n# tail changed by task\n", encoding="utf-8")
        (main / "calc.py").write_text("def add(a, b):  # main\n    return a + b\n\n\n# tail\n", encoding="utf-8")
        res = iso.merge_back(main, wt, self.base / "wt.base", snap)
        self.assertTrue(res["ok"], res)
        text = (main / "calc.py").read_text(encoding="utf-8")
        self.assertIn("# main", text)
        self.assertIn("# tail changed by task", text)

    def test_conflict_writes_nothing(self):
        main = make_repo(self.base / "main")
        wt, snap = self._wt(main)
        (wt / "calc.py").write_text("def add(a, b):\n    return b + a\n\n\n# tail\n", encoding="utf-8")
        (wt / "README.md").write_text("# demo\nmul documented\n", encoding="utf-8")
        (main / "calc.py").write_text("def add(a, b):\n    return a+b  # main\n\n\n# tail\n", encoding="utf-8")
        res = iso.merge_back(main, wt, self.base / "wt.base", snap)
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflicts"], ["calc.py"])
        self.assertEqual((main / "README.md").read_text(encoding="utf-8"), "# demo\n")  # atomic: clean file not written either
        forced = iso.merge_back(main, wt, self.base / "wt.base", snap, force=True)  # lead resolved calc.py by hand
        self.assertTrue(forced["ok"])
        self.assertIn("mul documented", (main / "README.md").read_text(encoding="utf-8"))
        self.assertIn("# main", (main / "calc.py").read_text(encoding="utf-8"))

    def test_crlf_checkout_is_not_a_conflict(self):
        main = make_repo(self.base / "main", autocrlf="true")
        git(main, "rm", "-q", "--cached", "-r", ".")
        git(main, "reset", "-q", "--hard")  # re-checkout with CRLF
        wt, snap = self._wt(main)
        self.assertIn(b"\r\n", (wt / "calc.py").read_bytes())
        (wt / "calc.py").write_bytes((wt / "calc.py").read_bytes().replace(b"# tail", b"# tail by task"))
        (main / "calc.py").write_bytes((main / "calc.py").read_bytes().replace(b"def add(a, b):", b"def add(a, b):  # main"))
        res = iso.merge_back(main, wt, self.base / "wt.base", snap)
        self.assertTrue(res["ok"], res)
        data = (main / "calc.py").read_bytes()
        self.assertIn(b"# tail by task", data)
        self.assertIn(b"# main", data)


class IsoOrchBase(unittest.TestCase):
    git_repo = True
    cfg: dict = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.base = base
        if self.git_repo:
            self.repo = make_repo(base / "repo")
        else:
            self.repo = base / "repo"
            self.repo.mkdir()
            (self.repo / "calc.py").write_text("x\n", encoding="utf-8")
        self.rd = base / "runs" / "repo" / "repo" / "demo"  # run dir outside the tree (central runs root)
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.rd / "PLAN.md").write_text(PARALLEL, encoding="utf-8")
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = GitRunner()
        cfg = {"max_parallel": 4, "max_auto_retries": 2, "lead_idle_sec": 0, "tg_delay_sec": 0, "worktrees_dir": str(base / "wt")}
        cfg.update(self.cfg)
        self.o = Orchestrator(cfg, base / "data", self.r, notifier=None, threaded_gates=False, schemes_dir=base / "schemes")
        self.o.register(self.rd)
        self.st = self.o.find_run("demo")

    def tearDown(self):
        self.o.store.close()
        subprocess.run(["git", "-C", str(self.repo), "worktree", "prune"], capture_output=True)
        self.tmp.cleanup()

    def t(self, n):
        return self.st["tasks"][str(n)]

    def ticks(self, k=3):
        for _ in range(k):
            self.o.tick(self.st)

    def to_lead_accept(self, n):
        finish(self.rd, f"coder-x-task-{n}")
        self.ticks()
        self.assertEqual(self.t(n)["stage"], "REVIEWING")
        finish(self.rd, f"reviewer-task-{n}", report=(f"review-{n}.md", f"REVIEW: task #{n} — OK\n"))
        self.ticks()
        finish(self.rd, f"accepter-task-{n}", report=(f"accept-{n}.md", f"ACCEPT: task #{n} — PASS\n- [x] ok\n"))
        self.ticks()
        self.assertEqual(self.t(n)["stage"], "ESCALATED")
        return next(e for e in self.o.escalations("demo") if e["code"] == "E6" and e["task"] == n)


class WorktreeModeTest(IsoOrchBase):
    def test_parallel_coders_get_own_worktrees_and_gate_runs_there(self):
        res = self.o.submit_plan("demo")
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["isolation"], "worktree")
        wt1, wt2 = Path(self.t(1)["wt"]), Path(self.t(2)["wt"])
        self.assertNotEqual(wt1, wt2)
        self.assertTrue((wt1 / "calc.py").is_file() and (wt2 / "README.md").is_file())
        self.assertEqual({(r, n): tr for r, n, tr in self.r.trees}, {("coder", 1): str(wt1), ("coder", 2): str(wt2)})
        # coder 1 writes in its worktree; coder 2 is still "half-way" in its own one
        (wt1 / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n# tail\n", encoding="utf-8")
        (wt2 / "README.md").write_text("half-written <<<", encoding="utf-8")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.r.gate_trees, [(1, str(wt1))])  # no barrier needed: task 2 cannot leak into this gate
        self.assertEqual(self.t(2)["stage"], "CODING")
        self.assertNotIn("mul", (self.repo / "calc.py").read_text(encoding="utf-8"))  # run tree untouched before acceptance
        self.assertIn(("reviewer", 1, str(wt1)), self.r.trees)
        e6 = self.to_lead_accept(1) if self.t(1)["stage"] != "ESCALATED" else None
        if e6 is None:
            e6 = next(e for e in self.o.escalations("demo") if e["code"] == "E6")
        self.assertIn(str(wt1), e6["brief"])
        res = self.o.resolve(e6["id"], "accept", "ok")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.t(1)["stage"], "ACCEPTED")
        self.assertIn("def mul", (self.repo / "calc.py").read_text(encoding="utf-8"))  # merged into the run tree
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "# demo\n")  # task 2's half-work stays out
        self.assertTrue(self.t(1)["merged"])
        self.assertNotIn("wt", self.t(1))
        self.assertFalse(wt1.exists())

    def test_merge_conflict_escalates_and_accept_after_manual_fix(self):
        self.o.submit_plan("demo")
        wt1 = Path(self.t(1)["wt"])
        (wt1 / "calc.py").write_text("def add(a, b):\n    return b + a\n\n\n# tail\n", encoding="utf-8")
        e6 = self.to_lead_accept(1)
        (self.repo / "calc.py").write_text("def add(a, b):\n    return a+b  # hand edit\n\n\n# tail\n", encoding="utf-8")
        self.assertTrue(self.o.resolve(e6["id"], "accept", "ok")["ok"])
        self.assertEqual(self.t(1)["stage"], "ESCALATED")
        self.assertEqual(self.t(1)["merge_conflict"], ["calc.py"])
        e8 = next(e for e in self.o.escalations("demo") if e["code"] == "E8")
        self.assertIn("calc.py", e8["brief"])
        self.assertIn("hand edit", (self.repo / "calc.py").read_text(encoding="utf-8"))  # nothing written
        self.ticks()  # PLAN says ACCEPTED: the sync must not auto-close the conflict
        self.assertEqual(self.t(1)["stage"], "ESCALATED")
        self.assertTrue(self.o.resolve(e8["id"], "accept", "merged by hand")["ok"])
        self.assertEqual(self.t(1)["stage"], "ACCEPTED")
        self.assertNotIn("merge_conflict", self.t(1))
        self.assertFalse(wt1.exists())

    def test_dependent_task_starts_from_merged_tree(self):
        (self.rd / "PLAN.md").write_text(PLAN, encoding="utf-8")  # task 2 blocked by 1
        self.o.submit_plan("demo")
        wt1 = Path(self.t(1)["wt"])
        (wt1 / "calc.py").write_text("def mul(): pass\n", encoding="utf-8")
        e6 = self.to_lead_accept(1)
        self.assertEqual(self.t(2)["stage"], "WAIT")
        self.o.resolve(e6["id"], "accept", "ok")
        self.ticks()
        wt2 = Path(self.t(2)["wt"])
        self.assertEqual((wt2 / "calc.py").read_text(encoding="utf-8"), "def mul(): pass\n")  # snapshot has task 1

    def test_retry_keeps_the_same_worktree(self):
        self.r.gate_results[1] = [1, 0]
        self.o.submit_plan("demo")
        wt1 = self.t(1)["wt"]
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.t(1)["auto_retries"], 1)
        self.assertEqual(self.t(1)["wt"], wt1)
        self.assertEqual([tr for r, n, tr in self.r.trees if r == "coder" and n == 1], [wt1, wt1])

    def test_file_outside_task_paths_fails_and_retries_in_same_worktree(self):
        self.o.submit_plan("demo")
        wt1 = self.t(1)["wt"]
        (Path(wt1) / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
        (Path(wt1) / "other.py").write_text("x = 2\n", encoding="utf-8")  # task 1 Paths: calc.py only
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.t(1)["auto_retries"], 1)
        self.assertEqual(self.t(1)["wt"], wt1)
        self.assertIn("other.py", (self.rd / "PLAN.md").read_text(encoding="utf-8"))
        self.assertNotIn(("reviewer", 1, wt1), self.r.trees)

    def test_own_files_pass_scope(self):
        self.o.submit_plan("demo")
        wt1 = Path(self.t(1)["wt"])
        (wt1 / "calc.py").write_text("def mul(a, b):\n    return a * b\n", encoding="utf-8")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.t(1).get("auto_retries", 0), 0)
        self.assertEqual(self.t(1)["stage"], "REVIEWING")

    def _conflicting_change(self):
        wt1 = Path(self.t(1)["wt"])
        (wt1 / "calc.py").write_text("def add(a, b):\n    return b + a\n\n\n# tail\n", encoding="utf-8")
        (self.repo / "calc.py").write_text("def add(a, b):\n    return a+b  # hand edit\n\n\n# tail\n", encoding="utf-8")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        finish(self.rd, "reviewer-task-1", report=("review-1.md", "REVIEW: task #1 — OK\n"))
        self.ticks()
        finish(self.rd, "accepter-task-1", report=("accept-1.md", "ACCEPT: task #1 — PASS\n- [x] ok\n"))
        self.ticks()
        return wt1

    def test_merge_conflict_before_e6_restarts_from_fresh_tree(self):
        self.o.submit_plan("demo")
        wt1 = self._conflicting_change()
        self.assertFalse([e for e in self.o.escalations("demo") if e["code"] == "E6"])
        self.assertEqual(self.t(1)["auto_retries"], 1)
        self.assertEqual(self.t(1)["stage"], "CODING")  # relaunched in a new worktree
        self.assertIn("hand edit", (Path(self.t(1)["wt"]) / "calc.py").read_text(encoding="utf-8"))  # fresh snapshot
        kept = list((self.rd / "state" / "wt-keep").rglob("calc.py"))
        self.assertEqual(kept[0].read_text(encoding="utf-8"), "def add(a, b):\n    return b + a\n\n\n# tail\n")
        self.assertIn("calc.py", (self.rd / "PLAN.md").read_text(encoding="utf-8"))
        del wt1

    def test_merge_conflict_out_of_retries_goes_to_e6_with_warning(self):
        self.o.submit_plan("demo")
        self.t(1)["auto_retries"] = 2
        self._conflicting_change()
        e6 = next(e for e in self.o.escalations("demo") if e["code"] == "E6")
        self.assertIn("ВНИМАНИЕ", e6["brief"])
        self.assertEqual(self.t(1)["merge_risk"], ["calc.py"])

    def test_close_run_keeps_copy_and_removes_worktrees(self):
        self.o.submit_plan("demo")
        wt1 = Path(self.t(1)["wt"])
        (wt1 / "calc.py").write_text("unfinished\n", encoding="utf-8")
        finish(self.rd, "coder-x-task-1")
        finish(self.rd, "coder-x-task-2")
        self.ticks(1)
        res = self.o.close_run("demo", "stop", force=True)
        self.assertTrue(res["ok"], res)
        self.assertIn(str(wt1), res["worktrees_removed"])
        self.assertFalse(wt1.exists())
        kept = list((self.rd / "state" / "wt-keep").rglob("calc.py"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"), "unfinished\n")


class BarrierModeTest(IsoOrchBase):
    git_repo = False  # not a git repo: worktree impossible -> barrier fallback

    def test_gate_waits_for_other_writer_in_shared_tree(self):
        self.o.submit_plan("demo")
        self.assertEqual(self.t(1)["isolation"], "barrier")
        self.assertIn("git", self.t(1)["iso_fallback"])
        self.assertEqual({tr for _, _, tr in self.r.trees}, {None})
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.t(1)["stage"], "GATE_PENDING")
        self.assertIn("#2 coder", self.t(1)["wait"])
        self.assertEqual(self.r.gate_trees, [])
        brief = self.o.status("demo")["runs"][0]["tasks"][0]
        self.assertIn("пишет", brief["wait"])
        finish(self.rd, "coder-x-task-2")
        self.ticks(1)
        self.assertEqual([n for n, _ in self.r.gate_trees][:1], [1])
        self.assertNotIn("wait", self.t(1))

    def test_no_writer_starts_while_gate_runs_or_is_queued(self):
        self.o.submit_plan("demo")
        t1, t2 = self.t(1), self.t(2)
        t1.update(stage="GATING", _gate_live=True)
        t2.update(stage="READY", tag=None)
        n = len(self.r.trees)
        self.ticks(1)
        self.assertEqual(t2["stage"], "READY")
        self.assertIn("идёт gate #1", t2["wait"])
        t1.update(stage="GATE_PENDING", _gate_live=False)
        self.o.tick(self.st)  # gate 1 starts first (finish work first), coder 2 waits for it
        self.assertEqual(len([x for x in self.r.trees[n:] if x[0] == "coder"]), 0)


class BarrierSettingTest(IsoOrchBase):
    cfg = {"isolation": "barrier"}

    def test_settings_barrier_on_git_repo(self):
        self.o.submit_plan("demo")
        self.assertEqual(self.t(1)["isolation"], "barrier")
        self.assertNotIn("wt", self.t(1))
        self.assertNotIn("iso_fallback", self.t(1))

    def test_run_override_and_validation(self):
        self.assertFalse(self.o.submit_plan("demo", isolation="bogus")["ok"])
        res = self.o.submit_plan("demo", isolation="worktree")
        self.assertEqual(res["isolation"], "worktree")
        self.assertTrue(self.t(1).get("wt"))
        self.assertEqual(self.o.run_detail("demo")["run"]["isolation_mode"], "worktree")

    def test_scheme_field_validated(self):
        self.assertEqual(validate(merge(DEFAULT, {"name": "x", "isolation": "worktree"})), [])
        self.assertTrue(any("isolation" in e for e in validate(merge(DEFAULT, {"name": "x", "isolation": "both"}))))


if __name__ == "__main__":
    unittest.main()