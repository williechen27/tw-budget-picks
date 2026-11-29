"""TPEx 籌碼轉換測試：使用假回應，不連線。"""
from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

import tw_official as official  # noqa: E402


def table(fields, data):
    return {"tables": [{"fields": fields, "data": data}], "stat": "ok"}


class TestTpexChips(unittest.TestCase):
    def test_margin_converts_previous_and_current_balances(self):
        fields = ["代號", "名稱", "前資餘額(張)", "資買", "資賣", "現償",
                  "資餘額", "資屬證金", "資使用率(%)", "資限額", "前券餘額(張)",
                  "券賣", "券買", "券償", "券餘額", "券屬證金", "券使用率(%)",
                  "券限額", "資券相抵(張)", "備註"]
        values = ["5347", "世界", "100", "5", "10", "0", "95", "0", "0", "1000",
                  "20", "0", "1", "0", "19", "0", "0", "1000", "0", ""]
        with patch.object(official, "_post_json", return_value=table(fields, [values])):
            result = official.tpex_margin(date(2026, 11, 27))
        self.assertEqual(result.iloc[0]["code"], "5347")
        self.assertEqual(result.iloc[0]["margin_change"], -5)
        self.assertEqual(result.iloc[0]["short_change"], -1)

    def test_institutional_merges_foreign_and_trust_buy_sell_pages(self):
        qfii_fields = ["排行", "代號", "名稱", "買進", "賣出", "買賣超(張數)",
                       "買進", "賣出", "買賣超(張數)", "買進", "賣出", "買賣超(張數)"]
        sitc_fields = ["排行", "代號", "名稱", "買進", "賣出", "買賣超(張數)"]
        responses = {
            "qfiiStat": table(qfii_fields, [["1", "5347", "世界", "10", "2", "8", "0", "0", "0", "10", "2", "8"]]),
            "sitcStat": table(sitc_fields, [["1", "5347", "世界", "5", "1", "4"]]),
        }

        def fake_post(url, data):
            return responses[url.rsplit("/", 1)[-1]]

        with patch.object(official, "_post_json", side_effect=fake_post):
            result = official.tpex_institutional(date(2026, 11, 27))
        self.assertEqual(result.iloc[0]["code"], "5347")
        self.assertEqual(result.iloc[0]["foreign_net"], 8000)
        self.assertEqual(result.iloc[0]["trust_net"], 4000)
        self.assertEqual(result.iloc[0]["inst_net"], 12000)


if __name__ == "__main__":
    unittest.main()
