"""Detached read-only cursor-agent job for orchd (scouts, extra reviewers). Writes into <outdir>:
stream.jsonl, out.txt (text as `--output-format text` would print), usage.json, .done (exit code, written last);
and the report file (= out.txt) if --report is given. Parsing reuses team-feature run_engine.parse_stream (read-only import).

usage: agent_job.py --tf <scripts> --agent <cursor-agent.ps1> --model M --workspace DIR --prompt-file F --outdir D
                    [--report R] --role R --task N
"""
from __future__ import annotations

import argparse
import re
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


MARKER = re.compile(r"^(SCOUT|REVIEW|ACCEPT(ANCE)?)\b.*:", re.M)


def clean_report(text: str) -> str:
    """Drop launcher noise (e.g. PowerShell errors) printed before the report's marker line."""
    m = MARKER.search(text)
    return (text[m.start():] if m else text).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("--tf", "--agent", "--model", "--workspace", "--prompt-file", "--outdir", "--role", "--task"):
        ap.add_argument(k, required=True)
    ap.add_argument("--report")
    a = ap.parse_args()
    out = Path(a.outdir)
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, a.tf)
    import run_engine as re_  # noqa: E402  (team-feature, read-only use)
    prompt = (f"Your full task description is in the file {a.prompt_file}. Read it completely first and then do exactly "
              "what it says. You are read-only: do not edit any files.")
    cmd = ([] if not a.agent.lower().endswith(".ps1") else [shutil.which("pwsh") or shutil.which("powershell") or "pwsh", "-NoProfile", "-File"]) + [a.agent, "-p", "--trust", "--workspace", a.workspace, "--model", a.model,
           "--output-format", "stream-json", "--mode", "ask", prompt]
    started = now()
    code, raw, attempts = 1, b"", 0
    for attempts in range(1, 3):
        with (out / "stream.jsonl").open("wb") as fh, (out / "stderr.txt").open("wb") as eh:
            code = subprocess.call(cmd, cwd=a.workspace, stdout=fh, stderr=eh, creationflags=(0x08000000 if sys.platform == "win32" else 0))
        raw = (out / "stream.jsonl").read_bytes()
        low = (raw[-4000:] + (out / "stderr.txt").read_bytes()[-4000:]).decode("utf-8", "replace").lower()
        if code == 0 or not any(m in low for m in ("resource_exhausted", "rate limit", "too many requests")):
            break
        time.sleep(20)
    text, meta = re_.parse_stream(raw)
    if code == 0 and not meta.get("success"):
        code = 1
    (out / "out.txt").write_bytes(text.encode("utf-8"))
    if a.report:
        Path(a.report).parent.mkdir(parents=True, exist_ok=True)
        Path(a.report).write_bytes(clean_report(text).encode("utf-8") + b"\n")
    u = re_._usage_numbers(meta.get("usage_raw"))
    doc = {"schema": 1, "source": "orchd agent_job stream-json", "engine": "cursor", "model": a.model, "role": a.role,
           "task": a.task, "tag": out.name, "session_id": meta.get("session_id"), "request_id": meta.get("request_id"),
           "started": started, "finished": now(), "exit": code, **u, "attempts": attempts,
           "total_tokens": u["input_tokens"] + u["output_tokens"] + u["cache_read_tokens"] + u["cache_write_tokens"],
           "tool_calls": meta.get("tool_calls")}
    (out / "usage.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / ".done").write_text(str(code), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
