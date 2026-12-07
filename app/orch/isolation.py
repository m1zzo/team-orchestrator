"""Isolation of parallel tasks that edit one repo (orchd step 17).

worktree (default): every task gets its own git worktree (detached HEAD of the run tree + a copy of the run tree's
    uncommitted files = "snapshot"). Coder, QA, gate, reviewers and accepter work there, so a gate never builds another
    coder's half-written files and builds (bin/obj) do not collide. After the lead's acceptance orchd carries the task's
    own diff (worktree vs snapshot) into the run tree with a 3-way merge per file; any conflict -> nothing is written and
    the lead gets E8. No branches: the worktree is detached and removed after the merge. The snapshot itself is
    committed in the worktree ("orchd snapshot", hooks/signing off), so `git status`/`git diff HEAD` there show only the
    task's own work: export-parity-s3 task 2's coder took the snapshot files for foreign edits and reverted them.
barrier: shared tree (old behaviour) + a barrier: a gate waits while any coder/QA/designer writes in the same tree, and no
    writer starts in that tree while its gate runs. Used automatically when the tree is not a git repo or
    `git worktree add` fails.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MODES = ("worktree", "barrier")
DEFAULT_MODE = "worktree"
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
WRITER_STAGES = {"CODING", "QAING", "DESIGNING"}   # roles that edit files in their task tree
GATE_STAGES = {"GATING", "REDCHECK"}               # checks that build/test the task tree
TREE_ENV = "TEAM_TREE"                             # team-feature tf_paths.tree_of() honours it (per-task tree)


def norm(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def is_git_tree(tree: str | Path) -> bool:
    return (Path(tree) / ".git").exists()


def _git(repo: str | Path, *args: str, timeout: int = 120) -> tuple[int, bytes]:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    return p.returncode, (p.stdout or b"") if p.returncode == 0 else (p.stdout or b"") + (p.stderr or b"")


def dirty_files(tree: str | Path) -> list[str]:
    """Uncommitted paths (modified, added, deleted, untracked; not ignored) relative to the tree root, '/' separators."""
    code, out = _git(tree, "-c", "core.quotepath=false", "status", "--porcelain=v1", "-z", "-uall")
    if code != 0:
        raise RuntimeError(out.decode("utf-8", "replace")[-500:])
    items = out.decode("utf-8", "replace").split("\0")
    res: list[str] = []
    i = 0
    while i < len(items):
        e = items[i]
        i += 1
        if len(e) < 4:
            continue
        xy, path = e[:2], e[3:]
        res.append(path)
        if "R" in xy or "C" in xy:  # rename/copy: the next item is the source path
            if i < len(items) and items[i]:
                res.append(items[i])
            i += 1
    return sorted(set(res))


def head(tree: str | Path) -> str:
    code, out = _git(tree, "rev-parse", "HEAD")
    return out.decode().strip() if code == 0 else ""


def _read(p: Path) -> bytes | None:
    try:
        return p.read_bytes() if p.is_file() else None
    except OSError:
        return None


# Files the lead keeps in the run tree root (measurements, notes): never part of a task, never snapshotted or merged.
LEAD_FILES = frozenset({"result.md"})


def is_lead_file(f: str) -> bool:
    return "/" not in f.replace("\\", "/") and f.lower() in LEAD_FILES


def _lf(b: bytes) -> bytes:
    return b if b"\0" in b else b.replace(b"\r\n", b"\n")  # binary files are never touched


def _eol_like(data: bytes, ref: bytes) -> bytes:
    """data with the line endings of ref (CRLF only when ref uses CRLF throughout)."""
    if b"\0" in data or b"\0" in ref:
        return data
    if b"\r\n" in ref and b"\n" not in ref.replace(b"\r\n", b""):
        return _lf(data).replace(b"\n", b"\r\n")
    return _lf(data)


def snapshot(main: str | Path, wt: str | Path, base_dir: str | Path) -> dict:
    """Copy the run tree's uncommitted state into a fresh worktree; keep the same copy in base_dir (merge base)."""
    main, wt, base_dir = Path(main), Path(wt), Path(base_dir)
    if base_dir.exists():
        shutil.rmtree(base_dir, ignore_errors=True)
    base_dir.mkdir(parents=True, exist_ok=True)
    copied, deleted = [], []
    for f in dirty_files(main):
        if is_lead_file(f):
            continue
        src = main / f
        if src.is_file():
            for dst in (wt / f, base_dir / f):
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
            copied.append(f)
        elif not src.exists():
            if (wt / f).is_file():
                (wt / f).unlink()
            deleted.append(f)
    snap = {"head": head(main), "copied": copied, "deleted": deleted}
    if copied or deleted:
        snap["commit"] = commit_snapshot(wt, len(copied) + len(deleted))
    return snap


SNAPSHOT_SUBJECT = "orchd snapshot"   # team-feature gate.base_rev() skips this commit for its baseline checkout


def commit_snapshot(wt: str | Path, n: int) -> str:
    """Commit the copied run-tree state in the detached task worktree; returns the commit id ("" = not committed)."""
    if not (Path(wt) / ".git").exists():
        return ""
    cfg = ["-c", f"core.hooksPath={Path(tempfile.gettempdir()) / 'orchd-no-hooks'}", "-c", "commit.gpgsign=false",
           "-c", "user.name=orchd", "-c", "user.email=orchd@localhost", "-c", "core.safecrlf=false"]
    code, _ = _git(wt, *cfg, "add", "-A", timeout=600)
    if code != 0:
        return ""
    code, _ = _git(wt, *cfg, "commit", "-q", "--no-verify", "--allow-empty", "-m",
                   f"{SNAPSHOT_SUBJECT}: run tree uncommitted state ({n} files)", timeout=600)
    return head(wt) if code == 0 else ""


def base_content(main: str | Path, snap: dict, base_dir: str | Path, f: str) -> bytes | None:
    if f in snap.get("deleted", []):
        return None
    if f in snap.get("copied", []):
        return _read(Path(base_dir) / f)
    if not snap.get("head"):
        return None
    # --filters: the blob as a checkout writes it (autocrlf/eol), so it compares equal to an untouched working file
    code, out = _git(main, "cat-file", "--filters", f"{snap['head']}:{f}")
    return out if code == 0 else None


def task_files(wt: str | Path, snap: dict) -> list[str]:
    return sorted(f for f in set(dirty_files(wt)) | set(snap.get("copied", [])) | set(snap.get("deleted", []))
                  if not is_lead_file(f))


def merge3(mine: bytes, base: bytes, theirs: bytes) -> tuple[int, bytes]:
    """git merge-file: (0, merged) when clean, (>0 conflicts | <0 error, output with markers)."""
    with tempfile.TemporaryDirectory(prefix="orch-merge-") as d:
        ps = []
        for name, data in (("main", mine), ("base", base), ("task", theirs)):
            p = Path(d) / name
            p.write_bytes(data)
            ps.append(str(p))
        p = subprocess.run(["git", "merge-file", "-p", "-L", "main", "-L", "base", "-L", "task", *ps],
                           capture_output=True, timeout=120, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return p.returncode, p.stdout or b""


def plan_merge(main: str | Path, wt: str | Path, base_dir: str | Path, snap: dict) -> dict:
    """What carrying the task's diff into the run tree would do. Nothing is written here."""
    main, wt = Path(main), Path(wt)
    writes: list[tuple[str, bytes | None]] = []
    conflicts: list[str] = []
    files: list[str] = []
    same: list[str] = []
    for f in task_files(wt, snap):
        w = _read(wt / f)
        b = base_content(main, snap, base_dir, f)
        if w == b or (w is not None and b is not None and _lf(w) == _lf(b)):
            continue  # not changed by the task (part of the snapshot); CRLF vs LF alone is not a change
        files.append(f)
        m = _read(main / f)
        # compare ignoring line endings: a checkout with autocrlf (CRLF) vs an LF working tree is not a conflict
        eq = (lambda x, y: x == y or (x is not None and y is not None and _lf(x) == _lf(y)))
        if eq(m, b):
            writes.append((f, w if m is None or w is None else _eol_like(w, m)))
        elif eq(m, w):
            same.append(f)
        elif m is None or b is None or w is None:
            conflicts.append(f)
        else:
            code, merged = merge3(_lf(m), _lf(b), _lf(w))
            if code == 0:
                writes.append((f, _eol_like(merged, m)))
            else:
                conflicts.append(f)
    return {"writes": writes, "conflicts": conflicts, "files": files, "same": same}


def apply_writes(main: str | Path, writes: list[tuple[str, bytes | None]]) -> list[str]:
    done = []
    for f, data in writes:
        p = Path(main) / f
        if data is None:
            if p.is_file():
                p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        done.append(f)
    return done


def merge_back(main: str | Path, wt: str | Path, base_dir: str | Path, snap: dict, force: bool = False) -> dict:
    """Carry the task's diff into the run tree. Any conflict -> nothing written (unless force: write the clean files and
    leave the conflicting ones as they are in the run tree, i.e. the lead resolved them by hand)."""
    plan = plan_merge(main, wt, base_dir, snap)
    if plan["conflicts"] and not force:
        return {"ok": False, "conflicts": plan["conflicts"], "files": plan["files"], "applied": []}
    applied = apply_writes(main, plan["writes"])
    return {"ok": True, "conflicts": plan["conflicts"], "files": plan["files"], "applied": applied}


def keep_copy(wt: str | Path, base_dir: str | Path, snap: dict, main: str | Path, dest: str | Path) -> list[str]:
    """Before dropping an unmerged worktree: copy the task's own changed files to dest (nothing is lost)."""
    out = []
    try:
        files = plan_merge(main, wt, base_dir, snap)["files"]
    except Exception:  # noqa: BLE001
        files = []
    for f in files:
        src = Path(wt) / f
        if src.is_file():
            dst = Path(dest) / f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            out.append(f)
    return out