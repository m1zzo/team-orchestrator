"""UI/designer helpers for orchd: PLAN tags, path/text heuristics, CLI prompt, lint hints.

Past sprints (s5–s10, especially s7/s8): the designer was not a team-feature engine role. Lead wrote
specs and HTML previews under docs/design/, then after the coder looked at PNG harness shots and wrote
reports/designer-N.md / design-review-N.md. Lead-session worked better — he could compare PNGs with
the mockup and fix small XAML himself (LEAD EDIT). CLI reviewers missed pixel issues and needed many
rounds. Default mode is therefore lead (E10); CLI is optional.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .planfile import PlanTask

# Explicit tags: `UI: true|false`, `Design: required|optional|none`, `Design-mode: lead|cli`
YES = {"true", "yes", "on", "1"}
NO = {"false", "no", "off", "0"}
DESIGN_VAL = {
    "required": "required", "on": "required", "true": "required", "yes": "required",
    "optional": "optional",
    "none": "none", "off": "none", "false": "none", "no": "none",
}

UI_EXT = re.compile(r"(?i)\.(xaml|xaml\.cs|razor|cshtml|vue|css|scss|less|sass|axaml)$")
UI_DIR = re.compile(r"(?i)(^|[/\\])(views|pages|frontend|clientapp|wpfapp|style|styles|components|resources[/\\]styles)([/\\]|$)")
UI_DESIGN_DOC = re.compile(r"(?i)docs[/\\]design|preview\.html$|screens-s\d")
UI_TEXT = re.compile(
    r"(?i)(\bUI\b|\bUX\b|макет|дизайн-систем|дизайн систем|\bDs\.|"
    r"экран[а-яё]*|диалог[а-яё]*|вкладк[а-яё]*|\bXAML\b|"
    r"тёмн[а-яё]*\s+тем|темн[а-яё]*\s+тем|светл[а-яё]*\s+тем|"
    r"стенд.*PNG|PNG.*стенд|wireframe|preview\.html|дизайн-контракт|визуальн)"
)


def heuristic(title: str, body: str, paths: list[str] | None) -> tuple[bool, list[str]]:
    """Why this task looks like UI work. Role: frontend alone is not enough (it was also used for docs)."""
    why: list[str] = []
    for raw in paths or []:
        p = raw.strip().strip("`")
        if not p:
            continue
        if UI_EXT.search(p) or UI_DIR.search(p) or UI_DESIGN_DOC.search(p):
            why.append(f"путь {p}")
    text = f"{title}\n{body}"
    m = UI_TEXT.search(text)
    if m:
        why.append(f"в тексте «{m.group(0).strip()}»")
    # unique, stable order
    out, seen = [], set()
    for w in why:
        if w not in seen:
            seen.add(w)
            out.append(w)
    return bool(out), out


def needed(pt: PlanTask, scheme: dict | None) -> bool:
    """Whether the designer stage should run for this task (scheme + PLAN tags + heuristic)."""
    if pt.design == "none" or pt.ui is False:
        return False
    if pt.design == "required" or pt.ui is True:
        return True
    when = ((scheme or {}).get("designer") or {}).get("when") or "plan"
    if when == "off":
        return False
    if when == "plan":
        return pt.design == "optional"
    if when == "ui":
        if pt.design == "optional":
            return True
        return heuristic(pt.title, pt.body, pt.paths)[0]
    return False


def mode(pt: PlanTask, scheme: dict | None) -> str:
    if pt.design_mode in ("lead", "cli"):
        return pt.design_mode
    m = ((scheme or {}).get("designer") or {}).get("mode") or "lead"
    return m if m in ("lead", "cli") else "lead"


def lint_hints(tasks: list[PlanTask]) -> list[str]:
    """Warnings for submit_plan / E1: UI-looking tasks without an explicit Design/UI tag."""
    out = []
    for pt in tasks:
        if pt.design is not None or pt.ui is not None:
            continue
        hit, why = heuristic(pt.title, pt.body, pt.paths)
        if hit:
            out.append(
                f"задача #{pt.num} ({pt.title}): похоже на UI — нужен дизайнер? "
                f"Добавь `Design: required` (или `UI: true`); если нет — `Design: none`. Причины: {', '.join(why)}"
            )
    return out


def report_path(run_dir: Path, num: int) -> Path:
    return Path(run_dir) / "reports" / f"design-{num}.md"


def report_ready(run_dir: Path, num: int) -> bool:
    p = report_path(run_dir, num)
    if not p.is_file():
        return False
    try:
        first = p.read_text(encoding="utf-8", errors="replace").lstrip().splitlines()[:1]
    except OSError:
        return False
    return bool(first) and first[0].upper().startswith("DESIGN")


def write_report(run_dir: Path, num: int, source: str, path: str | None, summary: str, ts: str) -> Path:
    p = report_path(run_dir, num)
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"DESIGN: task #{num} — READY", "", f"Источник: {source}", f"Время: {ts}"]
    if path:
        lines.append(f"Path: {path}")
    if summary:
        lines += ["", summary.strip()]
    p.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return p


def prompt(tree: Path, num: int, title: str, body: str, paths: list[str], report: Path, goal: str = "") -> str:
    skill = tree / ".claude" / "skills" / "client-ui-design" / "SKILL.md"
    agent = tree / ".claude" / "agents" / "ui-designer.md"
    skill_line = f"- Если есть, прочитай {skill} и {agent} (принятый стиль важнее общих принципов)." \
        if skill.is_file() or agent.is_file() else \
        "- Если в репо есть `.claude/skills/client-ui-design/SKILL.md` или агент ui-designer — следуй им."
    path_s = ", ".join(paths) if paths else "—"
    return "\n".join([
        f"You are the product designer for task #{num}: {title}.",
        "Write a concrete UI design the coder can implement. Do not implement the feature itself.",
        skill_line,
        "- Смотри существующие экраны, токены и PNG стенда, не выдумывай функций, которых нет в задаче.",
        "- Для каждого экрана опиши состояния: пусто, загрузка, ошибка, успех; светлую и тёмную тему; узкую и широкую ширину.",
        "- Предлагай только то, что реализуемо в текущем стеке (часто WPF + дизайн-система Ds.*).",
        f"Repo: {tree}",
        f"Goal: {goal or '—'}",
        "Task section from PLAN.md:",
        body.strip() or title,
        f"Paths: {path_s}",
        f"Write the design to {report}. First line MUST be: DESIGN: task #{num} — READY",
        "Then: layout, tokens/components, states, open questions, and paths of any spec/preview/XAML skeleton you wrote.",
        "If you write files, keep them under docs/design/ or the task Paths.",
    ])
