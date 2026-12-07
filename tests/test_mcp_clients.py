"""Backend of the 'Подключить MCP' buttons, against temp copies only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import mcp_clients as mc  # noqa: E402


class McpClientsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        h = Path(self.tmp.name)
        self.env = {"USERPROFILE": str(h), "APPDATA": str(h / "Roaming"), "LOCALAPPDATA": str(h / "Local")}
        (h / ".cursor").mkdir()
        (h / ".cursor" / "mcp.json").write_text(json.dumps({"mcpServers": {"notion": {"url": "x"}}}, indent=2), encoding="utf-8")
        (h / ".claude.json").write_text(json.dumps({"numStartups": 5, "mcpServers": {"worktree-watcher": {"command": "py"}},
                                                    "projects": {"a": {}}}, indent=2), encoding="utf-8")
        (h / "Roaming" / "Claude").mkdir(parents=True)
        (h / "Roaming" / "Claude" / "claude_desktop_config.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"mcpServers": {"civil3d": {}}}).encode())
        (h / "Roaming" / "Code" / "User").mkdir(parents=True)
        self.h = h

    def tearDown(self):
        self.tmp.cleanup()

    def st(self, cid):
        return next(x for x in mc.status(self.env) if x["id"] == cid)

    def test_detection(self):
        s = {x["id"]: x for x in mc.status(self.env)}
        self.assertTrue(s["cursor"]["installed"] and s["cursor"]["config_exists"])
        self.assertFalse(s["cursor"]["connected"])
        self.assertFalse(s["windsurf"]["installed"])
        self.assertTrue(s["vscode"]["installed"])
        self.assertFalse(s["vscode"]["config_exists"])
        self.assertEqual(s["claude_code"]["other_servers"], ["worktree-watcher"])

    def test_dry_run_writes_nothing(self):
        before = (self.h / ".cursor" / "mcp.json").read_bytes()
        r = mc.connect("cursor", dry_run=True, env=self.env)
        self.assertIn("+", r["diff"])
        self.assertIn("team-orch", r["diff"])
        self.assertEqual((self.h / ".cursor" / "mcp.json").read_bytes(), before)
        self.assertEqual(list((self.h / ".cursor").glob("*.bak-*")), [])

    def test_connect_additive_backup_idempotent_disconnect(self):
        for cid in ("cursor", "claude_code", "claude_desktop", "vscode", "windsurf"):
            r = mc.connect(cid, dry_run=False, env=self.env, use_cli=False)
            self.assertTrue(r["ok"], (cid, r))
            self.assertTrue(self.st(cid)["connected"])
            self.assertTrue(self.st(cid)["up_to_date"])
            r2 = mc.connect(cid, dry_run=False, env=self.env, use_cli=False)
            self.assertTrue(r2.get("unchanged"), cid)
        cur = json.loads((self.h / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
        self.assertIn("notion", cur["mcpServers"])
        cc = json.loads((self.h / ".claude.json").read_text(encoding="utf-8"))
        self.assertEqual(cc["numStartups"], 5)
        self.assertIn("worktree-watcher", cc["mcpServers"])
        self.assertEqual(len(list((self.h / ".cursor").glob("mcp.json.bak-*"))), 1)
        self.assertTrue((self.h / "Roaming" / "Claude" / "claude_desktop_config.json").read_bytes().startswith(b"\xef\xbb\xbf"))
        vs = json.loads((self.h / "Roaming" / "Code" / "User" / "mcp.json").read_text(encoding="utf-8"))
        self.assertEqual(vs["servers"]["team-orch"]["type"], "stdio")
        r = mc.disconnect("cursor", dry_run=False, env=self.env)
        self.assertTrue(r["ok"] and r["backup"])
        cur = json.loads((self.h / ".cursor" / "mcp.json").read_text(encoding="utf-8"))
        self.assertEqual(list(cur["mcpServers"]), ["notion"])
        self.assertTrue(mc.disconnect("cursor", dry_run=False, env=self.env).get("unchanged"))

    def test_refuses_jsonc(self):
        p = self.h / "Roaming" / "Code" / "User" / "mcp.json"
        p.write_text('{\n // comment\n "servers": {}\n}\n', encoding="utf-8")
        r = mc.connect("vscode", dry_run=False, env=self.env, use_cli=False)
        self.assertFalse(r["ok"])
        self.assertIn("// comment", p.read_text(encoding="utf-8"))

    def test_skill_install(self):
        t = {x["id"]: x for x in mc.skill_targets(self.env)}
        self.assertFalse(t["claude"]["installed"])
        self.assertTrue(mc.skill_install("claude", dry_run=True, env=self.env)["dry_run"])
        self.assertFalse(Path(t["claude"]["path"]).exists())
        mc.skill_install("claude", dry_run=False, env=self.env)
        self.assertTrue(next(x for x in mc.skill_targets(self.env) if x["id"] == "claude")["up_to_date"])
        self.assertTrue(mc.skill_install("claude", dry_run=False, env=self.env).get("unchanged"))
        r = mc.skill_uninstall("claude", dry_run=False, env=self.env)
        self.assertTrue(Path(r["backup"]).is_file())
        self.assertFalse(Path(t["claude"]["path"]).exists())


if __name__ == "__main__":
    unittest.main()
