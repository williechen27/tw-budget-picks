"""指定標的分析的無網路單元測試。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import analyze_symbol  # noqa: E402


class TestSymbolInput(unittest.TestCase):
    def test_normalize_keeps_leading_zero(self):
        self.assertEqual(analyze_symbol.normalize_symbol(" 0050 "), "0050")

    def test_invalid_symbol_is_rejected(self):
        with self.assertRaises(ValueError):
            analyze_symbol.normalize_symbol("台積電")

    def test_budget_must_be_positive(self):
        with self.assertRaises(ValueError):
            analyze_symbol.run("2330", 0)


class TestSymbolCalculation(unittest.TestCase):
    def test_stage_two_candidate_has_order_and_stop_loss(self):
        candidate = {
            "type": "stock", "code": "2330", "name": "台積電",
            "industry": "半導體", "close": 100.0, "stage": 2,
            "s2score": 58.0, "reasons": ["站在均線之上"],
        }
        result = analyze_symbol.analyze_candidate(candidate, 30_000)
        self.assertTrue(result["recommendation"]["eligible"])
        self.assertIsNotNone(result["order"])
        self.assertEqual(result["order"]["stop_price"], 92.0)

    def test_non_stage_two_is_not_recommended(self):
        candidate = {
            "type": "stock", "code": "2330", "name": "台積電",
            "industry": "半導體", "close": 2_000.0, "stage": 4,
            "s2score": 20.0, "reasons": [],
        }
        result = analyze_symbol.analyze_candidate(candidate, 1_000)
        self.assertFalse(result["recommendation"]["eligible"])
        self.assertIsNone(result["order"])
        self.assertTrue(any("不是 Stage 2" in w for w in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
