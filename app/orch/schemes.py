"""Work schemes: named per-task pipelines stored as JSON in <repo>/schemes/<name>.json.

Edits are versioned: the previous file goes to schemes\\.history\\<name>.v<version>.<ts>.json. Lead second acceptance
is ALWAYS on (user rule) and cannot be disabled by any scheme.
"""
from __future__ import annotations

import copy
import json
import re
import time
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
UB_ROLES = ("coder", "reviewer", "accepter")  # roles with ub-mode duties in team-feature run_engine.UB_DUTIES
FOCI = {"general", "logic", "tests", "scope", "security", "perf", "api"}

DEFAULT = {
    "name": "", "description": "", "version": 1, "builtin": False,
    # scout: defaults for the lead's scout(...) calls; mode only drives the hint in E1 (off = no hint, on = always, auto = rule)
    "scout": {"mode": "off", "max": 5, "cli": "cursor", "model": None, "min_areas": 3, "handoff_fresh_days": 7},
    "qa": "plan",                                   # plan = follow the task's `QA:` field | on | off
    "qa_engine": {"cli": "cursor", "model": None},
    # model: None = the role's tier on page «Движки» (qa/reviewer → @smart, coder/accepter/scout → @fast);
    #        "@smart"/"@fast" = that tier explicitly (tier sets CLI+model); any other string = a concrete model id
    # ub: ub-mode of team-feature (tests first / UB-BLOCKER / [ub] line) — OPT-IN, default off. It is switched on per run
    #     (lead: start_run/submit_plan ub=on), per repo (Settings override or .team-orch.json / `ub-mode: on` in AGENTS.md|CLAUDE.md)
    #     or per task (`UB: on`, `UB-roles:` in PLAN); "on" here = this scheme switches it on by itself (lowest priority).
    #     Stage "ub" is a role mask: "off" = this coder/reviewer/accepter never gets UB even when the run has it; null/"on" = gets it.
    "ub": "off",
    "coder": {"cli": "cursor", "model": None},
    # designer: when=plan follow Design:/UI: in PLAN (heuristic only warns); when=ui also auto-runs on UI-looking paths;
    #           mode=lead (default) raises E10, lead works in his session and calls submit_design; mode=cli launches an engine.
    "designer": {"when": "plan", "mode": "lead", "lead_review": False, "cli": "cursor", "model": None},
    "gate": True,
    "review": {"mode": "fixed", "reviewers": [{"focus": "general", "model": None}],
               "risk_thresholds": [2, 4], "diff_lines": 300, "diff_files": 8,
               "pool": [{"focus": "logic", "model": None}, {"focus": "tests", "model": "@fast"}, {"focus": "scope", "model": "@fast", "ub": "off"}]},
    "accepter": {"enabled": True, "cli": "cursor", "model": None},
    "bestof": {"enabled": False, "n": 2, "at_retry": 1, "min_budget_left": 1500000},
    "auto_retries": 2,
    "escalate": {"verdict_conflict": True, "overlap": True, "budget": True, "questions": True},
    "lead_accept": "always",
    "token_budget": 8000000,
}

PRESETS: dict[str, dict] = {
    "light": {"description": "Мелкие/простые задачи: 1 ревьюер (при UB — без UB, тесты проверяет приёмщик строкой [ub]), без разведки, приёмщик на быстрой дешёвой модели, бюджет 3M.",
              "review": {"reviewers": [{"focus": "general", "model": "@fast", "ub": "off"}]},
              "accepter": {"enabled": True, "model": "@fast"}, "token_budget": 3000000},
    "standard": {"description": "Текущий поток team-feature: кодер → gate → 1 ревьюер → приёмка Cursor → lead; 2 авто-повтора."},
    "heavy": {"description": "Крупные/рискованные: разведка роем, 3 ревьюера (логика и тесты — @smart, scope — @fast; при UB scope без UB), best-of-2 на 1-м повторе.",
              "scout": {"mode": "on", "max": 5},
              "review": {"reviewers": [{"focus": "logic", "model": "@smart"}, {"focus": "tests", "model": "@smart"},
                                       {"focus": "scope", "model": "@fast", "ub": "off"}]},
              "bestof": {"enabled": True, "n": 2, "at_retry": 1}, "token_budget": 15000000},
    "spike": {"description": "Исследование/прототип: разведка, кодер без авто-повторов, без ревью и приёмки Cursor — сразу lead.",
              "scout": {"mode": "on", "max": 3}, "qa": "off", "review": {"reviewers": []}, "accepter": {"enabled": False},
              "auto_retries": 0, "token_budget": 4000000},
    "auto": {"description": "Риск-скоринг: ревьюеров 1/2/3 по риску (SENSITIVE/Contract/API/БД +2, большой diff +1, прошлые BLOCKERS +1, QA +1), "
                            "разведка при >2 областях или без свежего HANDOFF, best-of-2 для механических провалов.",
             "scout": {"mode": "auto"}, "review": {"mode": "risk"}, "bestof": {"enabled": True, "n": 2, "at_retry": 1}},
}


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


CLIS = {"cursor", "claude", "ollama", "aider", "opencode", "codex", "gemini"}  # = orch.engines.ADAPTERS
WRITE_CLIS = CLIS - {"ollama"}


def stages(d: dict) -> list[tuple[str, dict, str]]:
    """(where, stage dict, role) for every engine-backed stage of a scheme."""
    out = [("scout", d.get("scout") or {}, "scout"), ("qa", d.get("qa_engine") or {}, "qa"),
           ("designer", d.get("designer") or {}, "designer"), ("coder", d.get("coder") or {}, "coder")]
    rv = d.get("review") or {}
    for key in ("reviewers", "pool"):
        for i, r in enumerate(rv.get(key) or []):
            if isinstance(r, dict):
                out.append((f"review.{key}[{i}] {r.get('focus')}", r, "reviewer"))
    out.append(("accepter", d.get("accepter") or {}, "accepter"))
    return out


def check(d: dict, registry) -> list[str]:
    """Warnings against the discovered engines (CLI not installed now, model not in its list, no default model)."""
    if registry is None:
        return []
    w = []
    for where, st, role in stages(d):
        if where == "accepter" and not (d.get("accepter") or {}).get("enabled", True):
            continue
        if where == "qa" and d.get("qa") == "off":
            continue
        if where == "designer" and ((d.get("designer") or {}).get("mode") != "cli" or (d.get("designer") or {}).get("when") == "off"):
            continue
        if where.startswith("review.pool") and (d.get("review") or {}).get("mode") != "risk":
            continue
        w += registry.check_stage(where, st, role)
    return w


def validate(d: dict) -> list[str]:
    e = []
    if not isinstance(d, dict):
        return ["схема должна быть JSON-объектом"]
    if not NAME_RE.match(str(d.get("name", ""))):
        e.append("name: латиница/цифры/-/_, до 40 символов")
    if d.get("lead_accept", "always") != "always":
        e.append("lead_accept: вторая приёмка lead всегда включена (правило пользователя), значение только \"always\"")
    sc = d.get("scout", {})
    if sc.get("mode") not in ("off", "on", "auto"):
        e.append("scout.mode: off|on|auto")
    if not isinstance(sc.get("max"), int) or not 1 <= sc["max"] <= 8:
        e.append("scout.max: 1..8")
    if d.get("qa") not in ("plan", "on", "off"):
        e.append("qa: plan|on|off")
    ds = d.get("designer") or {}
    if ds:
        if ds.get("when") not in ("off", "plan", "ui"):
            e.append("designer.when: off|plan|ui")
        if ds.get("mode") not in ("lead", "cli"):
            e.append("designer.mode: lead|cli")
        if "lead_review" in ds and not isinstance(ds.get("lead_review"), bool):
            e.append("designer.lead_review: true|false")
    if d.get("ub", "on") not in ("on", "off"):
        e.append("ub: on|off")
    for where, st, role in stages(d):
        if "ub" in st and st["ub"] is not None:
            if role not in UB_ROLES:
                e.append(f"{where}.ub: ub-mode есть только у кодера, ревьюеров и приёмщика")
            elif st["ub"] not in ("on", "off"):
                e.append(f"{where}.ub: on|off|null")
    rv = d.get("review", {})
    if rv.get("mode") not in ("fixed", "risk"):
        e.append("review.mode: fixed|risk")
    for key in ("reviewers", "pool"):
        lst = rv.get(key, [])
        if not isinstance(lst, list) or len(lst) > 5:
            e.append(f"review.{key}: список до 5")
            continue
        for r in lst:
            if not isinstance(r, dict) or r.get("focus") not in FOCI:
                e.append(f"review.{key}: focus из {sorted(FOCI)}")
    if rv.get("mode") == "risk" and len(rv.get("pool", [])) < 3:
        e.append("review.pool: для mode=risk нужно 3 ревьюера")
    th = rv.get("risk_thresholds")
    if not (isinstance(th, list) and len(th) == 2 and all(isinstance(x, int) for x in th) and th[0] <= th[1]):
        e.append("review.risk_thresholds: [a, b], a ≤ b")
    if not isinstance(d.get("accepter", {}).get("enabled"), bool):
        e.append("accepter.enabled: true|false")
    bo = d.get("bestof", {})
    if not isinstance(bo.get("enabled"), bool) or not isinstance(bo.get("n"), int) or not 2 <= bo["n"] <= 4:
        e.append("bestof: enabled true|false, n 2..4")
    ar = d.get("auto_retries")
    if not isinstance(ar, int) or not 0 <= ar <= 5:
        e.append("auto_retries: 0..5")
    if bo.get("enabled") and not (isinstance(bo.get("at_retry"), int) and 1 <= bo["at_retry"] <= max(1, ar or 0)):
        e.append("bestof.at_retry: номер авто-повтора 1..auto_retries")
    if not isinstance(d.get("token_budget"), int) or d["token_budget"] < 0:
        e.append("token_budget: целое ≥ 0 (0 = без лимита)")
    if not isinstance(d.get("gate"), bool):
        e.append("gate: true|false")
    if d.get("isolation") not in (None, "", "worktree", "barrier"):
        e.append("isolation: worktree|barrier (пусто = из настроек)")
    for where, st, role in stages(d):
        if where == "designer" and (d.get("designer") or {}).get("mode") != "cli":
            continue
        cli = st.get("cli") or "cursor"
        if cli not in CLIS:
            e.append(f"{where}.cli: один из {sorted(CLIS)}")
        elif role in ("qa", "coder", "designer") and cli not in WRITE_CLIS:
            e.append(f"{where}.cli: {cli} не умеет править файлы (нужен для роли {role})")
        m = st.get("model")
        if m is not None and not (isinstance(m, str) and m.strip()):
            e.append(f"{where}.model: строка или null")
        elif isinstance(m, str) and m.startswith("@") and m not in ("@smart", "@fast"):
            e.append(f"{where}.model: уровень только @smart или @fast")
    return e


class SchemeStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.hist = self.root / ".history"
        self.root.mkdir(parents=True, exist_ok=True)
        for name, over in PRESETS.items():  # ship presets; never overwrite user edits
            p = self.root / f"{name}.json"
            d = merge(DEFAULT, over)
            d.update(name=name, builtin=True)
            if p.exists():
                # a preset never saved by the user (save() clears "builtin") follows the shipped version,
                # e.g. moving from explicit model ids to @smart/@fast tiers; the old file goes to .history
                try:
                    cur = json.loads(p.read_text(encoding="utf-8-sig"))
                except ValueError:
                    continue
                if not cur.get("builtin") or cur == d:
                    continue
                self._backup(name)
            p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")

    def names(self) -> list[str]:
        return sorted(p.stem for p in self.root.glob("*.json"))

    def raw(self, name: str) -> dict | None:
        p = self.root / f"{name}.json"
        if not NAME_RE.match(name or "") or not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8-sig"))

    def get(self, name: str | None) -> dict | None:
        r = self.raw(name or "")
        return merge(DEFAULT, r) | {"name": name} if r is not None else None

    def list(self) -> list[dict]:
        out = []
        for n in self.names():
            try:
                d = self.get(n) or {}
                out.append({"name": n, "description": d.get("description", ""), "version": d.get("version", 1),
                            "builtin": d.get("builtin", False), "summary": summary(d), "errors": validate(d)})
            except ValueError as ex:
                out.append({"name": n, "errors": [f"не JSON: {ex}"]})
        return out

    def _backup(self, name: str) -> str | None:
        p = self.root / f"{name}.json"
        if not p.is_file():
            return None
        self.hist.mkdir(exist_ok=True)
        try:
            v = json.loads(p.read_text(encoding="utf-8-sig")).get("version", 1)
        except ValueError:
            v = "x"
        b = self.hist / f"{name}.v{v}.{time.strftime('%Y%m%d-%H%M%S')}.json"
        b.write_bytes(p.read_bytes())
        return str(b)

    def save(self, d: dict, expect_version: int | None = None) -> dict:
        d = merge(DEFAULT, d)
        errs = validate(d)
        if errs:
            return {"ok": False, "errors": errs}
        cur = self.raw(d["name"])
        if cur is not None and expect_version is not None and cur.get("version", 1) != expect_version:
            return {"ok": False, "errors": [f"схему уже изменили (версия {cur.get('version')}), обнови страницу"]}
        bak = self._backup(d["name"])
        d["version"] = (cur or {}).get("version", 0) + 1 if cur else 1
        d["builtin"] = False
        (self.root / f"{d['name']}.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "name": d["name"], "version": d["version"], "backup": bak}

    def delete(self, name: str) -> dict:
        if self.raw(name) is None:
            return {"ok": False, "errors": ["нет такой схемы"]}
        bak = self._backup(name)
        (self.root / f"{name}.json").unlink()
        return {"ok": True, "backup": bak}


def summary(d: dict) -> str:
    rv = d["review"]
    revs = "по риску 1–3" if rv["mode"] == "risk" else str(len(rv["reviewers"]))
    c = d.get("coder") or {}
    dg = d.get("designer") or {}
    dmode = {"lead": "в сессии лида", "cli": "CLI"}.get(dg.get("mode") or "lead", dg.get("mode") or "lead")
    parts = [f"разведка: подсказка {d['scout']['mode']}", f"QA {d['qa']}",
             f"дизайнер {dg.get('when') or 'plan'} ({dmode})" if (dg.get("when") or "plan") != "off" else "без дизайнера",
             f"кодер {c.get('cli') or 'cursor'}:{c.get('model') or 'по умолч.'}",
             f"ревьюеров {revs}", ub_summary(d),
             "приёмка Cursor " + ("да" if d["accepter"]["enabled"] else "нет"),
             f"best-of-{d['bestof']['n']} на повторе {d['bestof']['at_retry']}" if d["bestof"]["enabled"] else "без best-of",
             f"авто-повторов {d['auto_retries']}", f"бюджет {d['token_budget'] // 1000000}M", "lead всегда"]
    return ", ".join(parts)


def ub_summary(d: dict) -> str:
    """`UB по прогону` (opt-in) or `UB on` (scheme switches it on), plus roles masked out, e.g. `(без: ревью scope)`."""
    base = d.get("ub") or "off"
    mode = (d.get("review") or {}).get("mode")
    masked = []
    for where, st, role in stages(d):
        if role not in UB_ROLES or st.get("ub") != "off":
            continue
        if (where.startswith("review.pool") and mode != "risk") or (where.startswith("review.reviewers") and mode == "risk"):
            continue
        if role == "accepter" and not (d.get("accepter") or {}).get("enabled"):
            continue
        masked.append(("ревью " + str(st.get("focus"))) if role == "reviewer" else {"coder": "кодер", "accepter": "приёмщик"}[role])
    head = "UB вкл схемой" if base == "on" else "UB по прогону/репо"
    return head + (f" (без: {', '.join(masked)})" if masked else "")
