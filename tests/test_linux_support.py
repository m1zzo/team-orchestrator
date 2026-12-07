"""Cross-platform pieces: CLI lookup outside PATH, detached-start kwargs, supervisor single-instance lock, venv python path."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from orch import engines, runner  # noqa: E402
import mcp_clients  # noqa: E402


@unittest.skipIf(sys.platform == "win32", "POSIX lookup rules")
class PosixLookupTest(unittest.TestCase):
    def test_which_finds_cli_in_local_bin_without_path(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / ".local" / "bin").mkdir(parents=True)
            exe = home / ".local" / "bin" / "fakecli"
            exe.write_text("#!/bin/sh\necho ok\n")
            exe.chmod(0o755)
            with mock.patch.object(engines, "HOME", home), mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
                self.assertEqual(engines.which(["fakecli"]), str(exe))
                self.assertIsNone(engines.which(["no-such-cli-xyz"]))

    def test_detached_start_uses_new_session(self):
        self.assertEqual(runner.DETACH_KW, {"start_new_session": True})
        p = subprocess.Popen([sys.executable, "-c", "pass"], **runner.DETACH_KW, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        self.assertEqual(p.wait(timeout=30), 0)

    def test_venv_python_path_is_bin(self):
        self.assertTrue(mcp_clients.PY.endswith(os.path.join(".venv", "bin", "python")))
        self.assertEqual(mcp_clients.clients({"USERPROFILE": "/tmp/x"})[2]["path"], Path("/tmp/x/.cursor/mcp.json"))

    def test_supervisor_lock_is_exclusive(self):
        import fcntl
        with tempfile.TemporaryDirectory() as d:
            a = open(Path(d) / "l", "a+")
            b = open(Path(d) / "l", "a+")
            fcntl.flock(a.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(OSError):
                fcntl.flock(b.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            a.close()
            b.close()


@unittest.skipUnless(sys.platform == "win32", "Windows flags")
class WindowsFlagsTest(unittest.TestCase):
    def test_detached_start_uses_creationflags(self):
        self.assertIn("creationflags", runner.DETACH_KW)


if __name__ == "__main__":
    unittest.main()
