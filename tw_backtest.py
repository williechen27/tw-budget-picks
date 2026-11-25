"""
選股回測：以 output/tw_report_*.csv（持續入榜最終推薦名單）為準，
比對推薦日之後 5 / 10 / 20 個交易日的報酬，並與加權指數(^TWII)同期報酬比較。

用法：
    python tw_backtest.py                # 印出彙總報告 + 存檔到 output/backtest_*.csv
"""
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

OUTPUT_DIR = Path("output")
DB_PATH = OUTPUT_DIR / "tw_weinstein.db"
HOLD_DAYS = [5, 10, 20]


def load_picks() -> pd.DataFrame:
    files = sorted(OUTPUT_DIR.glob("tw_report_*.csv"))
    if not files:
        raise SystemExit("找不到 output/tw_report_*.csv，沒有選股結果可回測")
    frames = [pd.read_csv(f, encoding="utf-8-sig") for f in files]
    picks = pd.concat(frames, ignore_index=True)
    picks["日期"] = pd.to_datetime(picks["日期"])
    # 舊版主程式的上櫃代號多了尾碼 "O"（如 "8299O"），統一成正確代號
    picks["代號"] = picks["代號"].astype(str).str.replace(r"^(\d+)O$", r"\1", regex=True)
    return picks.sort_values(["日期", "代號"]).reset_index(drop=True)


def load_indicator_prices() -> dict[str, pd.DataFrame]:
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql("SELECT code, date, close, stage FROM indicators", conn)
    conn.close()
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values(["code", "date"]).reset_index(drop=True)
    return {code: g.reset_index(drop=True) for code, g in df.groupby("code")}


def get_db_last_date() -> pd.Timestamp:
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT MAX(date) FROM indicators").fetchone()
    conn.close()
    if not row or not row[0]:
        raise SystemExit("資料庫 indicators 表沒有任何資料，無法決定大盤截止日")
    return pd.Timestamp(row[0])


def load_benchmark(start: pd.Timestamp, last_final: pd.Timestamp) -> pd.Series:
    try:
        raw = yf.download("^TWII", start=start - pd.Timedelta(days=5), progress=False)["Close"]
    except Exception as e:
        raise SystemExit(f"下載大盤(^TWII)資料失敗（可能無網路或被限流）：{e}") from e
    if raw is None or raw.empty:
        raise SystemExit("下載大盤(^TWII)資料失敗：yfinance 回傳空資料（可能無網路或被限流）")
    if isinstance(raw, pd.DataFrame):
        raw = raw.iloc[:, 0]
    raw.index = pd.to_datetime(raw.index)
    if raw.index.tz is not None:
        raw.index = raw.index.tz_localize(None)
    bench = raw.sort_index().dropna()
    if bench.empty:
        raise SystemExit("下載大盤(^TWII)資料失敗：資料全為空值")
    # 大盤截止日對齊資料庫股價最後定案日（indicators 表 MAX(date)），
    # 避免用到當日還在跳動、尚未定案的指數
    return bench[bench.index <= max(last_final, bench.index.min())]


def bench_forward_return(bench: pd.Series, entry_date: pd.Timestamp, n: int):
    pos = bench.index.searchsorted(entry_date)
    if pos >= len(bench) or bench.index[pos] != entry_date:
        # 找不到剛好同一天的指數收盤，往前取最近一個交易日
        pos = bench.index.searchsorted(entry_date, side="right") - 1
        if pos < 0:
            return np.nan
    target = pos + n
    if target >= len(bench):
        return np.nan
    return (bench.iloc[target] - bench.iloc[pos]) / bench.iloc[pos] * 100


def build_detail(picks: pd.DataFrame, prices: dict, bench: pd.Series) -> pd.DataFrame:
    rows = []
    for _, r in picks.iterrows():
        code, d = r["代號"], r["日期"]
        rec = {
            "推薦日": d.date().isoformat(),
            "代號": code,
            "名稱": r["名稱"],
            "市場": r["市場"],
            "均分": r["均分"],
            "進場收盤": r["收盤"],
        }
        g = prices.get(code)
        i0 = None
        if g is not None:
            hit = g.index[g["date"] == d]
            if len(hit):
                i0 = hit[0]
        for n in HOLD_DAYS:
            stock_ret = stage_n = np.nan
            if i0 is not None:
                i_n = i0 + n
                if i_n < len(g):
                    entry_close = g.loc[i0, "close"]
                    fut = g.loc[i_n]
                    stock_ret = (fut["close"] - entry_close) / entry_close * 100
                    stage_n = fut["stage"]
            bench_ret = bench_forward_return(bench, d, n)
            rec[f"股票報酬_{n}D%"] = round(stock_ret, 2) if pd.notna(stock_ret) else np.nan
            rec[f"大盤報酬_{n}D%"] = round(bench_ret, 2) if pd.notna(bench_ret) else np.nan
            rec[f"超額報酬_{n}D%"] = (
                round(stock_ret - bench_ret, 2) if pd.notna(stock_ret) and pd.notna(bench_ret) else np.nan
            )
            rec[f"Stage_{n}D"] = stage_n
        rows.append(rec)
    return pd.DataFrame(rows)


def summarize(detail: pd.DataFrame) -> pd.DataFrame:
    out = []
    for n in HOLD_DAYS:
        col = f"股票報酬_{n}D%"
        excess_col = f"超額報酬_{n}D%"
        stage_col = f"Stage_{n}D"
        mature = detail[detail[col].notna()]
        total = len(mature)
        if total == 0:
            out.append({"持有天數": n, "樣本數": 0, "勝率%": np.nan, "平均報酬%": np.nan,
                        "平均大盤報酬%": np.nan, "平均超額報酬%": np.nan,
                        "贏過大盤比例%": np.nan, "仍為Stage2比例%": np.nan})
            continue
        win_rate = (mature[col] > 0).mean() * 100
        avg_ret = mature[col].mean()
        avg_bench = mature[f"大盤報酬_{n}D%"].mean()
        avg_excess = mature[excess_col].mean()
        beat_bench = (mature[excess_col] > 0).mean() * 100
        stage2_rate = (mature[stage_col] == 2).mean() * 100
        out.append({
            "持有天數": n, "樣本數": total,
            "勝率%": round(win_rate, 1),
            "平均報酬%": round(avg_ret, 2),
            "平均大盤報酬%": round(avg_bench, 2),
            "平均超額報酬%": round(avg_excess, 2),
            "贏過大盤比例%": round(beat_bench, 1),
            "仍為Stage2比例%": round(stage2_rate, 1),
        })
    return pd.DataFrame(out)


def main():
    picks = load_picks()
    n_dates = picks["日期"].nunique()
    print(f"讀取到 {len(picks)} 筆選股紀錄，共 {n_dates} 個推薦日"
          f"（{picks['日期'].min().date()} ~ {picks['日期'].max().date()}）")

    prices = load_indicator_prices()
    db_last_date = get_db_last_date()
    bench = load_benchmark(picks["日期"].min(), db_last_date)
    print(f"資料庫股價最後定案日：{db_last_date.date()}")
    print(f"大盤(^TWII) 資料：{bench.index.min().date()} ~ {bench.index.max().date()}，共 {len(bench)} 個交易日")

    detail = build_detail(picks, prices, bench)
    summary = summarize(detail)

    detail_path = OUTPUT_DIR / "backtest_detail.csv"
    summary_path = OUTPUT_DIR / "backtest_summary.csv"
    detail.to_csv(detail_path, index=False, encoding="utf-8-sig")
    summary.to_csv(summary_path, index=False, encoding="utf-8-sig")

    print("\n=== 彙總結果 ===")
    print(summary.to_string(index=False))
    print(f"\n明細已存至 {detail_path}\n彙總已存至 {summary_path}")


if __name__ == "__main__":
    main()
