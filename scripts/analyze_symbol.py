"""分析使用者指定的單一股票或 ETF。

這支腳本沿用既有的 Stage、理由、費用、停損和最大虧損計算，
不會另寫一套選股規則。

用法：
    python scripts/analyze_symbol.py --symbol 2330 --budget 30000
    python scripts/analyze_symbol.py --symbol 0050 --budget 30000
"""
from __future__ import annotations

import argparse
import html
import json
import re
from datetime import date

from allocate import build_order
from common import ETF_LIST, connect_db, dump, stock_meta


SYMBOL_RE = re.compile(r"^[0-9]{4,6}[A-Z]?$", re.IGNORECASE)


def normalize_symbol(value: str) -> str:
    """清理使用者輸入；台股代號保留前導 0。"""
    symbol = str(value).strip().upper()
    if not SYMBOL_RE.fullmatch(symbol):
        raise ValueError("股票代號格式不正確，例如 2330 或 0050")
    return symbol


def _stock_candidate(symbol: str) -> tuple[dict | None, list[str]]:
    """從本機 indicators 取指定股票最新一筆資料。"""
    # 延後載入 pick，讓格式檢查與純計算測試不必先安裝 pandas。
    from pick import chip_info, chip_reason, reasons_for
    warnings: list[str] = []
    meta = stock_meta().get(symbol)
    if meta is None:
        return None, [f"資料庫名單找不到 {symbol}，請確認代號或先更新資料。"]

    with connect_db() as conn:
        latest = conn.execute("SELECT MAX(date) FROM indicators").fetchone()[0]
        if not latest:
            return None, ["資料庫沒有指標資料，請先執行 tw_stage2_v5.py --force。"]
        row = conn.execute(
            "SELECT code, close, stage, s2score, pct_vs_ma150, rs_line, "
            "rs_vs_high, breakout_days, vol_ratio, macd, macd_hist "
            "FROM indicators WHERE code=? AND date=?",
            (symbol, latest),
        ).fetchone()
        if row is None:
            return None, [f"資料庫在 {latest} 沒有 {symbol} 的資料。"]
        history = [r[0] for r in conn.execute(
            "SELECT stage FROM indicators WHERE code=? ORDER BY date DESC LIMIT 5",
            (symbol,),
        ).fetchall()]
        chips = chip_info(conn, [symbol]).get(symbol, {})

    keys = ("code", "close", "stage", "s2score", "pct_vs_ma150", "rs_line",
            "rs_vs_high", "breakout_days", "vol_ratio", "macd", "macd_hist")
    values = dict(zip(keys, row))
    candidate = {
        "type": "stock", "code": symbol, "name": meta.get("name", ""),
        "industry": meta.get("industry", "其他"), "market": meta.get("market", "上市"),
        **values, "stage_last5": list(reversed(history)),
    }
    candidate["reasons"] = reasons_for(candidate)
    if chip_reason(chips):
        candidate["reasons"].append(chip_reason(chips))
    candidate["chips"] = chips
    candidate["date"] = latest
    return candidate, warnings


def _etf_candidate(symbol: str) -> tuple[dict | None, list[str]]:
    from pick import etf_indicators, reasons_for
    item = next((e for e in ETF_LIST if e["code"] == symbol), None)
    if item is None:
        return None, [f"ETF 名單找不到 {symbol}，請確認 common.py 的 ETF_LIST。"]
    try:
        row = etf_indicators([symbol]).get(symbol)
    except Exception as exc:
        return None, [f"無法取得 ETF {symbol} 的趨勢資料：{exc}"]
    if not row:
        return None, [f"無法取得 ETF {symbol} 的趨勢資料。"]
    candidate = {
        "type": "etf", "code": symbol, "name": item["name"],
        "industry": f"ETF-{item['kind']}", "etf_kind": item["kind"],
        **row,
    }
    candidate["reasons"] = reasons_for(candidate, show_rs=item["kind"] not in ("core", "inverse"))
    return candidate, []


def analyze_candidate(candidate: dict, budget: float) -> dict:
    """產生固定格式的單一標的分析結果；數字全部沿用配置函式。"""
    stage = int(candidate.get("stage", 0))
    is_stage2 = stage == 2
    order = build_order(candidate, budget, "individual")
    warnings = []
    if not is_stage2:
        warnings.append("目前不是 Stage 2，依本專案規則不建議買進；以下下單數字僅供模擬。")
    if order is None:
        warnings.append("這筆預算不足以買進 1 股。")
    return {
        "agent": "symbol_analyzer",
        "as_of": date.today().isoformat(),
        "symbol": candidate["code"],
        "budget": budget,
        "found": True,
        "recommendation": {
            "eligible": is_stage2,
            "label": "符合 Stage 2，可列入觀察／模擬配置" if is_stage2 else "不符合 Stage 2，暫不建議買進",
            "stage": stage,
        },
        "quote": {
            "name": candidate.get("name", ""),
            "price": candidate.get("close"),
            "date": candidate.get("date"),
            "type": candidate.get("type"),
        },
        "analysis": {
            "s2score": candidate.get("s2score"),
            "pct_vs_ma150": candidate.get("pct_vs_ma150"),
            "stage_last5": candidate.get("stage_last5", []),
            "reasons": candidate.get("reasons", []),
        },
        "order": order,
        "warnings": warnings,
    }


def run(symbol: str, budget: float) -> dict:
    symbol = normalize_symbol(symbol)
    if budget <= 0:
        raise ValueError("預算必須大於 0")

    # ETF 代號優先從 ETF 名單判斷；其餘從 95 檔股票資料庫查詢。
    if any(e["code"] == symbol for e in ETF_LIST):
        candidate, warnings = _etf_candidate(symbol)
    else:
        candidate, warnings = _stock_candidate(symbol)
    if candidate is None:
        return {"agent": "symbol_analyzer", "symbol": symbol, "budget": budget,
                "found": False, "order": None, "warnings": warnings}
    result = analyze_candidate(candidate, budget)
    result["warnings"] = warnings + result["warnings"]
    return result


def render_html(result: dict) -> str:
    """把單一標的結果做成可直接開啟的簡單報告。"""
    esc = lambda value: html.escape(str(value))
    if not result.get("found"):
        body = f"<h1>指定標的分析</h1><p>找不到 {esc(result.get('symbol', ''))}。</p>"
    else:
        order = result.get("order")
        rec = result["recommendation"]
        q = result["quote"]
        analysis = result["analysis"]
        order_html = (
            "<p>這筆預算不足以買進 1 股。</p>" if not order else
            f"<table><tr><th>可買股數</th><th>約需金額</th><th>停損價</th><th>停損最多虧</th></tr>"
            f"<tr><td>{esc(order['qty'])} 股（{esc(order['order_note'])}）</td>"
            f"<td>{esc(order['total_paid'])} 元</td><td>{esc(order['stop_price'])} 元</td>"
            f"<td>{esc(order['max_loss_if_stopped'])} 元</td></tr></table>"
        )
        reasons = "".join(f"<li>{esc(reason)}</li>" for reason in analysis.get("reasons", []))
        warnings = "".join(f"<li>{esc(warning)}</li>" for warning in result.get("warnings", []))
        body = f"""<h1>指定標的分析：{esc(result['symbol'])} {esc(q['name'])}</h1>
<p>分析日期：{esc(result['as_of'])}｜資料日期：{esc(q.get('date'))}｜預算：{esc(result['budget'])} 元</p>
<h2>判斷</h2><p><b>{esc(rec['label'])}</b>（Stage {esc(rec['stage'])}）</p>
<h2>價格與模擬配置</h2><p>參考價：{esc(q.get('price'))} 元</p>{order_html}
<h2>分析理由</h2><ul>{reasons or '<li>沒有額外理由。</li>'}</ul>
<h2>注意事項</h2><ul>{warnings or '<li>無。</li>'}</ul>
<footer>本報告僅供投資教育與模擬使用，不構成投資建議。</footer>"""
    return f"""<!doctype html><html lang='zh-Hant'><head><meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'><title>指定標的分析</title>
<style>body{{font-family:Arial,'Noto Sans TC',sans-serif;max-width:850px;margin:32px auto;padding:0 18px;line-height:1.7;color:#202124}}table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ddd;padding:8px;text-align:left}}th{{background:#f4f6f8}}footer{{margin-top:32px;color:#666;font-size:13px}}</style></head><body>{body}</body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description="分析指定股票或 ETF")
    ap.add_argument("--symbol", required=True, help="股票或 ETF 代號，例如 2330、0050")
    ap.add_argument("--budget", type=float, required=True, help="模擬預算，例如 30000")
    ap.add_argument("--out")
    ap.add_argument("--html", help="另存可開啟的 HTML 分析報告")
    args = ap.parse_args()
    try:
        result = run(args.symbol, args.budget)
        dump(result, args.out)
        if args.html:
            from pathlib import Path
            Path(args.html).write_text(render_html(result), encoding="utf-8")
            print(f"HTML 報告：{args.html}")
    except (ValueError, SystemExit) as exc:
        raise SystemExit(str(exc))


if __name__ == "__main__":
    main()
