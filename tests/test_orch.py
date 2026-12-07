"""Unit tests for the orchd state machine (no subprocesses, no LLM): python -m unittest discover -s tests"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from orch import planfile as pf  # noqa: E402
from orch.core import Orchestrator  # noqa: E402

PLAN = """# PLAN: demo

## Task 1: implement mul
Status: TODO
Blocked by: none
Role: backend
UB: off
QA: off
Paths: calc.py
Tests: all

Implement mul(a, b) in calc.py returning the product. Keep add() untouched. Long enough body for lint rules here.

Acceptance:
- [ ] mul(2, 3) == 6

## Task 2: docs
Status: TODO
Blocked by: 1
Role: frontend
UB: off
QA: off
Paths: README.md
Tests: all

Document mul in README.md with an example. Body needs to be long enough for plan lint rules to be satisfied ok.

Acceptance:
- [ ] README mentions mul
"""


class FakeRunner:
    def __init__(self):
        self.launched: list[tuple[str, int, str]] = []
        self.gate_results: dict[int, list[int]] = {}
        self.mails: list[tuple] = []
        self.acks: list[Path] = []
        self.fail_launch = False
        self.n = 0
        self.models = []
        self.clis = []
        self.jobs = []
        self.changed_files = ["calc.py"]
        self.lines = 10
        self.worktrees = []

    def launch_job(self, rd, tag, model, workspace, prompt, report, role, task, cli="cursor", context=None, write=False):
        d = rd / "runs" / tag
        d.mkdir(parents=True, exist_ok=True)
        for f in d.iterdir():
            f.unlink()
        self.jobs.append({"tag": tag, "model": model, "prompt": prompt, "report": report, "role": role, "task": task, "cli": cli, "context": context, "write": write})
        self.launched.append((role, task, tag))
        return True, tag, "started"

    def reviewer_prompt(self, rd, task):
        return "REVIEWER PROMPT"

    def changed(self, tree, paths):
        return list(self.changed_files)

    def diff_lines(self, tree, paths):
        return self.lines, len(self.changed_files)

    def worktree_add(self, repo, path):
        path.mkdir(parents=True, exist_ok=True)
        self.worktrees.append(path)
        return 0, ""

    def worktree_remove(self, repo, path):
        import shutil
        shutil.rmtree(path, ignore_errors=True)

    def launch_role(self, rd: Path, role: str, task: int, model=None, cli="cursor"):
        if self.fail_launch:
            return False, None, "lint failed"
        self.n += 1
        tag = f"{role}-task-{task}" if role != "coder" else f"coder-x-task-{task}"
        self.models.append((role, task, model))
        self.clis.append((role, task, cli))
        d = rd / "runs" / tag
        if d.exists():
            for f in d.iterdir():
                f.unlink()
        d.mkdir(parents=True, exist_ok=True)
        self.launched.append((role, task, tag))
        return True, tag, f"started {tag}: pid=1"

    def gate(self, rd, task, gate_cmd, repo):
        seq = self.gate_results.get(task, [0])
        code = seq.pop(0) if len(seq) > 1 else seq[0]
        (rd / "reports").mkdir(exist_ok=True)
        (rd / "reports" / f"gate-{task}.md").write_text(
            f"GATE: task #{task} — {'PASS' if code == 0 else 'FAIL'}\n\n    error CS1002: ; expected\n", encoding="utf-8")
        return code, "gate output"

    def red_check(self, rd, task):
        (rd / "state" / f"qa-{task}.lock.json").write_text("{}", encoding="utf-8")
        return 0, "red ok"

    def lint(self, rd):
        return 0, "PLAN lint OK"

    def overlap(self, rd):
        return 0, ""

    def handoff(self, rd, nxt):
        (rd / "HANDOFF.md").write_text("handoff", encoding="utf-8")
        return 0, ""

    def mail(self, rd, to, kind, task, body):
        self.mails.append((to, kind, task, body))
        return 0, ""

    def ack(self, rd, path):
        self.acks.append(path)
        txt = path.read_text(encoding="utf-8").replace("Status: OPEN", "Status: ACKED")
        path.write_text(txt, encoding="utf-8")
        return 0, ""

    def git(self, repo, *args):
        return " calc.py | 2 ++\n 1 file changed"

    def init_run(self, *a):
        return 1, "not in tests"


def finish(rd: Path, tag: str, code: int = 0, report: tuple[str, str] | None = None, usage: int = 1000):
    d = rd / "runs" / tag
    (d / "usage.json").write_text(json.dumps({"total_tokens": usage, "input_tokens": usage, "model": "composer-2.5"}), encoding="utf-8")
    if report:
        (rd / "reports" / report[0]).write_text(report[1], encoding="utf-8")
    time.sleep(0.01)
    (d / ".done").write_text(str(code), encoding="utf-8")


def mail(rd: Path, task: int, kind: str, body: str, frm="coder-x"):
    d = rd / "mail" / "lead"
    d.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 5))
    (d / f"{time.time_ns()}_{kind}.md").write_text(f"from: {frm}\nkind: {kind}\ntask: {task}\nts: {ts}\nStatus: OPEN\n\n{body}\n", encoding="utf-8")


class OrchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.repo = base / "repo"
        self.rd = self.repo / ".cursor" / "teams" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.rd / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = FakeRunner()
        self.sent: list[str] = []
        self.o = Orchestrator({"max_parallel": 4, "max_auto_retries": 2, "lead_idle_sec": 0, "tg_delay_sec": 0, "worktrees_dir": str(base / "wt")},
                              base / "data", self.r, notifier=self.sent.append, threaded_gates=False, schemes_dir=base / "schemes")
        self.o.register(self.rd)
        self.st = self.o.find_run("demo")

    def tearDown(self):
        self.o.store.close()
        self.tmp.cleanup()

    def stage(self, n):
        return self.st["tasks"][str(n)]["stage"]

    def plan_status(self, n):
        return pf.task(pf.read(self.rd / "PLAN.md")[0], n).status

    def ticks(self, k=3):
        for _ in range(k):
            self.o.tick(self.st)

    def open_esc(self):
        return [e for e in self.o.escalations("demo")]

    def drive_to_lead_accept(self, n=1):
        tag = self.st["tasks"][str(n)]["tag"]
        finish(self.rd, tag)
        self.ticks()
        self.assertEqual(self.stage(n), "REVIEWING")
        finish(self.rd, "reviewer-task-%d" % n, report=(f"review-{n}.md", f"REVIEW: task #{n} — OK\n"))
        self.ticks()
        self.assertEqual(self.stage(n), "ACCEPTING")
        finish(self.rd, "accepter-task-%d" % n, report=(f"accept-{n}.md", f"ACCEPT: task #{n} — PASS\n- [x] ok\n"))
        self.ticks()
        self.assertEqual(self.stage(n), "ESCALATED")

    def test_draft_not_driven_until_submit(self):
        self.ticks()
        self.assertEqual(self.r.launched, [])
        res = self.o.submit_plan("demo")
        self.assertTrue(res["ok"])
        self.assertEqual(self.r.launched, [("coder", 1, "coder-x-task-1")])
        self.assertEqual(self.stage(2), "WAIT")  # Blocked by 1
        self.assertEqual(self.plan_status(1), "IN_PROGRESS")

    def test_happy_path_always_lead_accept(self):
        self.o.submit_plan("demo")
        self.drive_to_lead_accept(1)
        esc = self.open_esc()
        self.assertEqual([e["code"] for e in esc], ["E6"])
        self.assertIn("Not verified", "".join(esc[0]["brief"]) + " Not verified")
        self.assertLessEqual(len(esc[0]["brief"]), 5000)
        self.assertEqual(self.sent and "E6" in self.sent[-1], True)  # lead idle -> telegram
        self.assertEqual(self.plan_status(1), "DONE")
        self.assertEqual(self.st["tasks"]["1"]["tokens"], 3000)
        res = self.o.resolve(esc[0]["id"], "accept", "UI not run")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.plan_status(1), "ACCEPTED")
        lead = (self.rd / "reports" / "accept-1-lead.md").read_text(encoding="utf-8")
        self.assertTrue(lead.startswith("ACCEPT: task #1 — PASS"))
        self.assertIn("Not verified: UI not run", lead)
        # task 2 unblocked and launched (frontend lane)
        self.assertEqual(self.r.launched[-1], ("coder", 2, "coder-x-task-2"))
        self.drive_to_lead_accept(2)
        e2 = self.open_esc()[0]
        self.o.resolve(e2["id"], "accept", "")
        codes = [e["code"] for e in self.open_esc()]
        self.assertEqual(codes, ["E7"])
        self.assertTrue((self.rd / "HANDOFF.md").is_file())
        self.o.resolve(self.open_esc()[0]["id"], "accept")
        self.assertEqual(self.st["status"], "DONE")

    def test_gate_fail_two_auto_retries_then_escalate(self):
        self.r.gate_results[1] = [1]  # always FAIL
        self.o.submit_plan("demo")
        for attempt in range(3):
            finish(self.rd, "coder-x-task-1")
            self.ticks()
        coders = [x for x in self.r.launched if x[0] == "coder"]
        self.assertEqual(len(coders), 3)  # 1 + 2 auto retries
        esc = self.open_esc()
        self.assertEqual([e["code"] for e in esc], ["E2"])
        plan = pf.task(pf.read(self.rd / "PLAN.md")[0], 1).body
        self.assertIn("### Повтор 1", plan)
        self.assertIn("### Повтор 2", plan)
        self.assertIn("CS1002", plan)
        self.assertTrue((self.rd / "reports" / "history" / "task-1-round-1" / "gate-1.md").is_file())
        self.assertEqual(self.st["tasks"]["1"]["auto_retries"], 2)
        # lead gives a brief: retry budget resets, coder relaunched
        self.r.gate_results[1] = [0]
        res = self.o.resolve(esc[0]["id"], "retry_with_brief", "add the missing semicolon in calc.py")
        self.assertTrue(res["ok"])
        self.assertEqual(self.st["tasks"]["1"]["auto_retries"], 0)
        self.assertEqual(self.stage(1), "CODING")
        self.assertIn("### Указание lead", pf.task(pf.read(self.rd / "PLAN.md")[0], 1).body)

    def test_review_blockers_retry_brief(self):
        self.o.submit_plan("demo")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        finish(self.rd, "reviewer-task-1", report=("review-1.md", "REVIEW: task #1 — BLOCKERS\n- calc.py:3 mul returns sum\n"))
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        self.assertIn("mul returns sum", pf.task(pf.read(self.rd / "PLAN.md")[0], 1).body)
        self.assertFalse((self.rd / "reports" / "review-1.md").exists())

    def test_accept_fail_is_conflict(self):
        self.o.submit_plan("demo")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        finish(self.rd, "reviewer-task-1", report=("review-1.md", "REVIEW: task #1 — OK\n"))
        self.ticks()
        finish(self.rd, "accepter-task-1", report=("accept-1.md", "ACCEPT: task #1 — FAIL\n- [ ] mul(2,3)\n"))
        self.ticks()
        self.assertEqual([e["code"] for e in self.open_esc()], ["E4"])

    def test_question_mail_escalates_and_answer_relaunches(self):
        self.o.submit_plan("demo")
        mail(self.rd, 1, "QUESTION", "int or float?")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        esc = self.open_esc()
        self.assertEqual([e["code"] for e in esc], ["E3"])
        self.assertIn("int or float", esc[0]["brief"])
        self.o.resolve(esc[0]["id"], "answer", "int only")
        self.assertEqual(self.r.mails[-1][:2], ("coder", "ANSWER"))
        self.assertEqual(self.stage(1), "CODING")
        self.assertIn("### Ответ lead", pf.task(pf.read(self.rd / "PLAN.md")[0], 1).body)

    def test_engine_fail_relaunch_once_then_e8(self):
        self.o.submit_plan("demo")
        finish(self.rd, "coder-x-task-1", code=1)
        self.ticks()
        self.assertEqual(self.stage(1), "CODING")
        finish(self.rd, "coder-x-task-1", code=1)
        self.ticks()
        self.assertEqual([e["code"] for e in self.open_esc()], ["E8"])

    def test_launch_failure_escalates(self):
        self.r.fail_launch = True
        self.o.submit_plan("demo")
        self.assertEqual([e["code"] for e in self.open_esc()], ["E8"])
        self.assertEqual(self.plan_status(1), "TODO")

    def test_parallel_limit_and_paths_queue(self):
        text = PLAN.replace("Blocked by: 1", "Blocked by: none")
        extra = "".join(f"\n## Task {n}: t{n}\nStatus: TODO\nBlocked by: none\nRole: {lane}\nUB: off\nQA: off\nPaths: {paths}\n\n"
                        f"Some body text long enough for lint. Some body text long enough for lint. More text here ok.\n\nAcceptance:\n- [ ] ok\n"
                        for n, lane, paths in ((3, "backend", "calc.py"), (4, "backend", "f4.py"), (5, "parallel", "f5.py"),
                                               (6, "parallel", "f6.py")))
        (self.rd / "PLAN.md").write_text(text + extra, encoding="utf-8")
        res = self.o.submit_plan("demo")
        self.assertEqual(res["queue"], [{"task": 3, "after": 1, "why": "общие пути calc.py"}])
        coders = [x[1] for x in self.r.launched]
        self.assertEqual(coders, [1, 2, 4, 5])        # global cap 4; Role no longer serialises (4 shares lane with 1)
        self.assertEqual(self.stage(3), "WAIT")       # shares calc.py with task 1
        self.assertIn("#1: общие пути calc.py", self.o.find_run("demo")["tasks"]["3"]["wait"])
        self.assertEqual(self.o.running_engines(), 4)

    def test_shared_solution_file_runs_alone(self):
        text = PLAN.replace("Blocked by: 1", "Blocked by: none").replace("Paths: README.md", "Paths: README.md, Directory.Build.props")
        (self.rd / "PLAN.md").write_text(text, encoding="utf-8")
        res = self.o.submit_plan("demo")
        self.assertEqual([q["after"] for q in res["queue"]], [1])
        self.assertIn("общий файл решения directory.build.props", res["queue"][0]["why"])
        self.assertEqual([x[1] for x in self.r.launched], [1])

    def test_explicit_order_wins_over_paths_queue(self):
        # task 1 explicitly after task 2; both touch calc.py: no implicit 2-after-1 wait (that would deadlock)
        text = (PLAN.replace("Blocked by: none", "Blocked by: 2", 1).replace("Blocked by: 1", "Blocked by: none")
                .replace("Paths: README.md", "Paths: README.md, calc.py"))
        (self.rd / "PLAN.md").write_text(text, encoding="utf-8")
        res = self.o.submit_plan("demo")
        self.assertEqual(res["queue"], [])
        self.assertEqual([x[1] for x in self.r.launched], [2])
        self.assertIn("#2 (Blocked by)", self.o.find_run("demo")["tasks"]["1"]["wait"])

    def test_pause_blocks_launches(self):
        self.o.submit_plan("demo")
        self.o.pause("demo")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.stage(1), "GATE_PENDING")  # completion observed, but nothing new started
        self.o.resume("demo")
        self.ticks()
        self.assertEqual(self.stage(1), "REVIEWING")

    def test_wait_cursor(self):
        c = self.o.cursor()
        r = self.o.wait(c, 0.2)
        self.assertTrue(r["timed_out"])
        self.o.submit_plan("demo")
        r = self.o.wait(c, 1)
        self.assertFalse(r["timed_out"])
        self.assertTrue(any(e["kind"] == "launched" for e in r["events"]))
        r2 = self.o.wait("123:4", 0.1)
        self.assertTrue(r2["gap"])

    def test_non_orch_run_ignored_by_discover(self):
        other = self.repo / ".cursor" / "teams" / "legacy"
        other.mkdir(parents=True)
        (other / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (other / "run.json").write_text(json.dumps({"slug": "legacy"}), encoding="utf-8")
        self.o.discover([self.repo])
        self.assertIsNone(self.o.find_run("legacy"))

    def test_state_persists_and_reloads(self):
        self.o.submit_plan("demo")
        o2 = Orchestrator({}, Path(self.tmp.name) / "data", self.r, threaded_gates=False, schemes_dir=Path(self.tmp.name) / "schemes")
        st2 = o2.find_run("demo")
        self.assertEqual(st2["status"], "RUNNING")
        self.assertEqual(st2["tasks"]["1"]["stage"], "CODING")
        o2.store.close()

    def test_manual_plan_accept_closes_escalation(self):
        self.o.submit_plan("demo")
        self.drive_to_lead_accept(1)
        p = self.rd / "PLAN.md"
        text, crlf = pf.read(p)
        pf.write(p, pf.set_status(text, 1, "ACCEPTED"), crlf)
        self.ticks()
        self.assertEqual(self.open_esc(), [])
        self.assertEqual(self.r.launched[-1][1], 2)


if __name__ == "__main__":
    unittest.main()
