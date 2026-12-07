"""Which tasks of one run may work at the same time (no LLM, no git).

One rule: tasks whose `Paths:` intersect go one after another (lower task number first), tasks without common files go in
parallel. A task that lists a solution-wide file (Directory.Build.props, *.sln, ... — `shared_paths`) intersects with
every task. `Blocked by:` stays a hard order on top of that: implicit waits only add, never remove. An implicit wait that
would close a cycle with the explicit order (or with earlier implicit waits) is skipped.

Path semantics match team-feature teams_overlap.py: case-insensitive, `/` separators, `dir/` = folder, globs via fnmatch.
"""
from __future__ import annotations

import re
from fnmatch import fnmatch
from typing import Iterable

DEFAULT_SHARED = ("directory.build.props", "directory.build.targets", "directory.packages.props", "*.sln", "*.slnx",
                  "global.json", "nuget.config", ".editorconfig")
ALWAYS_ALLOWED = (".cursor/teams/", ".claude/", ".cursor/skills/team-feature/")  # run files, never task scope


def norm(path: str) -> str:
    p = re.sub(r"\([^)]*\)", "", str(path))           # drop "(only …)" notes
    p = re.sub(r"^(\./)+", "", p.replace("\\", "/").strip().strip("`").strip())
    return p.lstrip("/").lower()


def split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


def task_paths(body: str) -> list[str]:
    m = re.search(r"(?m)^Paths:\s*(.*)$", body or "")
    if not m:
        return []
    out = []
    for raw in split_top_level(m.group(1)):
        p = norm(raw)
        if p and p != "none" and not p.startswith("<"):
            out.append(p)
    return out


def _glob(p: str) -> bool:
    return any(c in p for c in "*?[")


def paths_overlap(a: str, b: str) -> bool:
    a, b = norm(a), norm(b)
    if a == b:
        return True
    for x, y in ((a, b), (b, a)):
        if x.endswith("/") and (y == x.rstrip("/") or y.startswith(x)):
            return True
        if _glob(x) and fnmatch(y, x):
            return True
    return False


def shared_hits(paths: Iterable[str], shared: Iterable[str]) -> list[str]:
    """Entries of a task's Paths that are solution-wide files (folders never count)."""
    pats = [norm(s) for s in shared]
    out = []
    for p in paths:
        if p.endswith("/"):
            continue
        name = p.rsplit("/", 1)[-1]
        if any(fnmatch(name, s) or fnmatch(p, s) for s in pats):
            out.append(p)
    return out


def conflict(a: list[str], b: list[str], shared: Iterable[str]) -> str | None:
    """Why two tasks may not run together (None = they may)."""
    sa, sb = shared_hits(a, shared), shared_hits(b, shared)
    if sa or sb:
        return "общий файл решения " + ", ".join((sa or sb)[:3])
    common = sorted({x for x in a for y in b if paths_overlap(x, y)} | {y for x in a for y in b if paths_overlap(x, y)})
    if common:
        return "общие пути " + ", ".join(common[:3]) + (" …" if len(common) > 3 else "")
    return None


def _reaches(graph: dict[int, set[int]], src: int, dst: int) -> bool:
    seen, stack = set(), [src]
    while stack:
        n = stack.pop()
        if n == dst:
            return True
        if n in seen:
            continue
        seen.add(n)
        stack.extend(graph.get(n, ()))
    return False


def implicit_waits(tasks: list, shared: Iterable[str]) -> dict[int, dict[int, str]]:
    """{task: {earlier task it must wait for: why}} from intersecting Paths. `tasks` are planfile.PlanTask."""
    shared = list(shared)
    paths = {t.num: task_paths(t.body) for t in tasks}
    graph: dict[int, set[int]] = {t.num: set(t.blocked_by) for t in tasks}  # edge x -> y: x waits for y
    out: dict[int, dict[int, str]] = {}
    order = sorted(paths)
    for i, b in enumerate(order):
        for a in order[:i]:
            if not paths[a] or not paths[b] or a in graph[b]:
                continue
            why = conflict(paths[a], paths[b], shared)
            if not why or _reaches(graph, a, b):  # a already waits for b (explicitly): keep the lead's order
                continue
            graph[b].add(a)
            out.setdefault(b, {})[a] = why
    return out


def out_of_scope(files: Iterable[str], paths: list[str], extra: Iterable[str] = ()) -> list[str]:
    """Changed files not covered by the task's own Paths (plus QA-locked files and run files)."""
    allowed = [norm(p) for p in list(paths) + list(extra)]
    stray = []
    for f in files:
        nf = norm(f)
        if any(nf.startswith(p) for p in ALWAYS_ALLOWED):
            continue
        if not any(paths_overlap(p, nf) for p in allowed):
            stray.append(f)
    return sorted(stray)
