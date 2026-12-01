"""
歷史回測：用歷史股價逐日重播 tw_stage2_v5 的選股邏輯，往前回測多年。

與 tw_backtest.py 的差異：
    tw_backtest.py      只能回測「實際跑過」的推薦（output/tw_report_*.csv）
    tw_backtest_hist.py 重新下載歷史股價、重算指標，模擬每一天的推薦名單

流程：
    1. 股票池 = 排程使用的 standard 清單（get_stock_list("standard")）
    2. 下載 START 起的日線（auto_adjust），快取到 output/hist_backtest/prices.pkl
    3. calc_indicators() 重算指標（與正式程式同一份程式碼）
    4. 逐日重播：單日 Top10 → 過去 PERSIST_DAYS 日 ≥ PERSIST_MIN 次 → 最終推薦
    5. 分析 A（訊號品質）：推薦隔日開盤進場，持有 N 日後收盤的報酬，
       對照 加權指數 / 0050（含息）/ 股票池等權平均
    6. 分析 B（交易模擬）：依 eval_stop() 停損停利規則進出，最多 MAX_SLOTS 檔，
       訊號於收盤產生、隔日開盤成交，扣手續費與證交稅

注意：股票池是「現在」的大型股名單，往回測有倖存者偏差，
      所以要特別看「相對股票池等權平均」的超額報酬，而不只是相對大盤。

用法：
    python tw_backtest_hist.py              # 使用快取股價（沒有快取才下載）
    python tw_backtest_hist.py --refresh    # 重新下載股價
"""
import argparse
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

from tw_stage2_v5 import Config, calc_indicators, eval_stop, get_stock_list

logging.getLogger("tw_v5").setLevel(logging.WARNING)

START = "2018-01-01"
OUT_DIR = Path("output") / "hist_backtest"
PRICE_CACHE = OUT_DIR / "prices.pkl"
HOLD_DAYS = [5, 10, 20, 60]
MAX_SLOTS = 10
FEE = 0.001425   # 手續費（單邊，未打折）
TAX = 0.003      # 證交稅（賣出）
BENCH_TICKERS = {"^TWII": "加權指數", "0050.TW": "0050"}


# ══════════════════════════════════════════════════════════════
#  資料
# ══════════════════════════════════════════════════════════════

def _normalize(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    df.index = pd.to_datetime(df.index)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df.dropna(subset=["close"]).sort_index()


def load_prices(stocks: list[dict], refresh: bool) -> dict[str, pd.DataFrame]:
    if PRICE_CACHE.exists() and not refresh:
        data = pd.read_pickle(PRICE_CACHE)
        print(f"使用快取股價 {PRICE_CACHE}（--refresh 可重新下載）")
        return data
    tickers = [s["yf"] for s in stocks] + list(BENCH_TICKERS)
    print(f"下載 {len(tickers)} 檔日線（{START} 起）...")
    raw = yf.download(tickers, start=START, progress=False, auto_adjust=True,
                      group_by="ticker", threads=True)
    data = {}
    for t in tickers:
        if t not in raw.columns.get_level_values(0):
            continue
        df = _normalize(raw[t])
        if len(df) > 0:
            data[t] = df
    missing = sorted(set(tickers) - set(data))
    if missing:
        print(f"  ⚠ 下載不到：{', '.join(missing)}")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pd.to_pickle(data, PRICE_CACHE)
    return data


def build_indicators(stocks, prices) -> dict[str, pd.DataFrame]:
    benchmark = Config.RS_BENCHMARK
    if benchmark not in prices:
        print(f"⚠ 找不到 RS 基準 {benchmark}，改用 ^TWII")
        benchmark = "^TWII"
    bench = prices[benchmark][["close"]]
    out = {}
    for s in stocks:
        df = prices.get(s["yf"])
        if df is None or len(df) < 260:
            continue
        ind = calc_indicators(df, bench)
        ind["open"] = df["open"]
        out[s["code"]] = ind
    return out


# ══════════════════════════════════════════════════════════════
#  逐日重播選股
# ══════════════════════════════════════════════════════════════

def rank_key(score: pd.Series, target: float | None) -> pd.Series:
    """排序鍵（越大越優先）：預設分數高者優先；指定 target 則越接近 target 越優先"""
    return score if target is None else -(score - target).abs()


def replay(ind: dict[str, pd.DataFrame], dates: pd.DatetimeIndex, meta: dict,
           score_cap: float | None = None, target: float | None = None) -> pd.DataFrame:
    """
    回傳每日最終推薦名單（與 run() 的持續性篩選相同規則）。
    變體參數（預設 None = 與正式程式相同）：
        score_cap  單日 s2score 超過此值者不列入 Top10
        target     Top10 改以「越接近 target 分」排序，而非分數由高到低
    """
    panel = pd.concat(
        {c: d[["stage", "s2score"]] for c, d in ind.items()}, names=["code", "date"]
    ).reset_index()
    panel = panel[(panel["stage"] == 2) & (panel["s2score"] >= Config.MIN_S2_SCORE)]
    if score_cap is not None:
        panel = panel[panel["s2score"] <= score_cap]
    panel["key"] = rank_key(panel["s2score"], target)
    panel = panel.sort_values(["date", "key"], ascending=[True, False])
    top10 = panel.groupby("date").head(Config.DAILY_TOP_N)
    top10_by_date = {d: g for d, g in top10.groupby("date")}

    top_dates: list[pd.Timestamp] = []
    rows = []
    for d in dates:
        if d in top10_by_date:
            top_dates.append(d)
        # 對應 Cache.get_top10_dates：今日以前、n*2+5 日曆日內、最近 n 個有 Top10 的日子
        cutoff = d - pd.Timedelta(days=Config.PERSIST_DAYS * 2 + 5)
        window = [x for x in top_dates[-Config.PERSIST_DAYS:] if x >= cutoff]
        if not window:
            continue
        hist = pd.concat([top10_by_date[x] for x in window])
        cnt = hist.groupby("code")["date"].nunique()
        avg_s = hist.groupby("code")["s2score"].mean()
        picked = cnt[cnt >= Config.PERSIST_MIN].sort_values(ascending=False, kind="stable")
        for code, count in picked.head(Config.DAILY_TOP_N).items():
            rows.append({
                "date": d, "code": code,
                "name": meta[code]["name"], "market": meta[code]["market"],
                "count": int(count), "avg_score": round(float(avg_s[code]), 1),
            })
    recs = pd.DataFrame(rows)
    # 首次入榜：前一個交易日不在推薦名單
    prev = {}
    flags = []
    date_list = list(dates)
    pos = {d: i for i, d in enumerate(date_list)}
    rec_sets = recs.groupby("date")["code"].apply(set).to_dict()
    for _, r in recs.iterrows():
        i = pos[r["date"]]
        prev_set = rec_sets.get(date_list[i - 1], set()) if i > 0 else set()
        flags.append(r["code"] not in prev_set)
    recs["new_entry"] = flags
    return recs


# ══════════════════════════════════════════════════════════════
#  分析 A：訊號品質（固定持有期）
# ══════════════════════════════════════════════════════════════

def forward_returns(recs, ind, prices, dates) -> pd.DataFrame:
    """推薦日 D 收盤後產生訊號 → D+1 開盤進場 → D+N 收盤計算報酬"""
    opens = pd.DataFrame({c: d["open"] for c, d in ind.items()}).reindex(dates)
    closes = pd.DataFrame({c: d["close"] for c, d in ind.items()}).reindex(dates)
    stages = pd.DataFrame({c: d["stage"] for c, d in ind.items()}).reindex(dates)
    bench = {name: prices[t].reindex(dates) for t, name in BENCH_TICKERS.items() if t in prices}

    # 股票池等權平均：同樣 D+1 開盤 → D+N 收盤
    univ = {}
    for n in HOLD_DAYS:
        r = closes.shift(-n) / opens.shift(-1) - 1
        univ[n] = r.mean(axis=1) * 100

    pos = {d: i for i, d in enumerate(dates)}
    out = recs.copy()
    for n in HOLD_DAYS:
        stock_r, stage_n = [], []
        for _, r in recs.iterrows():
            i = pos[r["date"]]
            if i + n >= len(dates):
                stock_r.append(np.nan); stage_n.append(np.nan); continue
            o = opens.iat[i + 1, opens.columns.get_loc(r["code"])]
            c = closes.iat[i + n, closes.columns.get_loc(r["code"])]
            stock_r.append((c / o - 1) * 100 if o > 0 else np.nan)
            stage_n.append(stages.iat[i + n, stages.columns.get_loc(r["code"])])
        out[f"ret_{n}"] = stock_r
        out[f"stage_{n}"] = stage_n
        idx = [pos[d] for d in recs["date"]]
        for name, b in bench.items():
            br = (b["close"].shift(-n) / b["open"].shift(-1) - 1) * 100
            out[f"{name}_{n}"] = br.iloc[idx].values
        out[f"univ_{n}"] = univ[n].iloc[idx].values
    return out


def summarize_fixed(fr: pd.DataFrame, label: str) -> pd.DataFrame:
    rows = []
    for n in HOLD_DAYS:
        m = fr[fr[f"ret_{n}"].notna()]
        if m.empty:
            continue
        ex_u = m[f"ret_{n}"] - m[f"univ_{n}"]
        ex_0050 = m[f"ret_{n}"] - m[f"0050_{n}"]
        rows.append({
            "樣本": label, "持有天數": n, "筆數": len(m),
            "勝率%": round((m[f"ret_{n}"] > 0).mean() * 100, 1),
            "平均報酬%": round(m[f"ret_{n}"].mean(), 2),
            "中位報酬%": round(m[f"ret_{n}"].median(), 2),
            "0050平均%": round(m[f"0050_{n}"].mean(), 2),
            "股票池平均%": round(m[f"univ_{n}"].mean(), 2),
            "超額vs0050%": round(ex_0050.mean(), 2),
            "超額vs股票池%": round(ex_u.mean(), 2),
            "超額vs股票池中位%": round(ex_u.median(), 2),
            "贏股票池比例%": round((ex_u > 0).mean() * 100, 1),
            "仍Stage2%": round((m[f"stage_{n}"] == 2).mean() * 100, 1),
        })
    return pd.DataFrame(rows)


# 各停損停利訊號的賣出比例（與 eval_stop 的說明一致）
DEFAULT_ACTIONS = {"P1": 1.0, "P2": 1.0, "P3": 0.5, "P4": 0.5, "P5": 1.0, "P6": 0.0, "P7": 1.0}


# ══════════════════════════════════════════════════════════════
#  分析 B：交易模擬（eval_stop 規則）
# ══════════════════════════════════════════════════════════════

def simulate(recs, ind, dates, meta, target: float | None = None,
             actions: dict[str, float] | None = None):
    """
    - 新推薦（首次入榜）且未持有、有空檔位 → 隔日開盤買進，金額 = 總淨值 / MAX_SLOTS
    - 每日收盤用 eval_stop() 判斷，訊號隔日開盤執行：
        P1 Stage4 / P2 停損 / P5 移動停利 / P7 90日到期 → 全部出場
        P3 獲利≥30% / P4 Stage3死叉 → 賣一半（狀態轉 PARTIAL）
        P6 RS 惡化只是警示，不動作
    actions 可覆寫各訊號的賣出比例（訊號代號 → 比例，0 = 不動作）
    """
    actions = {**DEFAULT_ACTIONS, **(actions or {})}
    new_recs = recs[recs["new_entry"]].groupby("date")
    # 同日多檔新推薦而檔位不足時的優先順序，與 replay 的排序規則一致
    new_by_date = {d: g.assign(key=rank_key(g["avg_score"], target))
                       .sort_values("key", ascending=False) for d, g in new_recs}
    cash = 1.0
    positions: dict[str, dict] = {}
    pending_buy: list[str] = []
    pending_sell: dict[str, tuple[float, str]] = {}  # code → (賣出比例, 原因)
    trades, equity = [], []

    def px(code, d, col):
        v = ind[code][col].get(d, np.nan)
        return float(v) if pd.notna(v) else np.nan

    for d in dates:
        # ── 開盤：執行前一日收盤產生的訊號 ──
        for code, (frac, reason) in list(pending_sell.items()):
            p = positions[code]
            o = px(code, d, "open")
            if np.isnan(o):
                continue  # 停牌，延後
            qty = p["qty"] * frac
            cash += qty * o * (1 - FEE - TAX)
            p["proceeds"] += qty * o * (1 - FEE - TAX)
            p["qty"] -= qty
            p["reasons"].append(reason)
            if frac < 1:
                p["status"] = "PARTIAL"
            del pending_sell[code]
            if p["qty"] <= 1e-12:
                trades.append({
                    "code": code, "name": meta[code]["name"], "market": meta[code]["market"],
                    "entry_date": p["entry_date"].date(), "exit_date": d.date(),
                    "entry_price": p["ep"], "hold_days": (d - p["entry_date"]).days,
                    "ret%": round((p["proceeds"] / p["cost"] - 1) * 100, 2),
                    "exit_reason": " → ".join(p["reasons"]),
                })
                del positions[code]

        equity_open = cash + sum(
            p["qty"] * (px(c, d, "open") if not np.isnan(px(c, d, "open")) else p["last"])
            for c, p in positions.items())
        for code in pending_buy:
            if code in positions or len(positions) >= MAX_SLOTS:
                continue
            o = px(code, d, "open")
            if np.isnan(o) or o <= 0:
                continue
            amt = min(cash, equity_open / MAX_SLOTS)
            if amt <= 1e-9:
                continue
            qty = amt * (1 - FEE) / o
            cash -= amt
            positions[code] = {"qty": qty, "ep": o, "entry_date": d, "peak": o,
                               "trailing": False, "status": "OPEN", "cost": amt,
                               "proceeds": 0.0, "reasons": [], "last": o}
        pending_buy = []

        # ── 收盤：評估停損停利、記錄淨值、排定明日買單 ──
        for code, p in positions.items():
            r = ind[code].loc[d] if d in ind[code].index else None
            if r is None or pd.isna(r["close"]):
                continue
            close = float(r["close"])
            p["last"] = close
            p["peak"] = max(p["peak"], close)
            pnl = (close - p["ep"]) / p["ep"]
            p["trailing"] = p["trailing"] or pnl >= Config.TRAILING_TRIGGER
            if code in pending_sell:
                continue
            signal, _ = eval_stop(
                p["ep"], close, int(r["stage"]), r["macd"], r["macd_hist"],
                r["rs_line"], r["rs_ma20"], p["peak"], p["trailing"],
                p["entry_date"].strftime("%Y-%m-%d"), d.strftime("%Y-%m-%d"), p["status"])
            frac = actions.get(signal[:2], 0.0) if signal else 0.0
            if frac > 0:
                pending_sell[code] = (frac, signal)

        equity.append({"date": d, "equity": cash + sum(p["qty"] * p["last"] for p in positions.values()),
                       "n_pos": len(positions)})
        if d in new_by_date:
            pending_buy = [c for c in new_by_date[d]["code"] if c not in positions]

    # 期末仍持有：以最後收盤價結算（不扣賣出成本），標記為未平倉
    last = dates[-1]
    for code, p in positions.items():
        val = p["proceeds"] + p["qty"] * p["last"]
        trades.append({
            "code": code, "name": meta[code]["name"], "market": meta[code]["market"],
            "entry_date": p["entry_date"].date(), "exit_date": None,
            "entry_price": p["ep"], "hold_days": (last - p["entry_date"]).days,
            "ret%": round((val / p["cost"] - 1) * 100, 2),
            "exit_reason": " → ".join(p["reasons"] + ["(未平倉)"]),
        })
    return pd.DataFrame(trades), pd.DataFrame(equity).set_index("date")["equity"]


def perf_stats(eq: pd.Series) -> dict:
    eq = eq.dropna()
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    ret = eq.pct_change().dropna()
    dd = eq / eq.cummax() - 1
    return {
        "總報酬%": round((eq.iloc[-1] / eq.iloc[0] - 1) * 100, 1),
        "年化報酬%": round(((eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1) * 100, 1),
        "年化波動%": round(ret.std() * np.sqrt(252) * 100, 1),
        "Sharpe": round(ret.mean() / ret.std() * np.sqrt(252), 2) if ret.std() > 0 else np.nan,
        "最大回撤%": round(dd.min() * 100, 1),
    }


# ══════════════════════════════════════════════════════════════
#  主程式
# ══════════════════════════════════════════════════════════════

# 選股變體：(名稱, score_cap, target)；第一個是舊版規則（正式程式現用 Config.TARGET_SCORE）
VARIANTS = [
    ("高分優先(舊版)", None, None),
    *[(f"上限{c}", c, None) for c in (62, 64, 66, 68, 70)],
    *[(f"目標{t}", None, t) for t in (58, 61, 64)],
]
PERIODS = [("2019-2022", "2019-01-01", "2022-12-31"), ("2023-2026", "2023-01-01", "2026-12-31")]


def compare_variants(ind, prices, dates, meta):
    rows = []
    for name, cap, target in VARIANTS:
        recs = replay(ind, dates, meta, score_cap=cap, target=target)
        fr = forward_returns(recs, ind, prices, dates)
        first = fr[fr["new_entry"]]
        _, eq = simulate(recs, ind, dates, meta, target=target)
        for pname, a, b in [("全期", None, None), *PERIODS]:
            f = first if a is None else first[(first["date"] >= a) & (first["date"] <= b)]
            e = eq if a is None else eq[a:b]
            row = {"變體": name, "期間": pname, "首次入榜": len(f),
                   "平均均分": round(f["avg_score"].mean(), 1)}
            for n in (20, 60):
                m = f[f[f"ret_{n}"].notna()]
                ex = m[f"ret_{n}"] - m[f"univ_{n}"]
                row[f"{n}D超額均%"] = round(ex.mean(), 2)
                row[f"{n}D超額中位%"] = round(ex.median(), 2)
                row[f"{n}D贏池%"] = round((ex > 0).mean() * 100, 1)
            ps = perf_stats(e)
            row.update({"策略年化%": ps["年化報酬%"], "Sharpe": ps["Sharpe"], "MDD%": ps["最大回撤%"]})
            rows.append(row)
        print(f"  完成：{name}")
    return pd.DataFrame(rows)


# 停損停利變體：(名稱, Config 覆寫, actions 覆寫)；一次只改一項，其餘維持現值
_OFF = {"STOP_LOSS": -9.0, "TAKE_PROFIT_FULL": 99.0, "MAX_HOLD_DAYS": 10**6}
STOP_VARIANTS = [
    ("現行", {}, {}),
    *[(f"停損{v:.0%}", {"STOP_LOSS": v}, {}) for v in (-0.05, -0.06, -0.10, -0.12, -0.15)],
    ("無停損", {"STOP_LOSS": _OFF["STOP_LOSS"]}, {}),
    *[(f"移停啟動{v:.0%}", {"TRAILING_TRIGGER": v}, {}) for v in (0.0, 0.05, 0.10, 0.20, 0.25)],
    *[(f"移停回落{v:.0%}", {"TRAILING_DRAWDOWN": v}, {}) for v in (0.05, 0.10, 0.12, 0.15, 0.20)],
    *[(f"賣半門檻{v:.0%}", {"TAKE_PROFIT_FULL": v}, {}) for v in (0.20, 0.40, 0.50)],
    ("不賣半(P3關)", {"TAKE_PROFIT_FULL": _OFF["TAKE_PROFIT_FULL"]}, {}),
    *[(f"到期{v}天", {"MAX_HOLD_DAYS": v}, {}) for v in (60, 120, 180)],
    ("無到期(P7關)", {"MAX_HOLD_DAYS": _OFF["MAX_HOLD_DAYS"]}, {}),
    ("P1關(Stage4不出)", {}, {"P1": 0.0}),
    ("P4關(死叉不減碼)", {}, {"P4": 0.0}),
    ("P4全出", {}, {"P4": 1.0}),
    ("P6減半", {}, {"P6": 0.5}),
    ("P6全出", {}, {"P6": 1.0}),
]
STOP_SLOTS = (6, 10, 15)


def compare_stops(ind, dates, meta, recs, target):
    base_cfg = {k: getattr(Config, k) for k in
                ("STOP_LOSS", "TAKE_PROFIT_FULL", "TRAILING_TRIGGER", "TRAILING_DRAWDOWN", "MAX_HOLD_DAYS")}
    global MAX_SLOTS
    base_slots = MAX_SLOTS
    rows = []
    try:
        for name, cfg, actions in STOP_VARIANTS:
            for k, v in {**base_cfg, **cfg}.items():
                setattr(Config, k, v)
            for slots in STOP_SLOTS:
                MAX_SLOTS = slots
                trades, eq = simulate(recs, ind, dates, meta, target=target, actions=actions)
                closed = trades[trades["exit_date"].notna()]
                row = {"變體": name, "檔位": slots, **perf_stats(eq),
                       "交易數": len(closed), "勝率%": round((closed["ret%"] > 0).mean() * 100, 1),
                       "平均持有天": round(closed["hold_days"].mean(), 0)}
                for pname, a, b in PERIODS:
                    row[f"{pname} Sharpe"] = perf_stats(eq[a:b])["Sharpe"]
                rows.append(row)
            print(f"  完成：{name}")
    finally:
        for k, v in base_cfg.items():
            setattr(Config, k, v)
        MAX_SLOTS = base_slots
    df = pd.DataFrame(rows)
    # 穩定性：各檔位 × 前後半期 共 6 格，Sharpe 贏過現行的格數
    base = df[df["變體"] == "現行"].set_index("檔位")
    cols = [f"{p} Sharpe" for p, _, _ in PERIODS]
    df["贏現行格數"] = df.apply(lambda r: int(sum(r[c] > base.at[r["檔位"], c] for c in cols)), axis=1)
    return df


def main():
    ap = argparse.ArgumentParser(description="Weinstein Stage 2 歷史回測")
    ap.add_argument("--refresh", action="store_true", help="重新下載股價")
    ap.add_argument("--rs-benchmark", choices=["twii", "0050"], default="twii",
                    help="RS 基準：twii=加權指數（預設）、0050=0050 還原價")
    ap.add_argument("--compare", action="store_true", help="比較選股排序變體（VARIANTS）")
    ap.add_argument("--stops", action="store_true", help="比較停損停利參數變體（STOP_VARIANTS）")
    args = ap.parse_args()
    Config.RS_BENCHMARK = {"twii": "^TWII", "0050": "0050.TW"}[args.rs_benchmark]

    stocks = get_stock_list("standard")
    meta = {s["code"]: s for s in stocks}
    prices = load_prices(stocks, args.refresh)
    print(f"股票池 {len(stocks)} 檔，取得股價 {sum(s['yf'] in prices for s in stocks)} 檔")

    print("計算技術指標...")
    ind = build_indicators(stocks, prices)

    # 回測期間：RS 52 週高點可用之後（下載起點 + 260 個交易日）
    tw_dates = prices["^TWII"].index
    dates = tw_dates[260:]
    print(f"回測期間：{dates[0].date()} ~ {dates[-1].date()}（{len(dates)} 個交易日）")

    if args.compare:
        cmp = compare_variants(ind, prices, dates, meta)
        pd.set_option("display.width", 250)
        pd.set_option("display.max_columns", 30)
        for pname in cmp["期間"].unique():
            print(f"\n=== 變體比較：{pname}（超額 = 首次入榜相對股票池等權；策略 = eval_stop 交易模擬）===")
            print(cmp[cmp["期間"] == pname].drop(columns="期間").to_string(index=False))
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        cmp.to_csv(OUT_DIR / "variants_compare.csv", index=False, encoding="utf-8-sig")
        print(f"\n結果已存至 {OUT_DIR}/variants_compare.csv")
        return

    # 預設與正式程式相同（Config.TARGET_SCORE）
    recs = replay(ind, dates, meta, target=Config.TARGET_SCORE)

    if args.stops:
        df = compare_stops(ind, dates, meta, recs, Config.TARGET_SCORE)
        summary = df.groupby("變體", sort=False).agg(
            年化_平均=("年化報酬%", "mean"), Sharpe_平均=("Sharpe", "mean"),
            Sharpe_最低=("Sharpe", "min"), MDD_平均=("最大回撤%", "mean"),
            勝率=("勝率%", "mean"), 持有天=("平均持有天", "mean"),
            贏現行格數=("贏現行格數", "sum")).round(2)
        pd.set_option("display.width", 250)
        pd.set_option("display.max_columns", 30)
        print(f"\n=== 停損停利變體（{'/'.join(map(str, STOP_SLOTS))} 檔平均；"
              f"贏現行格數 = 檔位×前後半期共 {len(STOP_SLOTS) * len(PERIODS)} 格中 Sharpe 較高者）===")
        print(summary.to_string())
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        df.to_csv(OUT_DIR / "stops_compare.csv", index=False, encoding="utf-8-sig")
        print(f"\n明細已存至 {OUT_DIR}/stops_compare.csv")
        return
    print(f"推薦紀錄 {len(recs)} 筆，首次入榜 {recs['new_entry'].sum()} 次，"
          f"有推薦的交易日 {recs['date'].nunique()} 天，涉及 {recs['code'].nunique()} 檔")

    fr = forward_returns(recs, ind, prices, dates)
    fr["year"] = fr["date"].dt.year
    fixed = pd.concat([
        summarize_fixed(fr, "全部推薦"),
        summarize_fixed(fr[fr["new_entry"]], "首次入榜"),
    ])
    by_year = pd.concat([summarize_fixed(g[g["new_entry"]], str(y)) for y, g in fr.groupby("year")])
    by_market = pd.concat([summarize_fixed(g[g["new_entry"]], m) for m, g in fr.groupby("market")])
    first = fr[fr["new_entry"]].copy()
    first["分數組"] = pd.qcut(first["avg_score"], 3, labels=["低分", "中分", "高分"])
    by_score = pd.concat([
        summarize_fixed(g, f"{k}({g['avg_score'].min():.0f}-{g['avg_score'].max():.0f})")
        for k, g in first.groupby("分數組", observed=True)])

    trades, eq = simulate(recs, ind, dates, meta, target=Config.TARGET_SCORE)
    bench_eq = {name: prices[t]["close"].reindex(dates).ffill() for t, name in BENCH_TICKERS.items()}
    closes = pd.DataFrame({c: d["close"] for c, d in ind.items()}).reindex(dates)
    bench_eq["股票池等權"] = (1 + closes.pct_change(fill_method=None).mean(axis=1).fillna(0)).cumprod()
    perf = pd.DataFrame({"策略": perf_stats(eq), **{k: perf_stats(v) for k, v in bench_eq.items()}}).T
    yearly = pd.DataFrame({
        "策略": eq.groupby(eq.index.year).apply(lambda s: s.iloc[-1] / s.iloc[0] - 1),
        **{k: v.groupby(v.index.year).apply(lambda s: s.iloc[-1] / s.iloc[0] - 1) for k, v in bench_eq.items()},
    }).mul(100).round(1)

    closed = trades[trades["exit_date"].notna()]
    wins, losses = closed[closed["ret%"] > 0]["ret%"], closed[closed["ret%"] <= 0]["ret%"]
    trade_stats = {
        "交易筆數(已平倉)": len(closed),
        "勝率%": round(len(wins) / len(closed) * 100, 1) if len(closed) else np.nan,
        "平均報酬%": round(closed["ret%"].mean(), 2),
        "平均獲利%": round(wins.mean(), 2),
        "平均虧損%": round(losses.mean(), 2),
        "獲利因子": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else np.nan,
        "平均持有日曆天": round(closed["hold_days"].mean(), 1),
    }
    reason_first = closed["exit_reason"].str.split(" → ").str[-1].str[:2].value_counts()

    # ── 輸出 ──
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pd.set_option("display.width", 250)
    pd.set_option("display.max_columns", 30)
    sections = [
        ("分析 A：固定持有期（D+1 開盤進場）", fixed),
        ("分析 A：首次入榜，依年度", by_year),
        ("分析 A：首次入榜，依市場", by_market),
        ("分析 A：首次入榜，依均分三分位", by_score),
    ]
    for title, df in sections:
        print(f"\n=== {title} ===")
        print(df.to_string(index=False))
    print("\n=== 分析 B：交易模擬（eval_stop 規則，最多 10 檔，含交易成本）===")
    print(perf.to_string())
    print("\n年度報酬%：")
    print(yearly.to_string())
    print("\n交易統計：", trade_stats)
    print("最後出場原因：", reason_first.to_dict())

    fr.to_csv(OUT_DIR / "picks_forward_returns.csv", index=False, encoding="utf-8-sig")
    fixed.to_csv(OUT_DIR / "summary_fixed.csv", index=False, encoding="utf-8-sig")
    pd.concat([by_year.assign(分組="年度"), by_market.assign(分組="市場"), by_score.assign(分組="分數")]) \
        .to_csv(OUT_DIR / "summary_breakdown.csv", index=False, encoding="utf-8-sig")
    trades.to_csv(OUT_DIR / "trades.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame({"策略": eq, **bench_eq}).to_csv(OUT_DIR / "equity.csv", encoding="utf-8-sig")
    perf.to_csv(OUT_DIR / "performance.csv", encoding="utf-8-sig")
    yearly.to_csv(OUT_DIR / "yearly.csv", encoding="utf-8-sig")
    print(f"\n結果已存至 {OUT_DIR}/")


if __name__ == "__main__":
    main()
