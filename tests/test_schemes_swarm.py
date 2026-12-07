"""Schemes + swarm (multi-review, best-of-N, scouts) on the orchd state machine, fake runner (no LLM)."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from orch import planfile as pf  # noqa: E402
from orch.core import Orchestrator  # noqa: E402
from orch.schemes import SchemeStore, validate, merge, DEFAULT  # noqa: E402
from test_orch import PLAN, FakeRunner, finish, mail  # noqa: E402


class Base(unittest.TestCase):
    scheme = "standard"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        b = Path(self.tmp.name)
        self.repo = b / "repo"
        self.rd = self.repo / ".cursor" / "teams" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.repo / "calc.py").write_text("old\n", encoding="utf-8")
        (self.rd / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = FakeRunner()
        self.o = Orchestrator({"lead_idle_sec": 0, "worktrees_dir": str(b / "wt")}, b / "data", self.r, threaded_gates=False,
                              schemes_dir=b / "schemes", cost_fn=lambda m, i, cw, cr, o: (i * 0.5 + cr * 0.2 + o * 2.5) / 1e6)
        self.o.register(self.rd)
        self.st = self.o.find_run("demo")

    def tearDown(self):
        self.o.store.close()
        self.tmp.cleanup()

    def ticks(self, k=3):
        for _ in range(k):
            self.o.tick(self.st)

    def stage(self, n=1):
        return self.st["tasks"][str(n)]["stage"]

    def esc(self):
        return [e["code"] for e in self.o.escalations("demo")]

    def to_review(self):
        self.o.submit_plan("demo", scheme=self.scheme)
        finish(self.rd, "coder-x-task-1")
        self.ticks()


class LightTest(Base):
    scheme = "light"

    def test_light_models_and_flow(self):
        self.to_review()
        self.assertEqual(self.stage(), "REVIEWING")
        self.assertIn(("reviewer", 1, "composer-2.5"), self.r.models)
        finish(self.rd, "reviewer-task-1", report=("review-1.md", "REVIEW: task #1 — OK\n"))
        self.ticks()
        self.assertIn(("accepter", 1, "composer-2.5"), self.r.models)
        finish(self.rd, "accepter-task-1", report=("accept-1.md", "ACCEPT: task #1 — PASS\n"))
        self.ticks()
        self.assertEqual(self.esc(), ["E6"])
        self.assertEqual(self.st["tasks"]["1"]["scheme_used"], "light")


class HeavyTest(Base):
    scheme = "heavy"

    def finish_reviews(self, verdicts):
        finish(self.rd, "reviewer-task-1", report=("review-1.md", f"REVIEW: task #1 — {verdicts[0]}\n- a.cs:1 x\n"))
        for focus, v in zip(("tests", "scope"), verdicts[1:]):
            finish(self.rd, f"swarm-review-{focus}-task-1", report=(f"review-1-{focus}.md", f"REVIEW: task #1 — {v}\n- b.cs:2 y\n"))
        self.ticks()

    def test_three_reviewers_all_ok(self):
        self.to_review()
        self.assertEqual(self.stage(), "REVIEWING")
        self.assertEqual([j["tag"] for j in self.r.jobs], ["swarm-review-tests-task-1", "swarm-review-scope-task-1"])
        self.assertIn("FOCUS: tests", self.r.jobs[0]["prompt"])
        self.assertEqual(self.r.jobs[0]["model"], "grok-4.7-medium")  # @smart
        self.finish_reviews(["OK", "OK", "OK"])
        self.assertEqual(self.stage(), "ACCEPTING")
        self.assertEqual(self.st["tasks"]["1"]["tokens"], 4000)  # coder + 3 reviewers

    def test_split_verdict_is_e4_and_counts_extra_catch(self):
        self.to_review()
        self.finish_reviews(["OK", "BLOCKERS", "OK"])
        self.assertEqual(self.esc(), ["E4"])
        self.assertEqual(self.st["tasks"]["1"]["extra_catches"], 1)
        st = self.o.scheme_stats()["heavy"]
        self.assertEqual(st["extra_catches"], 1)
        self.assertEqual(st["extra_reviewer_runs"], 2)
        self.assertGreater(st["cost"], 0)

    def test_all_blockers_retry_then_bestof_winner(self):
        self.to_review()
        self.finish_reviews(["BLOCKERS", "BLOCKERS", "BLOCKERS"])
        # first retry of heavy = best-of-2 in separate worktrees
        self.assertIn(self.stage(), ("BESTOF_CODING",))
        bo = self.st["tasks"]["1"]["bestof"]
        self.assertEqual(len(bo["cands"]), 2)
        for c in bo["cands"]:
            meta = json.loads((Path(c["mirror"]) / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["driver"], "orch-bestof")
            self.assertEqual(meta["repo"], c["wt"])
            self.assertIn("### Повтор 1", (Path(c["mirror"]) / "PLAN.md").read_text(encoding="utf-8"))
        self.assertIsNone(self.o.find_run("orch-bestof"))
        self.r.gate_results[1] = [1, 0, 0]   # cand1 FAIL, cand2 PASS, main re-gate PASS
        (Path(bo["cands"][1]["wt"]) / "calc.py").write_text("WINNER\n", encoding="utf-8")
        for c in bo["cands"]:
            finish(Path(c["mirror"]), c["tag"])
        self.ticks(4)
        self.assertEqual((self.repo / "calc.py").read_text(encoding="utf-8"), "WINNER\n")
        self.assertEqual(self.st["tasks"]["1"]["bestof_history"][0]["winner"], 2)
        self.assertFalse(Path(bo["base"]).exists())
        self.assertEqual(self.stage(), "REVIEWING")   # main gate passed again -> new review round
        self.assertEqual(self.st["tasks"]["1"]["coder_runs"], 3)

    def test_bestof_all_fail_counts_as_round_then_escalates(self):
        self.r.gate_results[1] = [1]
        self.o.submit_plan("demo", scheme="heavy")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.stage(), "BESTOF_CODING")
        for c in self.st["tasks"]["1"]["bestof"]["cands"]:
            finish(Path(c["mirror"]), c["tag"])
        self.ticks()
        self.assertEqual(self.stage(), "CODING")          # retry 2 = normal coder
        self.assertEqual(self.st["tasks"]["1"]["auto_retries"], 2)
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.esc(), ["E2"])               # same number of failed rounds as without best-of

    def test_bestof_skipped_when_spec_unclear(self):
        self.to_review()
        finish(self.rd, "reviewer-task-1", report=("review-1.md", "REVIEW: task #1 — BLOCKERS\n- Acceptance is unclear: int or float?\n"))
        for f in ("tests", "scope"):
            finish(self.rd, f"swarm-review-{f}-task-1", report=(f"review-1-{f}.md", "REVIEW: task #1 — BLOCKERS\n- unclear spec\n"))
        self.ticks()
        self.assertEqual(self.stage(), "CODING")


class SpikeAutoTest(Base):
    def test_spike_no_review_no_accepter_no_retries(self):
        self.o.submit_plan("demo", scheme="spike")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.esc(), ["E6"])   # lead acceptance stays ALWAYS
        self.assertFalse(any(x[0] == "reviewer" for x in self.r.launched))

    def test_spike_gate_fail_escalates_immediately(self):
        self.r.gate_results[1] = [1]
        self.o.submit_plan("demo", scheme="spike")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.esc(), ["E2"])

    def test_auto_risk_reviewer_count(self):
        self.o.submit_plan("demo", scheme="auto")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(len(self.r.jobs), 0)                      # low risk -> 1 reviewer
        self.assertEqual(self.st["tasks"]["1"]["risk"]["score"], 0)

    def test_auto_risk_high(self):
        self.r.changed_files = ["Data.Repo/Migrations/001.sql"] + [f"f{i}.cs" for i in range(9)]
        self.r.lines = 900
        mail(self.rd, 1, "SENSITIVE", "touches DB")
        self.o.submit_plan("demo", scheme="auto")
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertEqual(self.st["tasks"]["1"]["risk"]["score"], 3)  # +2 DB, +1 diff
        self.assertEqual(len(self.r.jobs), 1)                       # 2 reviewers

    def test_plan_scheme_field_and_set_scheme(self):
        p = self.rd / "PLAN.md"
        text, crlf = pf.read(p)
        pf.write(p, text.replace("Status: TODO\nBlocked by: none\nRole: backend", "Status: TODO\nScheme: light\nBlocked by: none\nRole: backend"), crlf)
        r = self.o.submit_plan("demo")
        self.assertEqual(r["per_task"][0]["scheme"], "light")
        self.assertEqual(r["per_task"][1]["scheme"], "standard")
        self.assertTrue(self.o.set_scheme("demo", "heavy", task=2)["ok"])
        self.assertEqual(self.o.scheme_name(self.st, 2, pf.task(pf.read(p)[0], 2)), "heavy")
        self.assertFalse(self.o.set_scheme("demo", "nope")["ok"])

    def test_scheme_qa_off_overrides_plan(self):
        p = self.rd / "PLAN.md"
        text, crlf = pf.read(p)
        pf.write(p, text.replace("QA: off", "QA: on", 1), crlf)
        self.o.submit_plan("demo", scheme="spike")
        self.assertIn("QA: off", pf.task(pf.read(p)[0], 1).body)
        self.assertEqual(self.stage(), "CODING")


class ScoutTest(Base):
    def new_run(self, slug="feat", scheme="auto", goal="change Service and WpfApp and Data.Repo DB schema"):
        for d in ("Service", "WpfApp", "Data.Repo"):
            (self.repo / d).mkdir(exist_ok=True)
        rd2 = self.repo / ".cursor" / "teams" / slug

        def init_run(repo, name, title, goal, worktree, base):
            for sub in ("reports", "runs", "state", "mail"):
                (rd2 / sub).mkdir(parents=True, exist_ok=True)
            (rd2 / "PLAN.md").write_text("# PLAN\n", encoding="utf-8")
            (rd2 / "run.json").write_text(json.dumps({"slug": slug, "repo": str(self.repo)}), encoding="utf-8")
            return 0, f"RUN_DIR\n{rd2}\n"
        self.r.init_run = init_run
        res = self.o.start_run(str(self.repo), slug, goal=goal, scheme=scheme)
        self.assertTrue(res["ok"], res)
        return rd2, res

    def test_start_run_does_not_scout_hint_only(self):
        rd2, res = self.new_run()
        st = self.o.find_run("feat")
        self.assertEqual(self.r.jobs, [])                       # no automatic scouts
        self.assertEqual(st["status"], "DRAFT")
        self.assertEqual(sorted(res["scout_hint"]["areas"]), ["Data.Repo", "Service", "WpfApp"])
        e = self.o.escalations("feat")
        self.assertEqual([x["code"] for x in e], ["E1"])
        self.assertIn("scout(run, areas=", e[0]["brief"])
        self.assertIn("Рекомендация orchd", e[0]["brief"])

    def test_lead_scout_parallel_then_e9_brief(self):
        rd2, _ = self.new_run(scheme="heavy")
        res = self.o.scout("feat", [{"name": "Service API", "paths": ["Service/"], "questions": ["где валидация?"]},
                                    {"name": "wpf", "paths": ["WpfApp/"]}], cli="ollama", model="qwen3:4b")
        self.assertTrue(res["ok"], res)
        self.assertEqual([j["cli"] for j in self.r.jobs], ["ollama", "ollama"])
        self.assertEqual(self.r.jobs[0]["context"], ["Service/"])
        self.assertIn("где валидация?", self.r.jobs[0]["prompt"])
        self.assertIn("Service/", self.r.jobs[0]["prompt"])
        st = self.o.find_run("feat")
        self.assertEqual(self.o.running_engines(), 2)
        self.assertFalse(self.o.submit_plan("feat")["ok"])                       # still scouting
        self.assertFalse(self.o.scout("feat", [{"name": "x"}])["ok"])             # one batch at a time
        tags = [x["tag"] for x in st["scout_batches"][0]["areas"]]
        finish(rd2, tags[0], report=("scout-service-api.md", "SCOUT: Service API\n## Entry points\n- Service/Main.cs\n"))
        self.o.tick(st)
        self.assertEqual([x["code"] for x in self.o.escalations("feat")], ["E1"])  # waits for all scouts
        finish(rd2, tags[1], report=("scout-wpf.md", "SCOUT: wpf\n## Entry points\n- WpfApp/App.xaml\n"))
        self.o.tick(st)
        e9 = [x for x in self.o.escalations("feat") if x["code"] == "E9"]
        self.assertEqual(len(e9), 1)
        self.assertIn("Service/Main.cs", e9[0]["brief"])
        self.assertIn("scout-wpf.md", e9[0]["brief"])
        self.assertEqual(st["scout_batches"][0]["status"], "done")
        self.assertTrue(any(ev["kind"] == "scouts_done" for ev in self.o.events))
        # submit_plan closes E1 and E9
        (rd2 / "PLAN.md").write_text(PLAN, encoding="utf-8")
        self.assertTrue(self.o.submit_plan("feat")["ok"])
        self.assertEqual([x["code"] for x in self.o.escalations("feat")], [])

    def test_scout_limits_and_scheme_defaults(self):
        self.new_run(slug="f3", scheme="spike")   # spike: scout.max 3, cursor/composer-2.5
        self.assertFalse(self.o.scout("f3", [{"name": f"a{i}"} for i in range(4)])["ok"])
        self.assertFalse(self.o.scout("f3", [])["ok"])
        res = self.o.scout("f3", [{"name": "Service"}])
        self.assertTrue(res["ok"], res)
        self.assertEqual((res["cli"], res["model"]), ("cursor", "composer-2.5"))


class EngineSchemeTest(Base):
    def test_stage_cli_routes_launches(self):
        s = self.o.schemes.get("light")
        s["coder"] = {"cli": "claude", "model": "sonnet"}
        s["review"]["reviewers"] = [{"focus": "general", "cli": "ollama", "model": "qwen3:4b"}]
        self.assertTrue(self.o.schemes.save(s)["ok"])
        self.o.submit_plan("demo", scheme="light")
        self.assertIn(("coder", 1, "claude"), self.r.clis)
        self.assertIn(("coder", 1, "sonnet"), self.r.models)
        finish(self.rd, "coder-x-task-1")
        self.ticks()
        self.assertIn(("reviewer", 1, "ollama"), self.r.clis)

    def test_validate_cli(self):
        bad = merge(DEFAULT, {"name": "x", "coder": {"cli": "ollama", "model": "qwen3:4b"}})
        self.assertTrue(any("не умеет править" in e for e in validate(bad)))
        bad = merge(DEFAULT, {"name": "x", "accepter": {"enabled": True, "cli": "nope"}})
        self.assertTrue(any("accepter.cli" in e for e in validate(bad)))
        ok = merge(DEFAULT, {"name": "x", "accepter": {"enabled": True, "cli": "ollama", "model": "qwen3:4b"}})
        self.assertEqual(validate(ok), [])


class StoreTest(unittest.TestCase):
    def test_presets_validate_and_versioning(self):
        with tempfile.TemporaryDirectory() as d:
            s = SchemeStore(Path(d))
            self.assertEqual(sorted(s.names()), ["auto", "heavy", "light", "spike", "standard"])
            self.assertTrue(all(not x["errors"] for x in s.list()))
            bad = merge(DEFAULT, {"name": "x", "lead_accept": "never"})
            self.assertTrue(any("lead_accept" in e for e in validate(bad)))
            r = s.save(merge(s.get("light"), {"name": "light", "auto_retries": 1}), expect_version=1)
            self.assertTrue(r["ok"], r)
            self.assertEqual(s.get("light")["version"], 2)
            self.assertTrue(Path(r["backup"]).is_file())
            self.assertFalse(s.save(merge(s.get("light"), {"name": "light"}), expect_version=1)["ok"])  # stale edit
            r = s.delete("light")
            self.assertTrue(r["ok"] and Path(r["backup"]).is_file())
            self.assertNotIn("light", s.names())
            SchemeStore(Path(d))  # presets re-shipped only when missing
            self.assertIn("light", s.names())


if __name__ == "__main__":
    unittest.main()
