"""
⑤ 審核解說（規則版）：不需要 AI，依 JSON 結果產生白話解說 review.md。

report.py 找不到 review.md 時會自動呼叫這支程式；
也可以手動執行，或改用自己寫的解說覆蓋 review.md。

用法：
    python scripts/explain.py --run-dir output/skill_runs/<時間> [--max-loss-pct 10]
"""
from __future__ import annotations

import argparse
from pathlib import Path

from common import industry_group, load

SELL_RULES = [
    "收盤跌到**停損價**就全部賣出。",
    "賺到 **30%** 先賣一半，剩下的繼續抱。",
    "賺超過 15% 之後，從最高點回落 **8%** 就全部賣出。",
    "股票轉成 **Stage 4（下跌期）** 就全部賣出。",
    "持有 **90 天**獲利還不到 5%，就出場換別檔。",
]


def build(run: Path, max_loss_pct: float | None) -> str:
    data, market = load(run / "data.json"), load(run / "market.json")
    picks, alloc = load(run / "picks.json"), load(run / "alloc.json")
    orders, t = alloc["orders"], alloc["totals"]
    idx = market.get("index", {})
    pick_by_code = {c["code"]: c for c in picks.get("stocks", []) + picks.get("etfs", [])
                    + picks.get("inverse", [])}

    lines = ["## 一句話結論", ""]
    label = market["direction_label"]
    if orders:
        lines.append(f"大盤方向為**{label}**：建議投入約 {t['invested']:,} 元，"
                     f"保留 {t['cash_left']:,} 元現金；{len(orders)} 檔全部停損最多虧 "
                     f"{t['max_loss_if_all_stopped']:,} 元（預算的 {t['max_loss_pct_of_budget']}%）。")
    else:
        lines.append(f"大盤方向為**{label}**：這次不建議買進，預算 {alloc['budget']:,.0f} 元全部保留現金。")

    lines += ["", "## 為什麼這樣配置", ""]
    lines.append(f"- **大盤**：{market['reason']}。加權指數 {idx.get('close', '-')}，"
                 f"距 150 日均線 {idx.get('pct_vs_ma150', '-')}%，近 20 日 {idx.get('change_20d_pct', '-')}%。")
    if market.get("risk_alert"):
        alert_text = "、".join(market.get("risk_alert_reasons", [])) or "短期波動加劇"
        lines.append(f"- **短期風險警示**：{alert_text}。這不是長期 Stage 改判，"
                     "但系統會先降低投入比例。")
    if market["direction"] == "neutral":
        lines.append("- **觀望**代表方向不明確，所以只投入一半預算，另一半留著等更清楚的機會。")
    for o in orders:
        chip = [r for r in o["reasons"] if "三大法人" in r or "融資" in r]
        tech = [r for r in o["reasons"] if r not in chip]
        reasons = "；".join(tech[:2] + chip) if o["reasons"] else "依規則選入"
        role = {"core": "核心", "satellite": "衛星", "etf": "ETF", "inverse": "反向 ETF"}.get(o["role"], "")
        lines.append(f"- **{o['code']} {o['name']}**（{role}）：{reasons}。")
    if any(o["role"] == "core" for o in orders):
        lines.append("- 核心 ETF 追蹤整個大盤，用來分散風險；衛星個股才是用選股規則挑出來的。")

    lines += ["", "## 什麼時候要賣", ""]
    lines += [f"- {r}" for r in SELL_RULES]
    if any(o["role"] == "inverse" for o in orders):
        lines.append("- 反向 ETF：最多持有 **20 個交易日**；大盤轉回 Stage 1 或 2 就出場。")

    concerns = []
    if data.get("issues"):
        concerns += [f"資料：{x}" for x in data["issues"]]
    for o in orders:
        c = pick_by_code.get(o["code"], {})
        hist = c.get("stage_last5", [])
        if hist and any(s != 2 for s in hist):
            concerns.append(f"{o['name']} 最近 5 天曾不在上升期，剛回到上升期，有可能是假突破。")
        if (c.get("pct_vs_ma150") or 0) > 15:
            concerns.append(f"{o['name']} 股價離 150 日均線超過 15%，有追高風險。")
        if (c.get("pct_vs_ma150") or 0) < 0:
            concerns.append(f"{o['name']} 目前在 150 日均線之下，屬於長期持有的核心部位，不是看好短線反彈。")
        if any("MACD 動能轉弱" in r for r in c.get("reasons", [])):
            concerns.append(f"{o['name']} 的 MACD 動能正在轉弱，短線可能還會震盪。")
    groups = [industry_group(o.get("industry", "")) for o in orders if o["role"] == "satellite"]
    for g in set(groups):
        if groups.count(g) >= 2:
            concerns.append(f"衛星個股中有 {groups.count(g)} 檔屬於「{g}」，產業集中。")
    if max_loss_pct is not None and t["max_loss_pct_of_budget"] > max_loss_pct:
        concerns.append(f"全部停損的虧損（{t['max_loss_pct_of_budget']}%）超過你可承受的 {max_loss_pct}%。")
    concerns += alloc.get("warnings", [])
    concerns.append("這套方法在回測中報酬略勝 0050，主要優勢是跌得比較少；但回測有存活者偏差，"
                    "實際可能較差。勝率不到一半，一定要守停損。")

    lines += ["", "## 要注意的地方", ""]
    lines += [f"- {c}" for c in dict.fromkeys(concerns)]
    return "\n".join(lines) + "\n"


def write_review(run: Path, max_loss_pct: float | None = None) -> Path:
    out = run / "review.md"
    out.write_text(build(run, max_loss_pct), encoding="utf-8")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--max-loss-pct", type=float, default=None)
    args = ap.parse_args()
    print(write_review(Path(args.run_dir), args.max_loss_pct))


if __name__ == "__main__":
    main()
