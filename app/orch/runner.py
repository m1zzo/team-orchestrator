"""Real side effects: existing team-feature scripts as subprocesses. Swapped for a fake in unit tests."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
DETACH_KW: dict = ({"creationflags": 0x00000200 | NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True})


class ScriptRunner:
    def __init__(self, tf_scripts: Path, python: str):
        self.tf = Path(tf_scripts)
        self.py = python

    def _run(self, args: list[str], cwd: Path | None = None, timeout: int = 120, tree: Path | None = None) -> tuple[int, str]:
        env = None
        if tree is not None:  # per-task worktree: team-feature tf_paths.tree_of() honours TEAM_TREE
            env = dict(os.environ, TEAM_TREE=str(tree))
        p = subprocess.run(args, cwd=str(cwd) if cwd else None, capture_output=True, timeout=timeout,
                           creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, env=env)
        out = (p.stdout or b"").decode("utf-8", errors="replace") + (p.stderr or b"").decode("utf-8", errors="replace")
        return p.returncode, out

    engines = None  # orch.engines.Registry, set by OrchService (exe paths of discovered CLIs)

    def exe(self, cli: str) -> str:
        e = self.engines.engine(cli) if self.engines else None
        if cli == "cursor" and not (e and e.get("path")):
            return self.cursor_agent()
        if not e or not e.get("found") or not e.get("path"):
            raise RuntimeError(f"CLI {cli} не найден (страница «Движки» → обновить)")
        return e["path"]

    # --- roles (detached; completion = runs/<tag>/.done)
    def launch_role(self, run_dir: Path, role: str, task: int, model: str | None = None, cli: str = "cursor",
                    tree: Path | None = None) -> tuple[bool, str | None, str]:
        if cli == "cursor":  # team-feature path, unchanged files/behaviour; --engine/--model so engines.json roles are not consulted
            args = [self.py, str(self.tf / "run_engine.py"), str(run_dir), "--role", role, "--task", str(task), "--usage"]
            if model:
                args += ["--engine", "cursor", "--model", model]
        else:
            try:
                exe = self.exe(cli)
            except RuntimeError as ex:
                return False, None, str(ex)
            if not model:
                return False, None, f"нет модели для {cli}/{role}"
            args = [self.py, str(Path(__file__).resolve().parent / "engine_job.py"), "role", str(run_dir), "--role", role, "--task", str(task),
                    "--cli", cli, "--exe", exe, "--model", model, "--tf", str(self.tf)]
        code, out = self._run(args, tree=tree)
        m = re.search(r"(?m)^started (\S+):", out)
        return (code == 0 and bool(m)), (m.group(1) if m else None), out[-3000:]

    def cursor_agent(self) -> str:
        try:
            return json.loads((self.tf.parent / "engines.json").read_text(encoding="utf-8")).get("cursor_agent", "")
        except (OSError, ValueError):
            return ""

    def launch_job(self, run_dir: Path, tag: str, model: str, workspace: Path, prompt: str, report: Path | None,
                   role: str, task: int | str, cli: str = "cursor", context: list[str] | None = None,
                   write: bool = False) -> tuple[bool, str | None, str]:
        """Read-only orchd job (scout / extra reviewer) on any registered CLI, detached; completion = runs/<tag>/.done."""
        out = Path(run_dir) / "runs" / tag
        out.mkdir(parents=True, exist_ok=True)
        for f in out.iterdir():
            if f.is_file():
                f.unlink()
        (out / "prompt.md").write_text(prompt, encoding="utf-8")
        try:
            exe = self.exe(cli)
        except RuntimeError as ex:
            return False, None, str(ex)
        args = [self.py, str(Path(__file__).resolve().parent / "engine_job.py"), "job", "--cli", cli, "--exe", exe,
                "--model", model, "--workspace", str(workspace), "--prompt-file", str(out / "prompt.md"), "--outdir", str(out),
                "--role", role, "--task", str(task), "--context", json.dumps(context or [], ensure_ascii=False)] \
            + (["--report", str(report)] if report else []) + (["--write"] if write else [])
        subprocess.Popen(args, **DETACH_KW, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
        return True, tag, f"started {tag}"

    def reviewer_prompt(self, run_dir: Path, task: int, tree: Path | None = None) -> str:
        """Same prompt run_engine gives its reviewer (imported read-only), so extra reviewers differ only by focus/model."""
        code, out = self._run([self.py, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import run_engine as r; from pathlib import Path; "
                               "sys.stdout.reconfigure(encoding='utf-8'); print(r.build_prompt('reviewer', Path(sys.argv[2]), int(sys.argv[3]), '1'))",
                               str(self.tf), str(run_dir), str(task)], tree=tree)
        return out if code == 0 else ""

    # --- git helpers (best-of-N worktrees, risk score)
    def changed(self, tree: Path, paths: list[str]) -> list[str]:
        out = self.git(tree, "status", "--porcelain", "-uall", "--", *(paths or ["."]))
        return [l[3:].strip().strip('"') for l in out.splitlines() if len(l) > 3]

    def diff_lines(self, tree: Path, paths: list[str]) -> tuple[int, int]:
        n = 0
        for l in self.git(tree, "diff", "--numstat", "HEAD", "--", *(paths or ["."])).splitlines():
            a, b, *_ = (l.split("\t") + ["0", "0"])[:3]
            n += int(a) if a.isdigit() else 0
            n += int(b) if b.isdigit() else 0
        files = self.changed(tree, paths)
        for f in files:
            p = Path(tree) / f
            if p.is_file() and f not in self.git(tree, "ls-files", "--", f):
                try:
                    n += len(p.read_text(encoding="utf-8", errors="replace").splitlines())
                except OSError:
                    pass
        return n, len(files)

    def worktree_add(self, repo: Path, path: Path) -> tuple[int, str]:
        return self._run(["git", "-C", str(repo), "worktree", "add", "--detach", str(path), "HEAD"], timeout=600)

    def worktree_remove(self, repo: Path, path: Path) -> None:
        self._run(["git", "-C", str(repo), "worktree", "remove", "--force", str(path)], timeout=600)
        self._run(["git", "-C", str(repo), "worktree", "prune"])

    # --- blocking checks (run in a worker thread) ---
    def gate(self, run_dir: Path, task: int, gate_cmd: list[str] | None, repo: Path) -> tuple[int, str]:
        if gate_cmd:
            args = [a.format(python=self.py, run=str(run_dir), task=str(task), repo=str(repo), tf=str(self.tf)) for a in gate_cmd]
            return self._run(args, cwd=repo, timeout=3600, tree=repo)
        return self._run([self.py, str(self.tf / "gate.py"), str(run_dir), str(task)], timeout=3600, tree=repo)

    def red_check(self, run_dir: Path, task: int, tree: Path | None = None) -> tuple[int, str]:
        return self._run([self.py, str(self.tf / "gate.py"), str(run_dir), str(task), "--red"], timeout=3600, tree=tree)

    def lint(self, run_dir: Path) -> tuple[int, str]:
        return self._run([self.py, str(self.tf / "plan_lint.py"), str(run_dir)])

    def overlap(self, run_dir: Path) -> tuple[int, str]:
        return self._run([self.py, str(self.tf / "teams_overlap.py"), str(run_dir)])

    def handoff(self, run_dir: Path, nxt: str) -> tuple[int, str]:
        return self._run([self.py, str(self.tf / "handoff.py"), str(run_dir), "--next", nxt])

    def init_run(self, repo: str, name: str, title: str, goal: str, worktree: bool, base: str | None,
                 runs_root: str | None = None) -> tuple[int, str]:
        args = [self.py, str(self.tf / "init_run.py"), "--repo", repo, "--name", name, "--title", title or name,
                "--goal", goal or "(describe the feature)"]
        if runs_root:
            args += ["--runs-root", runs_root]
        if worktree:
            args.append("--worktree")
        if base:
            args += ["--base", base]
        return self._run(args, timeout=300)

    def close_run(self, run_dir: Path) -> tuple[int, str]:
        """team-feature registry.py close: run.json CLOSED + move to <teams>/_closed/<slug>; prints the new dir."""
        return self._run([self.py, str(self.tf / "registry.py"), "close", str(run_dir)])

    def mail(self, run_dir: Path, to: str, kind: str, task: int, body: str) -> tuple[int, str]:
        return self._run([self.py, str(self.tf / "team_mail.py"), str(run_dir), "--to", to, "--from", "lead",
                          "--kind", kind, "--task", str(task), "--body", body])

    def ack(self, run_dir: Path, mail_path: Path) -> tuple[int, str]:
        return self._run([self.py, str(self.tf / "supervisor_tick.py"), str(run_dir), "ack", str(mail_path)])

    def git(self, repo: Path, *args: str) -> str:
        try:
            return self._run(["git", "-C", str(repo), *args], timeout=60)[1]
        except Exception as ex:  # noqa: BLE001
            return f"(git failed: {ex})"
