"""Persistent event feed / escalation log (orch.db) and the CLI engine registry + adapters (no real CLIs, no tokens)."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from orch import engines as E  # noqa: E402
from orch import engine_job as J  # noqa: E402
from orch.core import Orchestrator  # noqa: E402
from orch.schemes import DEFAULT, merge, check  # noqa: E402
from orch.store import EventStore, MIGRATIONS  # noqa: E402
from test_orch import PLAN, FakeRunner, finish  # noqa: E402


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        b = Path(self.tmp.name)
        self.b = b
        self.repo = b / "repo"
        self.rd = self.repo / ".cursor" / "teams" / "demo"
        for sub in ("reports", "runs", "state", "mail"):
            (self.rd / sub).mkdir(parents=True)
        (self.rd / "PLAN.md").write_text(PLAN, encoding="utf-8")
        (self.rd / "run.json").write_text(json.dumps({"slug": "demo", "repo": str(self.repo), "driver": "orch"}), encoding="utf-8")
        self.r = FakeRunner()
        self.objs = []

    def tearDown(self):
        for o in self.objs:
            o.store.close()
        self.tmp.cleanup()

    def orch(self, **cfg):
        o = Orchestrator({"lead_idle_sec": 0, **cfg}, self.b / "data", self.r, threaded_gates=False, schemes_dir=self.b / "schemes")
        self.objs.append(o)
        return o

    def test_feed_survives_restart_and_cursor_resumes(self):
        o = self.orch()
        o.register(self.rd)
        cur0 = o.cursor()
        o.submit_plan("demo")                 # emits plan_submitted + launched
        n_before = o.seq
        self.assertGreaterEqual(n_before, 2)
        o.store.close()
        self.objs.remove(o)

        o2 = self.orch()                      # "restart": new process state, same orch.db
        self.assertEqual(o2.gen, o.gen)
        self.assertEqual(o2.seq, n_before)
        w = o2.wait(cur0, 0)                  # cursor from before the restart: no gap, all events delivered
        self.assertFalse(w["gap"])
        self.assertEqual([e["seq"] for e in w["events"]], list(range(int(cur0.split(":")[1]) + 1, n_before + 1)))
        st = o2.find_run("demo")
        finish(self.rd, "coder-x-task-1")
        o2.tick(st)
        self.assertGreater(o2.seq, n_before)  # numbering continues
        mid = f"{o2.gen}:{n_before}"
        w = o2.wait(mid, 0)
        self.assertTrue(all(e["seq"] > n_before for e in w["events"]) and w["events"])
        self.assertTrue(o2.wait(f"{o2.gen}:{o2.seq + 50}", 0)["gap"])   # cursor from the future (db reset) -> gap
        self.assertTrue(o2.wait("123:1", 0)["gap"])                       # other generation -> gap
        # older than the in-memory tail -> read from the DB
        o2.events = o2.events[-1:]
        self.assertEqual(len(o2.events_since(int(cur0.split(":")[1]))), o2.seq - int(cur0.split(":")[1]))

    def test_escalation_log_and_decisions_persist(self):
        o = self.orch()
        o.register(self.rd)
        o.submit_plan("demo")
        st = o.find_run("demo")
        eid = o.escalate(st, 1, "E3", "вопрос роли")
        self.assertEqual(o.store.history(resolved_only=False)[0]["status"], "open")
        self.assertTrue(o.resolve(eid, "block")["ok"])
        h = o.store.history()
        self.assertEqual((h[0]["id"], h[0]["decision"], h[0]["status"]), (eid, "block", "resolved"))
        o.store.close()
        self.objs.remove(o)
        o2 = self.orch()
        self.assertEqual(o2.store.history()[0]["id"], eid)

    def test_migrations_idempotent_and_retention(self):
        p = self.b / "x.db"
        s = EventStore(p, retention_days=1)
        self.assertEqual(s.stats()["schema"], len(MIGRATIONS))
        s.append({"ts": "2000-01-01T00:00:00Z", "kind": "old", "text": "x"})
        s.append({"ts": "2000-01-02T00:00:00Z", "kind": "old2", "text": "x"})
        s.append({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "kind": "new", "text": "y"})
        self.assertEqual(s.prune(), 2)
        self.assertEqual([e["kind"] for e in s.recent()], ["new"])
        gen = s.gen
        s.close()
        s2 = EventStore(p, retention_days=0)
        self.assertEqual((s2.gen, s2.last_seq(), s2.migrate()), (gen, 3, len(MIGRATIONS)))
        self.assertEqual(s2.prune(), 0)
        s2.close()


class FakeAdapter(E.Adapter):
    id, label, usage = "fake", "Fake CLI", "exact"

    def locate(self, hint):
        return sys.executable

    def version(self, path):
        return "fake 1.0"

    def models(self, path):
        return [{"id": "m1", "label": ""}, {"id": "m2", "label": ""}], "test", ""

    def command(self, path, model, prompt, workspace, write):
        return [path, "-c", "import json;print(json.dumps({'text':'SCOUT: a\\nok','in':7,'out':3}))"]

    def parse(self, stdout, stderr):
        d = json.loads(stdout)
        return d["text"] + "\n", E.usage_doc(d["in"], d["out"], source="fake"), {"success": True}


class RegistryTest(unittest.TestCase):
    def test_discovery_cache_defaults_and_checks(self):
        with tempfile.TemporaryDirectory() as d:
            ej = Path(d) / "engines.json"
            ej.write_text(json.dumps({"roles": {"reviewer": {"engine": "cursor", "model": "grok-x"}}}), encoding="utf-8")
            ads = {"fake": FakeAdapter(), "cursor": E.CursorAdapter(), "ollama": E.OllamaAdapter()}
            ads["cursor"].locate = lambda h: None
            ads["ollama"].locate = lambda h: None
            r = E.Registry(Path(d), adapters=ads, seed_from=ej)
            self.assertEqual(r.default_model("cursor", "reviewer"), "grok-4.7-medium")  # tiers, engines.json ignored
            self.assertEqual(r.default_model("cursor", "coder"), "composer-2.5")
            self.assertEqual(r.default_model("cursor", "qa"), "grok-4.7-medium")
            data = r.refresh()
            fake = next(e for e in data["engines"] if e["id"] == "fake")
            self.assertTrue(fake["found"])
            self.assertEqual([m["id"] for m in fake["models"]], ["m1", "m2"])
            self.assertTrue(json.loads((Path(d) / "engine_registry.json").read_text(encoding="utf-8"))["ts"])
            r2 = E.Registry(Path(d), adapters=ads)                            # cache reload
            self.assertEqual(r2.engine("fake")["version"], "fake 1.0")
            self.assertEqual(r2.default_model("fake", "coder"), "m1")          # no default -> first model
            r2.set_defaults("fake", {"*": "m2"})
            self.assertEqual(r2.resolve({"cli": "fake"}, "coder"), ("fake", "m2"))
            self.assertEqual(r2.check_stage("coder", {"cli": "fake", "model": "m2"}, "coder"), [])
            self.assertTrue(any("нет в списке" in w for w in r2.check_stage("coder", {"cli": "fake", "model": "zz"}, "coder")))
            self.assertTrue(any("не найден" in w for w in r2.check_stage("coder", {"cli": "cursor"}, "coder")))
            self.assertTrue(any("не умеет править" in w for w in r2.check_stage("coder", {"cli": "ollama", "model": "x"}, "coder")))
            sch = merge(DEFAULT, {"name": "s", "coder": {"cli": "fake", "model": "zz"}})
            self.assertTrue(any(w.startswith("coder:") for w in check(sch, r2)))

    def test_engine_job_execute_with_adapter(self):
        E.ADAPTERS["fake"] = FakeAdapter()
        try:
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "runs" / "scout-a"
                out.mkdir(parents=True)
                pf = out / "prompt.md"
                pf.write_text("x" * 6000, encoding="utf-8")  # long prompt -> passed by file reference
                code, text, usage, meta, att = J.execute("fake", sys.executable, "m1", d, pf.read_text(), pf, False, out)
                self.assertEqual((code, att), (0, 1))
                self.assertIn("SCOUT: a", text)
                J.write_usage(out, "fake", "m1", "scout", "-", "t0", code, usage, meta, att)
                u = json.loads((out / "usage.json").read_text(encoding="utf-8"))
                self.assertEqual((u["total_tokens"], u["usage_known"], u["engine"]), (10, True, "fake"))
        finally:
            E.ADAPTERS.pop("fake", None)


class ParserTest(unittest.TestCase):
    def test_cursor_stream(self):
        raw = b"\n".join(json.dumps(x).encode() for x in [
            {"type": "system", "subtype": "init", "session_id": "s1"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "thinking..."}]}},
            {"type": "tool_call", "subtype": "started"},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "REVIEW: OK"}]}},
            {"type": "result", "subtype": "success", "usage": {"inputTokens": 100, "outputTokens": 5, "cacheReadTokens": 50}}])
        text, u, meta = E.CursorAdapter().parse(raw, b"")
        self.assertEqual(text.strip(), "REVIEW: OK")
        self.assertEqual((u["input_tokens"], u["cache_read_tokens"], u["usage_known"], meta["session_id"]), (100, 50, True, "s1"))

    def test_claude_json(self):
        raw = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ACCEPT: PASS", "session_id": "c1",
                          "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 300,
                                                            "cache_creation_input_tokens": 40}}).encode()
        text, u, meta = E.ClaudeAdapter().parse(raw, b"")
        self.assertEqual((text.strip(), u["cache_write_tokens"], u["cost_usd"], meta["success"]), ("ACCEPT: PASS", 40, 0.01, True))

    def test_aider_opencode_misc(self):
        t, u, _ = E.AiderAdapter().parse(b"...\nTokens: 2.1k sent, 345 received. Cost: $0.01\n", b"")
        self.assertEqual((u["input_tokens"], u["output_tokens"], u["usage_known"]), (2100, 345, True))
        _, u, _ = E.AiderAdapter().parse(b"no usage here", b"")
        self.assertFalse(u["usage_known"])
        oc = b"\n".join(json.dumps(x).encode() for x in [
            {"type": "text", "part": {"type": "text", "text": "SCOUT: x"}},
            {"type": "step_finish", "part": {"type": "step-finish", "cost": 0, "tokens": {"input": 11, "output": 4, "reasoning": 0,
                                                                                        "cache": {"read": 3, "write": 0}}}}])
        t, u, _ = E.OpenCodeAdapter().parse(oc, b"")
        self.assertEqual((t.strip(), u["input_tokens"], u["cache_read_tokens"]), ("SCOUT: x", 11, 3))
        self.assertEqual(E.strip_think("<think>hmm</think>\nPONG"), "PONG")
        self.assertEqual(E.launcher("C:/x/agent.ps1")[-2:], ["-File", "C:/x/agent.ps1"])
        self.assertEqual(E.launcher("C:/x/a.cmd")[:2], ["cmd.exe", "/d"])


if __name__ == "__main__":
    unittest.main()


class ClaudeDiscoveryTest(unittest.TestCase):
    def test_desktop_bundled_newest_and_alias_prices(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for ver in ("2.1.99", "2.1.325", "2.0.500"):
                p = root / "Claude-Data" / "claude_pkg" / "claude-code" / ver / "abc123"
                p.mkdir(parents=True)
                (p / "claude.exe").write_bytes(b"x")
            old = E.LOCALAPPDATA
            E.LOCALAPPDATA = root
            try:
                got = E.ClaudeAdapter.desktop_bundled()
            finally:
                E.LOCALAPPDATA = old
            self.assertIn("2.1.325", got)
            pf = root / "prices.json"
            pf.write_text(json.dumps({"models": {"claude-sonnet-4-6": {}, "claude-sonnet-5-5": {}, "claude-sonnet-5": {},
                                                 "claude-haiku-4-5": {}, "claude-opus-5-5": {}, "claude-4.5-sonnet": {}}}), encoding="utf-8")
            a = E.ClaudeAdapter(pf)
            ms, src, err = a.models("claude")
            by = {m["id"]: m for m in ms}
            self.assertEqual(by["sonnet"]["price_as"], "claude-sonnet-5-5")
            self.assertEqual(by["haiku"]["price_as"], "claude-haiku-4-5")
            self.assertEqual(by["opusplan"]["price_as"], "claude-opus-5-5")
            self.assertIn("claude-sonnet-4-6", by)
            self.assertNotIn("claude-4.5-sonnet", by)
            self.assertEqual(ms[len(a.ALIASES)]["id"], "claude-opus-5-5")  # opus first, newest first

    def test_path_override_and_auth(self):
        class AuthFake(FakeAdapter):
            def locate(self, hint):
                return None

            def auth(self, path):
                return {"ok": False, "method": "none", "note": "login"}
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "engine_paths.json").write_text(json.dumps({"fake": sys.executable}), encoding="utf-8")
            r = E.Registry(Path(d), adapters={"fake": AuthFake()})
            r.refresh()
            e = r.engine("fake")
            self.assertTrue(e["found"])
            self.assertEqual(e["path_source"], "engine_paths.json")
            self.assertFalse(e["auth"]["ok"])


class TierTest(unittest.TestCase):
    def test_old_format_migrates_and_tiers_resolve(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "engine_defaults.json").write_text(json.dumps({"cursor": {"*": "composer-2.5", "reviewer": "cursor-grok-4.5-high"},
                                                                    "claude": {"*": "sonnet"}, "junk": 5}), encoding="utf-8")
            r = E.Registry(Path(d), adapters={"cursor": E.CursorAdapter(), "claude": E.ClaudeAdapter()})
            saved = json.loads((Path(d) / "engine_defaults.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["version"], 2)
            self.assertNotIn("cursor", saved["per_cli"])                       # cursor roles now come from tiers
            self.assertEqual(saved["per_cli"], {"claude": {"*": "sonnet"}})
            self.assertEqual(r.resolve({"cli": "cursor", "model": "@smart"}, "coder"), ("cursor", "grok-4.7-medium"))
            self.assertEqual(r.resolve({"cli": "claude", "model": "@fast"}, "coder"), ("cursor", "composer-2.5"))  # tier sets CLI
            self.assertEqual(r.resolve({"cli": "claude"}, "reviewer"), ("claude", "sonnet"))
            r.set_tiers({"smart": {"cli": "cursor", "model": "grok-4.7-high"}}, {"accepter": "smart"})
            self.assertEqual(r.default_model("cursor", "accepter"), "grok-4.7-high")
            self.assertEqual(r.effective("cursor")["coder"], "composer-2.5")
            with self.assertRaises(ValueError):
                r.set_tiers(roles={"coder": "medium"})
            self.assertTrue(r.check_stage("x", {"model": "@huge"}, "coder")[0].startswith("x: неизвестный уровень"))

    def test_validate_tier_refs(self):
        from orch.schemes import validate, PRESETS
        ok = merge(DEFAULT, {"name": "t", "coder": {"cli": "cursor", "model": "@smart"}})
        self.assertEqual(validate(ok), [])
        bad = merge(DEFAULT, {"name": "t", "coder": {"cli": "cursor", "model": "@mid"}})
        self.assertTrue(any("@smart или @fast" in e for e in validate(bad)))
        for n, p in PRESETS.items():
            self.assertEqual(validate(merge(DEFAULT, p | {"name": n})), [], n)


class PresetRefreshTest(unittest.TestCase):
    def test_untouched_builtin_follows_shipped_user_edit_kept(self):
        import json as _j
        import tempfile as _t
        from orch.schemes import SchemeStore
        with _t.TemporaryDirectory() as td:
            root = Path(td)
            SchemeStore(root)
            old = _j.loads((root / "heavy.json").read_text(encoding="utf-8"))
            old["review"]["reviewers"][0]["model"] = "cursor-grok-4.5-high"  # stale shipped id
            (root / "heavy.json").write_text(_j.dumps(old), encoding="utf-8")
            user = dict(old, builtin=False, description="мой")
            (root / "light.json").write_text(_j.dumps(user), encoding="utf-8")
            SchemeStore(root)
            heavy = _j.loads((root / "heavy.json").read_text(encoding="utf-8"))
            self.assertEqual(heavy["review"]["reviewers"][0]["model"], "@smart")
            self.assertTrue(list((root / ".history").glob("heavy.v*.json")))
            self.assertEqual(_j.loads((root / "light.json").read_text(encoding="utf-8"))["description"], "мой")
