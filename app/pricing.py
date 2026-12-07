"""Model price lookup (USD per 1M tokens) and cost formulas. Unknown model -> None (UI: 'нет цены')."""
from __future__ import annotations

import json
from pathlib import Path


class Prices:
    def __init__(self, path: Path):
        self.path = path
        self.reload()

    def reload(self) -> None:
        d = json.loads(self.path.read_text(encoding="utf-8"))
        self.models: dict = d.get("models", {})
        self.alt_if_fast: dict = d.get("alt_if_fast", {})
        self.assumptions: list = d.get("_assumptions", [])
        self._cache: dict = {}

    def get(self, model: str | None) -> dict | None:
        if not model:
            return None
        if model in self._cache:
            return self._cache[model]
        p = self.models.get(model)
        if p is None:
            best = ""
            for k in self.models:
                if model.startswith(k) and len(k) > len(best):
                    best = k
            p = self.models.get(best) if best else None
        self._cache[model] = p
        return p

    @staticmethod
    def _usd_per_m(p: dict, *keys: str) -> float:
        """First present price key wins; else fall back to input (legacy rows without cache_write tiers)."""
        for k in keys:
            if k in p and p[k] is not None:
                return p[k]
        return p["input"]

    def claude_cost(self, model, inp, w5, w1h, cr, out) -> float | None:
        p = self.get(model)
        if not p:
            return None
        w5p = self._usd_per_m(p, "cache_write_5m", "cache_write")
        w1p = self._usd_per_m(p, "cache_write_1h", "cache_write")
        return (inp * p["input"] + w5 * w5p + w1h * w1p + cr * p["cache_read"] + out * p["output"]) / 1e6

    def cursor_cost(self, model, in_cw, in_nocw, cr, out) -> float | None:
        """Cursor CSV: in_nocw @ input; in_cw @ cache_write or cache_write_5m when set, else input (_assumptions)."""
        p = self.get(model)
        if not p:
            return None
        cw = p.get("cache_write")
        if cw is None:
            cw = p.get("cache_write_5m")
        if cw is None:
            cw = p["input"]
        return (in_cw * cw + in_nocw * p["input"] + cr * p["cache_read"] + out * p["output"]) / 1e6

    def cursor_cost_alt(self, model, in_cw, in_nocw, cr, out) -> float | None:
        alt = self.alt_if_fast.get(model)
        return self.cursor_cost(alt, in_cw, in_nocw, cr, out) if alt else self.cursor_cost(model, in_cw, in_nocw, cr, out)