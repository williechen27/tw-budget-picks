"""
② 市場環境 Agent 使用：判斷大盤 Stage 與市場寬度，決定做多／觀望／偏空與投入比例。

規則（門檻 BREADTH 待回測後調整）：
    大盤 Stage 2 且 ≥ BREADTH 的股票在 Stage 2 → long（做多）
    大盤 Stage 4 且 ≥ BREADTH 的股票在 Stage 4 → short（偏空）
    若長期仍為 Stage 2 但出現急跌警示，方向仍為 long，投入比例降為 50%。
    其他                                         → neutral（觀望）

用法：
    python scripts/market_regime.py [--out 檔案]
"""
from __future__ import annotations

import argparse
import json
import urllib.request
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from common import EXPOSURE, connect_db, dump

BREADTH = 0.5
ACUTE_DROP_20D = -8.0       # 20 個交易日跌幅達 8% 以上
ACUTE_DROP_5D = -5.0        # 5 個交易日跌幅達 5% 以上
ALERT_EXPOSURE = 0.5        # 長期做多但短期急跌時，先降至半倉
STAGE_NAMES = {1: "Stage 1 打底", 2: "Stage 2 上升", 3: "Stage 3 做頭", 4: "Stage 4 下跌"}


def _fetch_twse_taiex_fallback() -> pd.DataFrame:
    """當 Yahoo ^TWII 無法下載時，向台灣證交所（TWSE）公開 API 抓取近 10 個月加權指數收盤價。"""
    rows = []
    now = datetime.now()
    for i in range(10, -1, -1):
        target = now.replace(day=1) - timedelta(days=28 * i)
        ym = target.strftime("%Y%m01")
        url = f"https://www.twse.com.tw/indicesReport/MI_5MINS_HIST?response=json&date={ym}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            for item in payload.get("data", []):
                parts = item[0].strip().split("/")
                if len(parts) == 3:
                    dt_str = f"{int(parts[0]) + 1911}-{parts[1]}-{parts[2]}"
                    close_val = float(item[4].replace(",", ""))
                    rows.append((dt_str, close_val))
        except Exception:
            continue

    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=["date", "close"]).drop_duplicates(subset=["date"])
    df["date"] = pd.to_datetime(df["date"])
    return df.sort_values("date").set_index("date")


def _load_0050_fallback() -> pd.DataFrame:
    """若證交所也無法連線，再嘗試從本機資料庫讀取 0050 收盤價作為最後備援。"""
    try:
        with connect_db() as conn:
            tables = [
                r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
            for table in tables:
                cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
                sym_col = next((c for c in cols if c in ("symbol", "code", "ticker", "stock_id")), None)
                date_col = next((c for c in cols if c in ("date", "trade_date", "dt")), None)
                close_col = next((c for c in cols if c in ("close", "adj_close", "price")), None)
                if sym_col and date_col and close_col:
                    df = pd.read_sql_query(
                        f"SELECT {date_col} AS date, {close_col} AS close FROM {table} "
                        f"WHERE {sym_col} IN ('0050', '0050.TW') ORDER BY {date_col}",
                        conn,
                    )
                    if len(df) >= 150:
                        df["date"] = pd.to_datetime(df["date"])
                        df["close"] = pd.to_numeric(df["close"], errors="coerce")
                        return df.dropna(subset=["close"]).set_index("date")
    except Exception:
        pass
    return pd.DataFrame()


def index_stage() -> dict:
    import tw_stage2_v5 as tw
    bench = tw.ParallelDownloader().download_index("^TWII")
    source = "^TWII"
    if bench.empty or len(bench) < 150:
        bench = _fetch_twse_taiex_fallback()
        source = "TWSE（證交所備援）"
    if bench.empty or len(bench) < 150:
        bench = _load_0050_fallback()
        source = "0050（本機備援）"
    if bench.empty or len(bench) < 150:
        return {"ok": False, "error": "無法下載加權指數"}

    c = bench["close"]
    ma150 = c.rolling(150).mean()
    ma20 = c.rolling(20).mean()
    ma60 = c.rolling(60).mean()
    slope = tw._calc_slope_series(ma150, 10)
    ma20_slope = tw._calc_slope_series(ma20, 5)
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
    chg5 = float(c.iloc[-1] / c.iloc[-6] - 1) if len(c) > 6 else None
    last_ma20 = float(ma20.iloc[-1]) if not np.isnan(ma20.iloc[-1]) else None
    last_ma60 = float(ma60.iloc[-1]) if not np.isnan(ma60.iloc[-1]) else None
    last_ma20_slope = (float(ma20_slope.iloc[-1])
                       if not np.isnan(ma20_slope.iloc[-1]) else None)
    return {
        "ok": True,
        "source": source,
        "date": c.index[-1].date().isoformat(),
        "close": round(last_c, 2),
        "ma150": round(last_m, 2),
        "ma150_slope": round(last_s, 4),
        "pct_vs_ma150": round((last_c / last_m - 1) * 100, 2),
        "change_20d_pct": None if chg20 is None else round(chg20 * 100, 2),
        "change_5d_pct": None if chg5 is None else round(chg5 * 100, 2),
        "ma20": None if last_ma20 is None else round(last_ma20, 2),
        "ma60": None if last_ma60 is None else round(last_ma60, 2),
        "pct_vs_ma20": (None if last_ma20 in (None, 0)
                        else round((last_c / last_ma20 - 1) * 100, 2)),
        "pct_vs_ma60": (None if last_ma60 in (None, 0)
                        else round((last_c / last_ma60 - 1) * 100, 2)),
        "ma20_slope": None if last_ma20_slope is None else round(last_ma20_slope, 4),
        "stage": stage,
        "stage_name": STAGE_NAMES.get(stage, "資料不足"),
    }


def risk_alert(index: dict, breadth: dict | None = None) -> tuple[bool, list[str]]:
    """判斷短期急跌，與長期 Stage 分開，避免把兩種訊號混為一談。"""
    if not index.get("ok"):
        return False, []
    change_20d = index.get("change_20d_pct")
    change_5d = index.get("change_5d_pct")
    pct_vs_ma20 = index.get("pct_vs_ma20")
    pct_vs_ma60 = index.get("pct_vs_ma60")
    ma20_slope = index.get("ma20_slope")
    reasons = []
    if change_20d is not None and change_20d <= ACUTE_DROP_20D:
        reasons.append(f"近 20 日下跌 {abs(change_20d):.1f}%")
    if change_5d is not None and change_5d <= ACUTE_DROP_5D:
        reasons.append(f"近 5 日下跌 {abs(change_5d):.1f}%")
    if (pct_vs_ma20 is not None and pct_vs_ma20 < 0
            and ma20_slope is not None and ma20_slope < 0):
        reasons.append("收盤跌破 MA20 且 MA20 斜率轉負")
    if pct_vs_ma60 is not None and pct_vs_ma60 < 0:
        reasons.append("收盤跌破 MA60")
    if breadth and breadth.get("pct_stage4", 0) >= 0.35:
        reasons.append(f"Stage 4 股票占 {breadth['pct_stage4']:.0%}")
    # 至少兩個短期訊號同時出現，避免單一波動日就降低投入。
    return len(reasons) >= 2, reasons


def classify_direction(index: dict, br: dict) -> tuple[str, float, str, bool, list[str]]:
    """回傳方向、投入比例、理由、急跌警示與警示理由。"""
    alert, alert_reasons = risk_alert(index, br)
    if not index.get("ok"):
        return "neutral", EXPOSURE["neutral"], "加權指數下載失敗，保守視為觀望", False, []
    source = index.get("source")
    src_note = f"（{source}）" if source and source != "^TWII" else ""
    if index["stage"] == 2 and br["pct_stage2"] >= BREADTH:
        exposure = ALERT_EXPOSURE if alert else EXPOSURE["long"]
        reason = f"大盤{src_note}在上升期，且 {br['pct_stage2']:.0%} 的股票在上升期"
        if alert:
            reason += "；但出現短期急跌警示，先降低投入比例"
        return "long", exposure, reason, alert, alert_reasons
    if index["stage"] == 4 and br["pct_stage4"] >= BREADTH:
        reason = f"大盤{src_note}在下跌期，且 {br['pct_stage4']:.0%} 的股票在下跌期"
        return "short", EXPOSURE["short"], reason, alert, alert_reasons
    reason = (f"大盤{src_note}為{index['stage_name']}，上升期股票占 {br['pct_stage2']:.0%}、"
              f"下跌期占 {br['pct_stage4']:.0%}，方向不明確")
    return "neutral", EXPOSURE["neutral"], reason, alert, alert_reasons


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

    direction, exposure, reason, alert, alert_reasons = classify_direction(idx, br)

    dump({
        "agent": "market",
        "index": idx,
        "breadth": br,
        "breadth_threshold": BREADTH,
        "risk_alert": alert,
        "risk_alert_reasons": alert_reasons,
        "risk_alert_thresholds": {
            "change_20d_pct": ACUTE_DROP_20D,
            "change_5d_pct": ACUTE_DROP_5D,
        },
        "direction": direction,
        "direction_label": {"long": "做多", "neutral": "觀望", "short": "偏空"}[direction],
        "exposure": exposure,
        "reason": reason,
    }, args.out)


if __name__ == "__main__":
    main()
