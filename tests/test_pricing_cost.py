"""Unit tests for prices.json formulas (cache read / write / input tiers)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.importers import _claude_row  # noqa: E402
from app.pricing import Prices  # noqa: E402

PRICES_PATH = ROOT / "prices.json"


class PricingCostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.p = Prices(PRICES_PATH)

    def test_claude_each_token_type(self) -> None:
        m = "claude-sonnet-5-5"
        self.assertAlmostEqual(self.p.claude_cost(m, 1_000_000, 0, 0, 0, 0), 2.0)
        self.assertAlmostEqual(self.p.claude_cost(m, 0, 1_000_000, 0, 0, 0), 2.5)
        self.assertAlmostEqual(self.p.claude_cost(m, 0, 0, 1_000_000, 0, 0), 4.0)
        self.assertAlmostEqual(self.p.claude_cost(m, 0, 0, 0, 1_000_000, 0), 0.2)
        self.assertAlmostEqual(self.p.claude_cost(m, 0, 0, 0, 0, 1_000_000), 10.0)

    def test_claude_5m_vs_1h_not_collapsed(self) -> None:
        m = "claude-sonnet-5-5"
        only_5m = self.p.claude_cost(m, 0, 1000, 0, 0, 0)
        only_1h = self.p.claude_cost(m, 0, 0, 1000, 0, 0)
        self.assertNotAlmostEqual(only_5m, only_1h)
        self.assertAlmostEqual(only_5m, 2.5 * 1000 / 1e6)
        self.assertAlmostEqual(only_1h, 4.0 * 1000 / 1e6)

    def test_claude_sonnet_45_1h_tier(self) -> None:
        """claude-4.5-sonnet must use 6.0/M for 1h writes, not single cache_write."""
        m = "claude-4.5-sonnet"
        self.assertAlmostEqual(self.p.claude_cost(m, 0, 0, 1_000_000, 0, 0), 6.0)
        self.assertAlmostEqual(self.p.claude_cost(m, 0, 1_000_000, 0, 0, 0), 3.75)

    def test_claude_unknown_model(self) -> None:
        self.assertIsNone(self.p.claude_cost("no-such-model-zz", 1, 1, 1, 1, 1))

    def test_cursor_in_cw_uses_cache_write_rate(self) -> None:
        """CSV 'Input (w/ Cache Write)' bills at cache_write for Claude models in Cursor."""
        m = "claude-4.5-sonnet"
        self.assertAlmostEqual(self.p.cursor_cost(m, 1_000_000, 0, 0, 0), 3.75)
        self.assertAlmostEqual(self.p.cursor_cost(m, 0, 1_000_000, 0, 0), 3.0)

    def test_prices_json_claude_tier_ratios(self) -> None:
        """Anthropic: cache_read=0.1×input, cache_write_5m=1.25×input, cache_write_1h=2×input (platform.claude.com/docs)."""
        for name, row in self.p.models.items():
            if not name.startswith("claude-") or row is None:
                continue
            inp = row["input"]
            self.assertAlmostEqual(row["cache_write_5m"], inp * 1.25, places=6, msg=name)
            self.assertAlmostEqual(row["cache_write_1h"], inp * 2.0, places=6, msg=name)
            self.assertAlmostEqual(row["cache_read"], inp * 0.1, places=6, msg=name)

    def test_cursor_each_token_type(self) -> None:
        m = "composer-2.5"
        self.assertAlmostEqual(self.p.cursor_cost(m, 1_000_000, 0, 0, 0), 0.5)
        self.assertAlmostEqual(self.p.cursor_cost(m, 0, 1_000_000, 0, 0), 0.5)
        self.assertAlmostEqual(self.p.cursor_cost(m, 0, 0, 1_000_000, 0), 0.2)
        self.assertAlmostEqual(self.p.cursor_cost(m, 0, 0, 0, 1_000_000), 2.5)

    def test_cursor_unknown_model(self) -> None:
        self.assertIsNone(self.p.cursor_cost("unknown-model-xyz", 1, 1, 1, 1))

    def test_claude_row_reconciles_cache_creation_split(self) -> None:
        o = {
            "type": "assistant",
            "timestamp": "2026-11-22T12:00:00Z",
            "message": {
                "id": "msg-test",
                "model": "claude-sonnet-5-5",
                "usage": {
                    "input_tokens": 3,
                    "cache_creation_input_tokens": 100,
                    "cache_read_input_tokens": 0,
                    "output_tokens": 1,
                    "cache_creation": {"ephemeral_5m_input_tokens": 30, "ephemeral_1h_input_tokens": 20},
                },
            },
        }
        row = _claude_row(o, "proj", "test.jsonl")
        assert row is not None
        _mid, _rid, _ts, _sess, _pd, _cwd, _br, _model, _sc, inp, cw, w5, w1, cr, out, _th, _src = row
        self.assertEqual((inp, cw, w5, w1), (3, 100, 80, 20))


class PricingImportCursorCsvTests(unittest.TestCase):
    def test_cursor_csv_column_mapping(self) -> None:
        import sqlite3

        from app.db import SCHEMA
        from app.importers import import_cursor_csv

        sample = (
            "Date,Cloud Agent ID,Automation ID,Kind,Model,Max Mode,"
            "Input (w/ Cache Write),Input (w/o Cache Write),Cache Read,Output Tokens,Total Tokens,Cost\n"
            '"2026-11-18T08:00:00.000Z","","","Included","composer-2.5","No","100","200","300","400","1000","Free"\n'
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "usage-events-test.csv"
            p.write_text(sample, encoding="utf-8")
            con = sqlite3.connect(":memory:")
            con.executescript(SCHEMA)
            import_cursor_csv(con, [str(p)])
            row = con.execute("SELECT in_cw, in_nocw, cache_r, out FROM cursor_rows").fetchone()
            self.assertEqual(row, (100, 200, 300, 400))


if __name__ == "__main__":
    unittest.main()