"""
② 市場環境 Agent 使用：判斷大盤 Stage 與市場寬度，決定做多／觀望／偏空與投入比例。

規則（門檻 BREADTH 待回測後調整）：
    大盤 Stage 2 且 ≥ BREADTH 的股票在 Stage 2 → long（做多）
    大盤 Stage 4 且 ≥ BREADTH 的股票在 Stage 4 → short（偏空）
    其他                                         → neutral（觀望）

用法：
    python scripts/market_regime.py [--out 檔案]
"""
from __future__ import annotations

import argparse

import numpy as np

from common import EXPOSURE, connect_db, dump

BREADTH = 0.5
STAGE_NAMES = {1: "Stage 1 打底", 2: "Stage 2 上升", 3: "Stage 3 做頭", 4: "Stage 4 下跌"}


def index_stage() -> dict:
    import tw_stage2_v5 as tw
    bench = tw.ParallelDownloader().download_index("^TWII")
    if bench.empty:
        return {"ok": False, "error": "無法下載加權指數"}
    c = bench["close"]
    ma150 = c.rolling(150).mean()
    slope = tw._calc_slope_series(ma150, 10)
    last_c, last_m, last_s = float(c.iloc[-1]), float(ma150.iloc[-1]), float(slope.iloc[-1])
    if np.isnan(last_m):
        stage = 0
    elif last_c > last_m and last_s > 0.02:
        stage = 2
    elif last_c > last_m:
        stage = 3
    elif last_s < -0.02:
        stage = 4
    else:
        stage = 1
    chg20 = float(c.iloc[-1] / c.iloc[-21] - 1) if len(c) > 21 else None
    return {
        "ok": True,
        "date": c.index[-1].date().isoformat(),
        "close": round(last_c, 2),
        "ma150": round(last_m, 2),
        "ma150_slope": round(last_s, 4),
        "pct_vs_ma150": round((last_c / last_m - 1) * 100, 2),
        "change_20d_pct": None if chg20 is None else round(chg20 * 100, 2),
        "stage": stage,
        "stage_name": STAGE_NAMES.get(stage, "資料不足"),
    }


def breadth() -> dict:
    with connect_db() as conn:
        d = conn.execute("SELECT MAX(date) FROM indicators").fetchone()[0]
        rows = conn.execute(
            "SELECT stage, COUNT(*) FROM indicators WHERE date=? GROUP BY stage", (d,)
        ).fetchall()
    total = sum(n for _, n in rows) or 1
    counts = {int(s): n for s, n in rows}
    return {
        "date": d,
        "total": total,
        "counts": {STAGE_NAMES.get(s, str(s)): counts.get(s, 0) for s in (1, 2, 3, 4)},
        "pct_stage2": round(counts.get(2, 0) / total, 3),
        "pct_stage4": round(counts.get(4, 0) / total, 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    args = ap.parse_args()

    idx = index_stage()
    br = breadth()

    if not idx.get("ok"):
        direction, reason = "neutral", "加權指數下載失敗，保守視為觀望"
    elif idx["stage"] == 2 and br["pct_stage2"] >= BREADTH:
        direction = "long"
        reason = f"大盤在上升期，且 {br['pct_stage2']:.0%} 的股票在上升期"
    elif idx["stage"] == 4 and br["pct_stage4"] >= BREADTH:
        direction = "short"
        reason = f"大盤在下跌期，且 {br['pct_stage4']:.0%} 的股票在下跌期"
    else:
        direction = "neutral"
        reason = (f"大盤為{idx['stage_name']}，上升期股票占 {br['pct_stage2']:.0%}、"
                  f"下跌期占 {br['pct_stage4']:.0%}，方向不明確")

    dump({
        "agent": "market",
        "index": idx,
        "breadth": br,
        "breadth_threshold": BREADTH,
        "direction": direction,
        "direction_label": {"long": "做多", "neutral": "觀望", "short": "偏空"}[direction],
        "exposure": EXPOSURE[direction],
        "reason": reason,
    }, args.out)


if __name__ == "__main__":
    main()
