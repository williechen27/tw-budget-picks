"""
③ 選股 Agent 使用：依模式與方向挑出候選標的。

    個股：沿用 tw_stage2_v5 的 Stage 2 評分；排序 = 過去 5 日上榜次數多者優先，
          再依「越接近 TARGET_SCORE（58）越好」。
    ETF ：下載 ETF 名單，用同一套指標計算 Stage。
    偏空：使用者選做空時，只回傳反向 ETF。

用法：
    python scripts/pick.py --mode mixed --direction long [--want-short] [--top 10] [--out 檔案]
"""
from __future__ import annotations

import argparse
import logging

import pandas as pd

from common import ETF_LIST, connect_db, dump, stock_meta

PERSIST_DAYS = 5


def reasons_for(r: dict, show_rs: bool = True) -> list[str]:
    """把指標轉成白話理由（純規則，不經 AI）。

    show_rs=False：大盤型與反向 ETF 本身就跟著大盤走，相對強度沒有意義，不顯示。
    """
    out = []
    bd = r.get("breakout_days")
    if bd is not None and bd >= 0:
        out.append(f"已連續 {bd} 天站在 150 日均線之上" if bd > 30
                   else f"剛站上 150 日均線第 {bd} 天")
    pct = r.get("pct_vs_ma150")
    if pct is not None:
        if pct < 0:
            out.append(f"股價低於 150 日均線 {abs(pct):.1f}%（尚未站上均線）")
        else:
            tag = "位置合理" if 1 <= pct <= 15 else ("離均線偏遠，追高風險較大" if pct > 15 else "剛站上均線")
            out.append(f"股價高於 150 日均線 {pct:.1f}%（{tag}）")
    rv = r.get("rs_vs_high")
    if show_rs and rv is not None:
        out.append(f"相對強度距離一年高點 {rv:.1f}%"
                   + ("，比大盤強" if rv >= -10 else "，強度普通"))
    vr = r.get("vol_ratio")
    if vr is not None and vr >= 1.5:
        out.append(f"成交量是 50 日均量的 {vr:.1f} 倍")
    mh, mc = r.get("macd_hist"), r.get("macd")
    if mh is not None and mc is not None:
        if mc > 0 and mh > 0:
            out.append("MACD 在零軸上且動能增強")
        elif mh < 0:
            out.append("MACD 動能轉弱，需留意")
    return out


def chip_info(conn, codes: list[str], meta: dict | None = None) -> dict[str, dict]:
    """官方籌碼資料：法人買賣超，以及最新一天有公布的融資增減。

    上櫃官方逐檔資料目前只有外資及陸資、投信，沒有完整自營商逐檔資料，
    因此由 market 欄位讓解說正確標示資料範圍。
    """
    meta = meta or {}
    if not conn.execute("SELECT name FROM sqlite_master WHERE name='chips'").fetchone():
        return {}
    out = {}
    for code in codes:
        inst = conn.execute("SELECT date, inst_net FROM chips WHERE code=? AND inst_net IS NOT NULL "
                            "ORDER BY date DESC LIMIT 1", (code,)).fetchone()
        marg = conn.execute("SELECT date, margin_change FROM chips WHERE code=? AND margin_change "
                            "IS NOT NULL ORDER BY date DESC LIMIT 1", (code,)).fetchone()
        info = {}
        if inst:
            info["inst_date"], info["inst_net_lots"] = inst[0], round(inst[1] / 1000)
        if marg:
            info["margin_date"], info["margin_change_lots"] = marg[0], round(marg[1])
        if info:
            info["market"] = meta.get(code, {}).get("market", "上市")
        if info:
            out[code] = info
    return out


def chip_reason(info: dict) -> str | None:
    parts = []
    if "inst_net_lots" in info:
        n = info["inst_net_lots"]
        label = "外資及陸資＋投信" if info.get("market") == "上櫃" else "三大法人"
        parts.append(f"{label}{info['inst_date'][5:]}{'買超' if n >= 0 else '賣超'} {abs(n):,} 張")
    if "margin_change_lots" in info:
        n = info["margin_change_lots"]
        parts.append(f"融資{info['margin_date'][5:]}{'增加' if n >= 0 else '減少'} {abs(n):,} 張")
    return "、".join(parts) + "（僅供參考，未納入評分）" if parts else None


def pick_stocks(top: int) -> tuple[list[dict], str]:
    import tw_stage2_v5 as tw
    target = tw.Config.TARGET_SCORE or 0
    meta = stock_meta()
    with connect_db() as conn:
        latest = conn.execute("SELECT MAX(date) FROM indicators").fetchone()[0]
        df = pd.read_sql_query(
            "SELECT code, close, stage, s2score, pct_vs_ma150, rs_line, rs_vs_high, "
            "breakout_days, vol_ratio, macd, macd_hist FROM indicators WHERE date=?",
            conn, params=(latest,))
        dates = [d for (d,) in conn.execute(
            "SELECT DISTINCT date FROM daily_top10 WHERE date<=? ORDER BY date DESC LIMIT ?",
            (latest, PERSIST_DAYS))]
        hist = pd.read_sql_query(
            f"SELECT date, code FROM daily_top10 WHERE date IN ({','.join('?' * len(dates))})",
            conn, params=dates) if dates else pd.DataFrame(columns=["date", "code"])
        stage_hist = pd.read_sql_query(
            "SELECT code, date, stage FROM indicators WHERE date IN "
            "(SELECT DISTINCT date FROM indicators ORDER BY date DESC LIMIT 5)", conn)

    appear = hist.groupby("code")["date"].nunique().to_dict()
    stages = (stage_hist.sort_values("date").groupby("code")["stage"]
              .apply(lambda s: [int(x) for x in s]).to_dict())

    df = df[(df["stage"] == 2) & (df["s2score"] >= tw.Config.MIN_S2_SCORE)].copy()
    df["appear"] = df["code"].map(appear).fillna(0).astype(int)
    df["dist"] = (df["s2score"] - target).abs()
    df = df.sort_values(["appear", "dist"], ascending=[False, True]).head(top)

    with connect_db() as conn:
        chips = chip_info(conn, list(df["code"]), meta)

    out = []
    for r in df.to_dict("records"):
        m = meta.get(r["code"], {})
        chip = chips.get(r["code"], {})
        reasons = reasons_for(r)
        if chip_reason(chip):
            reasons.append(chip_reason(chip))
        out.append({
            "type": "stock",
            "code": r["code"],
            "name": m.get("name", ""),
            "industry": m.get("industry", "其他"),
            "market": m.get("market", "上市"),
            "close": round(float(r["close"]), 2),
            "stage": int(r["stage"]),
            "stage_last5": stages.get(r["code"], []),
            "s2score": round(float(r["s2score"]), 1),
            "appear_5d": int(r["appear"]),
            "pct_vs_ma150": round(float(r["pct_vs_ma150"]), 2),
            "rs_line": round(float(r["rs_line"]), 4),
            "breakout_days": int(r["breakout_days"]),
            "chips": chip,
            "reasons": reasons,
        })
    return out, latest


def etf_indicators(codes: list[str]) -> dict[str, dict]:
    import yfinance as yf
    import tw_stage2_v5 as tw
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    bench = tw.ParallelDownloader().download_index(tw.Config.RS_BENCHMARK)
    tickers = [f"{c}.TW" for c in codes]
    raw = yf.download(tickers, period="2y", progress=False, auto_adjust=True,
                      group_by="ticker", threads=True)
    out = {}
    for c, t in zip(codes, tickers):
        try:
            sub = raw[t].dropna(how="all")
            px = pd.DataFrame({
                "open": sub["Open"], "high": sub["High"], "low": sub["Low"],
                "close": sub["Close"], "volume": sub["Volume"],
            }).dropna()
            px.index = pd.to_datetime(px.index).tz_localize(None)
            ind = tw.calc_indicators(px, bench)
            r = ind.iloc[-1].to_dict()
            r["date"] = ind.index[-1].date().isoformat()
            out[c] = r
        except Exception:
            continue
    return out


def etf_rows(kinds: set[str]) -> list[dict]:
    items = [e for e in ETF_LIST if e["kind"] in kinds]
    ind = etf_indicators([e["code"] for e in items])
    rows = []
    for e in items:
        r = ind.get(e["code"])
        if not r:
            continue
        rows.append({
            "type": "etf",
            "code": e["code"],
            "name": e["name"],
            "industry": f"ETF-{e['kind']}",
            "etf_kind": e["kind"],
            "close": round(float(r["close"]), 2),
            "date": r["date"],
            "stage": int(r["stage"]),
            "s2score": round(float(r["s2score"]), 1),
            "pct_vs_ma150": round(float(r["pct_vs_ma150"]), 2),
            "rs_line": round(float(r["rs_line"]), 4),
            "breakout_days": int(r["breakout_days"]),
            "reasons": reasons_for(r, show_rs=e["kind"] not in ("core", "inverse")),
        })
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["stock", "etf", "mixed"], default="mixed")
    ap.add_argument("--direction", choices=["long", "neutral", "short"], required=True)
    ap.add_argument("--want-short", action="store_true",
                    help="偏空時使用者選擇做空（配置反向 ETF）")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--rs-benchmark", choices=["twii", "0050"], default="twii",
                    help="ETF RS 基準：twii=加權指數（預設）、0050=0050 還原價")
    ap.add_argument("--out")
    args = ap.parse_args()

    import tw_stage2_v5 as tw
    tw.Config.RS_BENCHMARK = {"twii": "^TWII", "0050": "0050.TW"}[args.rs_benchmark]

    result = {"agent": "picker", "mode": args.mode, "direction": args.direction,
              "want_short": args.want_short, "stocks": [], "etfs": [], "inverse": [],
              "notes": []}

    if args.direction == "short":
        if args.want_short:
            result["inverse"] = etf_rows({"inverse"})
            result["notes"].append("大盤偏空：只提供反向 ETF，不挑做多標的。")
        else:
            result["notes"].append("大盤偏空且使用者未選做空：建議空手，不挑標的。")
        dump(result, args.out)
        return

    if args.mode in ("stock", "mixed"):
        result["stocks"], result["stocks_date"] = pick_stocks(args.top)
        if not result["stocks"]:
            result["notes"].append("今天沒有符合 Stage 2 條件的個股。")

    if args.mode in ("etf", "mixed"):
        kinds = {"core"} if args.mode == "mixed" else {"core", "dividend", "sector"}
        rows = etf_rows(kinds)
        # 核心 ETF 一律列出；其他 ETF 只留 Stage 2
        result["etfs"] = [r for r in rows if r["etf_kind"] == "core" or r["stage"] == 2]
        result["etfs"].sort(key=lambda r: (r["stage"] != 2, r["etf_kind"] != "core",
                                           -r["s2score"]))

    dump(result, args.out)


if __name__ == "__main__":
    main()
