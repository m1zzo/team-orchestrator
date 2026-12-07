"""Detached headless run of one CLI engine for orchd. Two entry points:

  job   — orchd's own read-only jobs (scouts, extra reviewers) on ANY registered CLI:
          engine_job.py job --cli C --exe PATH --model M --workspace DIR --prompt-file F --outdir D --role R --task N
                            [--report R] [--write] [--context PATHS_JSON]
  role  — a team-feature role (qa/coder/reviewer/accepter) on a NON-cursor CLI (cursor roles keep using run_engine.py).
          Mirrors run_engine.py: same prompt (imported read-only), same runs/<tag>/ files (out.txt, usage.json, .done LAST),
          participants/<tag>.json card, mail to lead (team_mail.py), reports/review-N.md | accept-N.md.
          engine_job.py role RUN_DIR --role R --task N --cli C --exe PATH --model M --tf TF_SCRIPTS [--lane L]
          (prints `started <tag>: ...` and detaches a worker, like run_engine)

Writes into the out dir: prompt.md, stdout.raw, stderr.txt, out.txt, usage.json (usage_known=false when the CLI does not
report tokens), .done (exit code, written last).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from orch.engines import ADAPTERS  # noqa: E402

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
DETACH_KW: dict = ({"creationflags": 0x00000200 | NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True})
MAX_INLINE = 5000
RETRY = ("resource_exhausted", "rate limit", "too many requests", "overloaded")
CTX_MAX = 60000


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(repo: str, *args: str) -> str:
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True, timeout=60, creationflags=NO_WINDOW)
        return (p.stdout or b"").decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return ""


def context_pack(workspace: str, paths: list[str], diff: bool) -> str:
    """For CLIs without file tools (ollama): put the relevant repo content into the prompt (bounded)."""
    ws = Path(workspace)
    parts, size = [], 0
    if diff:
        d = git(workspace, "diff", "HEAD", "--", *(paths or ["."]))
        unt = [l for l in git(workspace, "ls-files", "--others", "--exclude-standard", "--", *(paths or ["."])).splitlines() if l]
        parts.append("## git diff HEAD\n```diff\n" + d[:CTX_MAX // 2] + "\n```")
        for name in unt[:10]:
            try:
                parts.append(f"## new file {name}\n```\n" + (ws / name).read_text(encoding="utf-8", errors="replace")[:4000] + "\n```")
            except OSError:
                pass
        return "\n\n".join(parts)
    files: list[Path] = []
    for p in paths or ["."]:
        base = ws / p
        if base.is_file():
            files.append(base)
        elif base.is_dir():
            files += [f for f in sorted(base.rglob("*")) if f.is_file() and not any(x in f.parts for x in (".git", "node_modules", "bin", "obj", "__pycache__", ".cursor"))][:300]
    parts.append("## Files\n" + "\n".join(str(f.relative_to(ws)) for f in files[:300]))
    for f in sorted(files, key=lambda x: x.stat().st_size)[:40]:
        if f.suffix.lower() in (".png", ".jpg", ".dll", ".exe", ".zip", ".pdf", ".ico", ".db"):
            continue
        try:
            body = f.read_text(encoding="utf-8", errors="replace")[:3000]
        except OSError:
            continue
        chunk = f"## {f.relative_to(ws)}\n```\n{body}\n```"
        if size + len(chunk) > CTX_MAX:
            break
        parts.append(chunk)
        size += len(chunk)
    return "\n\n".join(parts)


def execute(cli: str, exe: str, model: str, workspace: str, prompt_text: str, prompt_file: Path, write: bool, out: Path,
            context: str = "") -> tuple[int, str, dict, dict, int]:
    """Run once (+1 retry on rate limits). -> (code, text, usage, meta, attempts)"""
    a = ADAPTERS[cli]
    code, text, attempt = 1, "", 0
    usage: dict = {}
    meta: dict = {}
    for attempt in range(1, 3):
        if not a.tools:  # HTTP adapter, full text inline
            try:
                text, usage, meta = a.generate(model, prompt_text + ("\n\n# Context (read-only)\n" + context if context else ""))
                code = 0 if meta.get("success") else 1
            except Exception as ex:  # noqa: BLE001
                text, usage, meta, code = f"engine error: {ex!r}\n", {}, {"success": False}, 1
            (out / "stdout.raw").write_text(text, encoding="utf-8")
        else:
            prompt = prompt_text if len(prompt_text) <= MAX_INLINE else (
                f"Your full task description is in the file {prompt_file}. Read it completely first and then do exactly what it says"
                + ("." if write else ". You are read-only: do not edit any files."))
            argv = a.command(exe, model, prompt, workspace, write)
            with (out / "stdout.raw").open("wb") as fh, (out / "stderr.txt").open("wb") as eh:
                try:
                    code = subprocess.call(argv, cwd=workspace, stdout=fh, stderr=eh, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
                except OSError as ex:
                    eh.write(repr(ex).encode())
                    code = 127
            raw, err = (out / "stdout.raw").read_bytes(), (out / "stderr.txt").read_bytes()
            text, usage, meta = a.parse(raw, err)
            if code == 0 and meta.get("success") is False:
                code = 1
            low = (raw[-4000:] + err[-4000:]).decode("utf-8", "replace").lower()
            if code == 0 or not any(m in low for m in RETRY):
                break
            time.sleep(20)
            continue
        break
    return code, text, usage, meta, attempt


def write_usage(out: Path, cli: str, model: str, role: str, task: str, started: str, code: int, usage: dict, meta: dict, attempts: int) -> None:
    u = {k: usage.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")}
    doc = {"schema": 1, "source": f"orchd engine_job ({usage.get('usage_source') or cli})", "engine": cli, "model": model, "role": role,
           "task": task, "tag": out.name, "session_id": meta.get("session_id"), "request_id": meta.get("request_id"),
           "started": started, "finished": now(), "exit": code, **u, "attempts": attempts,
           "total_tokens": u["input_tokens"] + u["output_tokens"] + u["cache_read_tokens"] + u["cache_write_tokens"],
           "usage_known": bool(usage.get("usage_known")), "cost_usd": usage.get("cost_usd")}
    (out / "usage.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


# ------------------------------------------------------------------------------------------------ job
def cmd_job(a) -> int:
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    pf = Path(a.prompt_file)
    text_in = pf.read_text(encoding="utf-8")
    ctx = ""
    if not ADAPTERS[a.cli].tools:
        paths = json.loads(a.context) if a.context else []
        ctx = context_pack(a.workspace, paths, diff=a.role == "reviewer")
    started = now()
    code, text, usage, meta, att = execute(a.cli, a.exe, a.model, a.workspace, text_in, pf, a.write, out, ctx)
    (out / "out.txt").write_text(text, encoding="utf-8")
    if a.report:
        from orch.agent_job import clean_report
        Path(a.report).parent.mkdir(parents=True, exist_ok=True)
        Path(a.report).write_text(clean_report(text) + "\n", encoding="utf-8")
    write_usage(out, a.cli, a.model, a.role, a.task, started, code, usage, meta, att)
    (out / ".done").write_text(str(code), encoding="utf-8")
    return code


# ------------------------------------------------------------------------------------------------ role
def cmd_role(a) -> int:
    sys.path.insert(0, a.tf)
    import run_engine as R  # team-feature, read-only use (same prompt/tag/lint as run_engine.py)
    run_dir = Path(a.run_dir).resolve()
    ad = ADAPTERS[a.cli]
    if a.role in ("qa", "coder") and not ad.can_write:
        print(f"{a.cli} cannot edit files: role {a.role} needs a write-capable CLI", file=sys.stderr)
        return 3
    try:
        import registry as TFR  # team-feature run registry guard (same as run_engine)
        TFR.guard_or_exit(run_dir)
    except ImportError:
        pass
    cfg = R.load_config(run_dir)
    lane = None
    if a.role == "coder":
        lane = a.lane or R.task_lane(R.task_section(run_dir / "PLAN.md", int(a.task)))
    tag = (f"coder-{lane}" if lane else f"{a.role}{'-1' if a.role == 'coder' else ''}") + f"-task-{a.task}"
    out = run_dir / "runs" / tag
    out.mkdir(parents=True, exist_ok=True)
    for f in out.iterdir():
        if f.is_file():
            f.unlink()
    if a.role in ("qa", "coder"):
        R.lint_or_exit(run_dir)
        R.warn_overlaps(run_dir)
    prompt = R.build_prompt(a.role, run_dir, int(a.task), "1", lane, cfg)
    (out / "prompt.md").write_text(prompt, encoding="utf-8")
    (run_dir / "participants").mkdir(exist_ok=True)
    (run_dir / "participants" / f"{tag}.json").write_text(json.dumps(
        {"status": "running", "engine": a.cli, "model": a.model, "task": str(a.task), "started": now(), "driver": "orchd engine_job"}),
        encoding="utf-8")
    w = [sys.executable, str(Path(__file__).resolve()), "role-worker", str(run_dir), "--role", a.role, "--task", str(a.task),
         "--cli", a.cli, "--exe", a.exe, "--model", a.model, "--tf", a.tf, "--outdir", str(out)] + (["--lane", lane] if lane else [])
    subprocess.Popen(w, **DETACH_KW, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    print(f"started {tag}: engine={a.cli} model={a.model} out={out} usage={ad.usage}")
    return 0


def cmd_role_worker(a) -> int:
    run_dir, out = Path(a.run_dir), Path(a.outdir)
    repo = os.environ.get("TEAM_TREE") or str(Path(json.loads((run_dir / "run.json").read_text(encoding="utf-8")).get("repo") or run_dir.parent.parent.parent))
    pf = out / "prompt.md"
    text_in = pf.read_text(encoding="utf-8")
    write = a.role in ("qa", "coder")
    ctx = ""
    if not ADAPTERS[a.cli].tools:
        sys.path.insert(0, a.tf)
        import run_engine as R
        import re as _re
        sec = R.task_section(run_dir / "PLAN.md", int(a.task))
        m = _re.search(r"(?mi)^Paths:\s*(.+)$", sec)
        paths = [p.strip().strip("`") for p in _re.split(r"[,;]", m.group(1))] if m else []
        ctx = context_pack(repo, paths, diff=True)
    started = now()
    code, text, usage, meta, att = execute(a.cli, a.exe, a.model, repo, text_in, pf, write, out, ctx)
    (out / "out.txt").write_text(text, encoding="utf-8")
    report = {"reviewer": f"review-{a.task}.md", "accepter": f"accept-{a.task}.md"}.get(a.role)
    if report and code == 0:
        (run_dir / "reports").mkdir(exist_ok=True)
        (run_dir / "reports" / report).write_text(text.lstrip(), encoding="utf-8")
    write_usage(out, a.cli, a.model, a.role, str(a.task), started, code, usage, meta, att)
    sender = (f"coder-{a.lane}" if a.lane else "coder-1") if a.role == "coder" else a.role
    kind = {"reviewer": "REVIEW", "accepter": "ACCEPT"}.get(a.role, "ENGINE_EXIT" if code else "ENGINE_DONE")
    subprocess.call([sys.executable, str(Path(a.tf) / "team_mail.py"), str(run_dir), "--to", "lead", "--from", sender, "--kind", kind,
                     "--task", str(a.task), "--body", f"engine exit={code}; out={out / 'out.txt'}"], creationflags=NO_WINDOW)
    card = run_dir / "participants" / f"{out.name}.json"
    try:
        d = json.loads(card.read_text(encoding="utf-8"))
        d.update(status="done" if code == 0 else "failed", exit=code, finished=now())
        card.write_text(json.dumps(d), encoding="utf-8")
    except (OSError, ValueError):
        pass
    (out / ".done").write_text(str(code), encoding="utf-8")  # LAST
    return code


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="mode", required=True)
    j = sub.add_parser("job")
    for k in ("--cli", "--exe", "--model", "--workspace", "--prompt-file", "--outdir", "--role", "--task"):
        j.add_argument(k, required=True)
    j.add_argument("--report")
    j.add_argument("--write", action="store_true")
    j.add_argument("--context")
    for name in ("role", "role-worker"):
        r = sub.add_parser(name)
        r.add_argument("run_dir")
        for k in ("--role", "--task", "--cli", "--exe", "--model", "--tf"):
            r.add_argument(k, required=True)
        r.add_argument("--lane")
        r.add_argument("--outdir")
    a = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    return {"job": cmd_job, "role": cmd_role, "role-worker": cmd_role_worker}[a.mode](a)


if __name__ == "__main__":
    sys.exit(main())
