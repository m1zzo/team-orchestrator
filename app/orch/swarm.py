"""Swarm helpers: scout areas, risk score, scheme recommendation, mechanical-failure classifier, best-of file sync."""
from __future__ import annotations

import re
import shutil
import time
from pathlib import Path

SKIP_DIRS = {".git", ".vs", ".vscode", ".idea", ".cursor", ".claude", "bin", "obj", "node_modules", "packages", "__pycache__", "TestResults"}
RISK_PATH = re.compile(r"(?i)(migration|\.sql$|dbcontext|/db/|repository\.|data\.|contract|/api/|controller|interfaces?/|/I[A-Z]\w+\.cs$|schema|public)")
RISK_TEXT = re.compile(r"(?i)(## Contract|public api|публичн\w* api|миграц|migration|database|база данных|\bБД\b|schema|контракт)")
SPEC_UNCLEAR = re.compile(r"(?i)(unclear|ambigu|contradict|spec(ification)? (is )?(wrong|missing)|acceptance (is )?(wrong|unclear)|"
                          r"неясн|непонятн|противореч|уточн|не определен|не указан|требовани\w+ (не|противоре)|QUESTION)")
SPIKE = re.compile(r"(?i)(spike|research|prototype|исследов|прототип|разведк|оценить|poc\b)")


def repo_areas(repo: Path) -> list[str]:
    try:
        return sorted(p.name for p in Path(repo).iterdir() if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith("."))
    except OSError:
        return []


def areas_for(repo: Path, goal: str, hint_paths: list[str] | None) -> list[str]:
    all_areas = repo_areas(repo)
    if hint_paths:
        tops = []
        for h in hint_paths:
            top = re.split(r"[\\/]", h.strip().strip("`"))[0]
            if top and top not in tops and (Path(repo) / top).exists():
                tops.append(top)
        if tops:
            return tops
    low = (goal or "").lower()
    return [a for a in all_areas if a.lower() in low or a.lower().split(".")[0] in low.split()]


def fresh_handoff_areas(repo: Path, areas: list[str], days: int) -> set[str]:
    covered: set[str] = set()
    teams = Path(repo) / ".cursor" / "teams"
    cutoff = time.time() - days * 86400
    for h in list(teams.glob("*/HANDOFF.md")) + list(teams.glob("_closed/*/HANDOFF.md")):
        try:
            if h.stat().st_mtime < cutoff:
                continue
            txt = h.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        covered |= {a for a in areas if a in txt}
    return covered


def scout_decision(scheme: dict, repo: Path, goal: str, hint_paths: list[str] | None) -> tuple[list[str], str]:
    sc = scheme["scout"]
    if sc["mode"] == "off":
        return [], "разведка выключена схемой"
    areas = areas_for(repo, goal, hint_paths)
    if sc["mode"] == "on":
        if not areas:
            areas = repo_areas(repo)
        return areas[: sc["max"]], f"схема: разведка всегда ({len(areas)} обл.)"
    stale = [a for a in areas if a not in fresh_handoff_areas(repo, areas, sc["handoff_fresh_days"])]
    if len(areas) >= sc["min_areas"]:
        return areas[: sc["max"]], f"цель затрагивает {len(areas)} областей (≥{sc['min_areas']})"
    if areas and stale:
        return stale[: sc["max"]], f"нет свежего HANDOFF (<{sc['handoff_fresh_days']} дн.) для: {', '.join(stale)}"
    return [], "области покрыты свежими HANDOFF или не определены"


def scout_prompt(repo: Path, area: str, goal: str, paths: list[str] | None = None, questions: list[str] | None = None) -> str:
    where = ("Paths to explore (repo-relative): " + ", ".join(paths)) if paths else f"Area to scout: {area}/ (top-level folder)"
    qs = ("\n## Questions from the lead (answer each explicitly)\n" + "\n".join(f"- {q}" for q in questions)) if questions else ""
    return (f"Repo root: {repo}\nArea: {area}\n{where}\nFeature goal: {goal}\n\n"
            "You are a read-only scout for the team lead who will write the implementation PLAN. Explore ONLY this area, quickly. "
            "Output markdown only, at most ~600 words, first line exactly `SCOUT: " + area + "`, then sections:\n"
            "## Entry points (files/classes/functions relevant to the goal, with paths)\n"
            "## Files likely to change (paths)\n## Contracts touched (public API, DB, config, messages)\n"
            "## Tests (where tests for this area live, how to run them)\n## Risks / unknowns\n"
            + ("## Answers (one per lead question)\n" if questions else "")
            + "Be concrete (paths, symbols); no generic advice. Do not edit anything." + qs)


def risk_score(pt, tree: Path, runner, sensitive: bool, past_blockers: bool, rv: dict,
               auto_retries: int = 0, real_test_failures: bool = False) -> tuple[int, list[str]]:
    """Static signals (Contract/API, diff size, past review BLOCKERS, QA) plus what this task already cost:
    each auto retry (gate or review FAIL) is +1, capped at +2; a gate that found real test regressions
    (not flaky, not failing on the base commit) is +1."""
    score, why = 0, []
    if auto_retries > 0:
        add = min(auto_retries, 2)
        score += add
        why.append(f"+{add} авто-повторов кодера: {auto_retries}")
    if real_test_failures:
        score += 1
        why.append("+1 gate нашёл реальные регрессы тестов")
    files = runner.changed(tree, pt.paths) if pt.paths else []
    if sensitive or RISK_TEXT.search(pt.body) or any(RISK_PATH.search("/" + f.replace("\\", "/")) for f in files):
        score += 2
        why.append("+2 SENSITIVE/Contract/API/БД")
    lines, nfiles = runner.diff_lines(tree, pt.paths) if pt.paths else (0, 0)
    if lines > rv["diff_lines"] or nfiles > rv["diff_files"]:
        score += 1
        why.append(f"+1 diff {lines} строк/{nfiles} файлов")
    if past_blockers:
        score += 1
        why.append("+1 прошлые BLOCKERS на этих путях")
    if pt.qa:
        score += 1
        why.append("+1 QA: on")
    return score, why


def reviewers_for(scheme: dict, score: int) -> list[dict]:
    rv = scheme["review"]
    if rv["mode"] != "risk":
        return list(rv["reviewers"])
    a, b = rv["risk_thresholds"]
    n = 1 if score < a else 2 if score < b else 3
    return list(rv["pool"][:n])


def recommend(text: str, paths: list[str], qa: bool = False, sensitive: bool = False, n_areas: int = 0) -> tuple[str, list[str]]:
    if SPIKE.search(text or ""):
        return "spike", ["цель похожа на исследование/прототип"]
    score, why = 0, []
    if sensitive or RISK_TEXT.search(text or "") or any(RISK_PATH.search("/" + p) for p in paths):
        score += 2
        why.append("+2 Contract/API/БД/миграции")
    if len(paths) > 8 or n_areas > 2:
        score += 1
        why.append(f"+1 широкая правка ({len(paths)} путей, {n_areas} обл.)")
    if qa:
        score += 1
        why.append("+1 QA")
    name = "light" if score <= 0 and len(paths) <= 2 else "heavy" if score >= 4 else "standard" if score < 2 else "auto"
    return name, why or ["низкий риск"]


def mechanical(text: str) -> bool:
    return not SPEC_UNCLEAR.search(text or "")


def sync_paths(src_tree: Path, dst_tree: Path, rel_files: list[str]) -> list[str]:
    """Make dst match src for the given repo-relative files (copy or delete). Returns the touched files."""
    done = []
    for f in sorted(set(rel_files)):
        s, d = Path(src_tree) / f, Path(dst_tree) / f
        if s.is_file():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
            done.append(f)
        elif d.is_file():
            d.unlink()
            done.append(f)
    return done
