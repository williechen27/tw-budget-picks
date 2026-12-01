"""
核心計算的單元測試：手續費、升降單位、停損價、零股拆單、預算配置、文字理由、資料日期。

執行（在專案根目錄）：
    python -m unittest discover tests -v

不需要網路、不需要資料庫；修改 scripts/ 或 tw_official.py 後請先跑一次。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

import allocate  # noqa: E402
import common  # noqa: E402
import data_check  # noqa: E402
import market_regime  # noqa: E402
import pick  # noqa: E402
import tw_official  # noqa: E402


def stock(code, close, industry="電子", type_="stock", **kw):
    return {"type": type_, "code": code, "name": f"名稱{code}", "close": close,
            "industry": industry, "reasons": [], **kw}


class TestFeesAndTicks(unittest.TestCase):
    def test_min_fee_odd_and_board(self):
        self.assertEqual(common.calc_fee(1_000, odd_lot=True), common.MIN_FEE_ODD)
        self.assertEqual(common.calc_fee(1_000, odd_lot=False), common.MIN_FEE_BOARD)

    def test_fee_rate_above_minimum(self):
        self.assertEqual(common.calc_fee(1_000_000, odd_lot=False), 1425)

    def test_stock_tick_sizes(self):
        cases = {9.99: 0.01, 10: 0.05, 49.9: 0.05, 50: 0.1, 100: 0.5, 999: 1.0, 1000: 5.0}
        for price, tick in cases.items():
            self.assertEqual(allocate.tick_size(price, is_etf=False), tick, price)

    def test_etf_tick_sizes(self):
        self.assertEqual(allocate.tick_size(49.9, is_etf=True), 0.01)
        self.assertEqual(allocate.tick_size(50, is_etf=True), 0.05)

    def test_stop_price_is_8pct_rounded_down_to_tick(self):
        self.assertEqual(allocate.stop_price(90.3, is_etf=True), 83.05)    # 83.076 → 83.05
        self.assertEqual(allocate.stop_price(2230, is_etf=False), 2050.0)  # 2051.6 → 2050
        for p in (11.71, 45.7, 699.0, 2150.0):
            sp = allocate.stop_price(p, is_etf=False)
            self.assertLessEqual(sp, p * (1 - common.STOP_LOSS) + 1e-9)


class TestBuildOrder(unittest.TestCase):
    def test_splits_lots_and_odd_shares_within_budget(self):
        o = allocate.build_order(stock("1234", 100.0), 150_000, "satellite")
        self.assertEqual((o["lots"], o["odd_shares"]), (1, 497))
        self.assertEqual(o["qty"], o["lots"] * 1000 + o["odd_shares"])
        self.assertLessEqual(o["total_paid"], 150_000)
        self.assertIn("1 張", o["order_note"])
        self.assertIn("497 股零股", o["order_note"])

    def test_cannot_afford_one_share(self):
        self.assertIsNone(allocate.build_order(stock("2330", 2000.0), 1_000, "satellite"))

    def test_max_loss_includes_costs(self):
        o = allocate.build_order(stock("2891", 65.9), 10_000, "satellite")
        price_drop = o["qty"] * (o["price"] - o["stop_price"])
        self.assertGreater(o["max_loss_if_stopped"], price_drop)        # 另外加上手續費與稅
        self.assertLess(o["max_loss_if_stopped"], price_drop + 100)

    def test_etf_uses_lower_tax(self):
        s = allocate.build_order(stock("A", 50.0), 50_000, "satellite")
        e = allocate.build_order(stock("B", 50.0, type_="etf"), 50_000, "etf")
        self.assertLess(e["max_loss_if_stopped"], s["max_loss_if_stopped"])


class TestAllocatePool(unittest.TestCase):
    def test_industry_cap_uses_industry_groups(self):
        cands = [stock("A", 50, "銀行"), stock("B", 50, "金融"), stock("C", 50, "航空")]
        skipped = []
        orders = allocate.allocate_pool(cands, 20_000, 2, "satellite", common.INDUSTRY_CAP, skipped)
        self.assertEqual([o["code"] for o in orders], ["A", "C"])
        self.assertEqual(skipped[0]["code"], "B")
        self.assertIn("同產業", skipped[0]["reason"])

    def test_skips_unaffordable_and_fills_next(self):
        cands = [stock("X", 3000), stock("Y", 30, "食品")]
        skipped = []
        orders = allocate.allocate_pool(cands, 2_000, 1, "satellite", None, skipped)
        self.assertEqual([o["code"] for o in orders], ["Y"])
        self.assertEqual(skipped[0]["code"], "X")

    def test_holdings_by_budget(self):
        self.assertEqual(common.holdings_for_budget(5_000), (1, 2))
        self.assertEqual(common.holdings_for_budget(30_000), (2, 4))
        self.assertEqual(common.holdings_for_budget(100_000), (4, 6))
        self.assertEqual(common.holdings_for_budget(1_000_000), (6, 10))


class TestAllocateCli(unittest.TestCase):
    """用假資料跑 allocate.py，檢查不同方向下的整體行為。"""

    def run_alloc(self, direction, want_short=False, budget=30_000, mode="mixed"):
        exposure = common.EXPOSURE[direction]
        core = stock("0050", 90.0, "ETF-core", type_="etf", etf_kind="core")
        picks = {"mode": mode, "direction": direction, "want_short": want_short,
                 "stocks": [stock("2891", 65.9, "金融"), stock("2618", 45.7, "航空"),
                            stock("2379", 699.0, "半導體")],
                 "etfs": [core],
                 "inverse": [stock("00632R", 11.7, "ETF-inverse", type_="etf")]}
        with tempfile.TemporaryDirectory() as d:
            m, p = Path(d, "m.json"), Path(d, "p.json")
            m.write_text(json.dumps({"exposure": exposure}), encoding="utf-8")
            p.write_text(json.dumps(picks), encoding="utf-8")
            out = subprocess.run([sys.executable, str(ROOT / "scripts/allocate.py"),
                                  "--budget", str(budget), "--market", str(m), "--picks", str(p)],
                                 capture_output=True, text=True, check=True,
                                 encoding="utf-8", env=common.UTF8_ENV).stdout
        return json.loads(out)

    def test_neutral_invests_about_half(self):
        a = self.run_alloc("neutral")
        self.assertLessEqual(a["totals"]["invested"], 15_000)
        self.assertGreater(a["totals"]["invested"], 13_000)
        self.assertEqual(a["orders"][0]["role"], "core")

    def test_long_invests_nearly_all(self):
        a = self.run_alloc("long")
        self.assertGreater(a["totals"]["invested"], 27_000)
        self.assertLessEqual(a["totals"]["invested"], 30_000)

    def test_short_without_consent_stays_in_cash(self):
        a = self.run_alloc("short")
        self.assertEqual(a["orders"], [])
        self.assertEqual(a["totals"]["cash_left"], 30_000)

    def test_short_with_consent_caps_inverse_etf(self):
        a = self.run_alloc("short", want_short=True)
        self.assertEqual([o["code"] for o in a["orders"]], ["00632R"])
        self.assertLessEqual(a["totals"]["invested"], 30_000 * common.SHORT_MAX_RATIO)
        self.assertEqual(a["orders"][0]["max_hold_days"], common.SHORT_MAX_HOLD_DAYS)
        self.assertEqual(len(a["orders"][0]["exit_conditions"]), 2)


class TestMarketRiskAlert(unittest.TestCase):
    def test_long_direction_reduces_exposure_during_acute_drop(self):
        index = {
            "ok": True, "stage": 2, "stage_name": "Stage 2 上升",
            "change_20d_pct": -10.0, "change_5d_pct": -6.0,
            "pct_vs_ma20": -2.0, "pct_vs_ma60": -3.0, "ma20_slope": -0.5,
        }
        breadth = {"pct_stage2": 0.6, "pct_stage4": 0.4}
        direction, exposure, reason, alert, reasons = market_regime.classify_direction(index, breadth)
        self.assertEqual(direction, "long")
        self.assertEqual(exposure, market_regime.ALERT_EXPOSURE)
        self.assertTrue(alert)
        self.assertTrue(reasons)
        self.assertIn("急跌", reason)

    def test_single_decline_does_not_trigger_alert(self):
        index = {
            "ok": True, "stage": 2, "stage_name": "Stage 2 上升",
            "change_20d_pct": -8.5, "change_5d_pct": 1.0,
            "pct_vs_ma20": 1.0, "pct_vs_ma60": 2.0, "ma20_slope": 0.2,
        }
        breadth = {"pct_stage2": 0.6, "pct_stage4": 0.1}
        _, exposure, _, alert, _ = market_regime.classify_direction(index, breadth)
        self.assertFalse(alert)
        self.assertEqual(exposure, common.EXPOSURE["long"])


class TestReasons(unittest.TestCase):
    def test_below_ma150_wording(self):
        text = " ".join(pick.reasons_for({"pct_vs_ma150": -12.2}))
        self.assertIn("低於 150 日均線 12.2%", text)
        self.assertNotIn("高於", text)

    def test_index_etf_hides_relative_strength(self):
        r = {"rs_vs_high": -0.9, "pct_vs_ma150": 5}
        self.assertTrue(any("相對強度" in x for x in pick.reasons_for(r)))
        self.assertFalse(any("相對強度" in x for x in pick.reasons_for(r, show_rs=False)))

    def test_chip_reason(self):
        text = pick.chip_reason({"inst_date": "2026-11-25", "inst_net_lots": -1494,
                                 "margin_date": "2026-11-24", "margin_change_lots": 579})
        self.assertIn("賣超 1,494 張", text)
        self.assertIn("增加 579 張", text)
        self.assertIsNone(pick.chip_reason({}))

    def test_tpex_chip_reason_is_explicit_about_available_data(self):
        text = pick.chip_reason({"market": "上櫃", "inst_date": "2026-11-25",
                                 "inst_net_lots": 12})
        self.assertIn("外資及陸資＋投信", text)
        self.assertNotIn("三大法人", text)


class TestDates(unittest.TestCase):
    def test_expected_trading_date(self):
        f = data_check.expected_trading_date
        self.assertEqual(f(datetime(2026, 11, 27, 10, 0)), date(2026, 11, 26))  # 週五盤中 → 週四
        self.assertEqual(f(datetime(2026, 11, 27, 15, 0)), date(2026, 11, 27))  # 週五收盤後
        self.assertEqual(f(datetime(2026, 11, 28, 10, 0)), date(2026, 11, 27))  # 週六 → 週五
        self.assertEqual(f(datetime(2026, 11, 30, 9, 0)), date(2026, 11, 27))   # 週一盤前 → 上週五


class TestOfficialHelpers(unittest.TestCase):
    def test_num_parsing(self):
        self.assertEqual(tw_official._num("1,234.50"), 1234.5)
        for s in ("--", "", None, "X"):
            self.assertIsNone(tw_official._num(s))

    def test_append_bar_replaces_same_day(self):
        idx = pd.to_datetime(["2026-11-24", "2026-11-25"])
        base = pd.DataFrame({"open": [1, 2], "high": [1, 2], "low": [1, 2],
                             "close": [1.0, 2.0], "volume": [10, 20]}, index=idx)
        bar = {"open": 3, "high": 3, "low": 3, "close": 3.0, "volume": 30}
        out = tw_official.append_bar(base, date(2026, 11, 25), bar)
        self.assertEqual(len(out), 2)
        self.assertEqual(out["close"].iloc[-1], 3.0)
        out2 = tw_official.append_bar(base, date(2026, 11, 26), bar)
        self.assertEqual(len(out2), 3)


if __name__ == "__main__":
    unittest.main()
