"""Streamlit 網頁入口。

啟動：streamlit run app.py
網頁只負責輸入與顯示；股價、股數、費用、停損與最大虧損仍由 scripts/ 計算。
"""
from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from threading import Lock

import streamlit as st

ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from analyze_symbol import render_html, run as analyze_symbol  # noqa: E402
from common import DB_PATH, UTF8_ENV, load, new_run_dir  # noqa: E402

st.set_page_config(page_title="台股預算選股", page_icon="📊", layout="wide")

@st.cache_resource
def market_data_lock():
    """同一台 Streamlit 主機上，一次只執行一個建庫程序。"""
    return Lock()


def has_market_data() -> bool:
    if not DB_PATH.is_file():
        return False
    with closing(sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)) as conn:
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='indicators'"
        ).fetchone()
        return bool(has_table and conn.execute(
            "SELECT 1 FROM indicators WHERE date IS NOT NULL LIMIT 1"
        ).fetchone())


def ensure_market_data() -> bool:
    with market_data_lock():
        if has_market_data():
            return True
        with st.spinner("正在下載行情並建立選股資料庫，第一次可能需要數分鐘…"):
            try:
                subprocess.run(
                    [sys.executable, str(ROOT / "tw_stage2_v5.py"), "--force"],
                    cwd=ROOT, env=UTF8_ENV, encoding="utf-8", timeout=300, check=True,
                )
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
                print(f"行情建庫失敗：{exc}", file=sys.stderr)
                return False
        return has_market_data()


def market_data_ready() -> bool:
    try:
        if ensure_market_data():
            return True
    except sqlite3.Error as exc:
        print(f"行情資料庫無法讀取：{exc}", file=sys.stderr)
    st.error("目前無法載入選股行情。請稍後再次按下按鈕，系統會重試。")
    return False


def run_step(script: str, *args: str) -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / script), *args], cwd=ROOT,
        capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8_ENV,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout)[-2000:]
        raise RuntimeError(f"{script} 執行失敗：\n{detail}")


def run_pipeline(budget: float, mode: str, risk: str, want_short: bool,
                 rs_benchmark: str = "twii") -> Path:
    """執行原本的一鍵流程，回傳本次報告資料夾。"""
    run_dir = new_run_dir()
    run_step("data_check.py", "--out", str(run_dir / "data.json"))
    data = load(run_dir / "data.json")
    if not data["usable"]:
        raise RuntimeError("資料無法使用：" + "；".join(data.get("issues", [])))
    run_step("market_regime.py", "--out", str(run_dir / "market.json"))
    market = load(run_dir / "market.json")
    run_step("pick.py", "--mode", mode, "--direction", market["direction"],
             *( ["--want-short"] if want_short else []), "--rs-benchmark", rs_benchmark,
             "--out", str(run_dir / "picks.json"))
    risk_key = {"低（5%）": "low", "中（10%）": "mid", "高（20%）": "high"}[risk]
    max_loss = {"低（5%）": "5", "中（10%）": "10", "高（20%）": "20"}[risk]
    run_step("allocate.py", "--budget", str(budget), "--risk", risk_key,
             "--max-loss-pct", max_loss, "--market", str(run_dir / "market.json"),
             "--picks", str(run_dir / "picks.json"), "--out", str(run_dir / "alloc.json"))
    run_step("explain.py", "--run-dir", str(run_dir), "--max-loss-pct", max_loss)
    run_step("report.py", "--run-dir", str(run_dir))
    return run_dir


def show_allocator() -> None:
    st.header("預算配置")
    st.caption("輸入預算後，系統會依大盤方向、選股結果與風控規則產生模擬配置。")
    budget = st.number_input("預算（元）", min_value=1.0,
                             value=float(st.session_state.get("quick_budget", 30000)),
                             step=1000.0)
    cols = st.columns(4)
    for col, amount in zip(cols, (10000, 30000, 50000, 100000)):
        if col.button(f"{amount:,} 元", key=f"quick_{amount}"):
            st.session_state["quick_budget"] = float(amount)
            st.rerun()
    mode_label = st.radio("模式", ["混合", "ETF", "個股"], horizontal=True)
    risk = st.select_slider("可承受虧損", options=["低（5%）", "中（10%）", "高（20%）"], value="中（10%）")
    want_short = st.checkbox("大盤偏空時，允許模擬反向 ETF（最多投入 30%）")
    rs_benchmark = st.selectbox(
        "RS 相對強度基準", ["twii", "0050"],
        format_func=lambda x: "加權指數（目前預設）" if x == "twii"
        else "0050 還原價（實驗比較）",
    )
    if st.button("產生配置建議", type="primary"):
        if not market_data_ready():
            return
        mode = {"混合": "mixed", "ETF": "etf", "個股": "stock"}[mode_label]
        with st.spinner("正在讀取資料並計算配置…"):
            try:
                st.session_state["run_dir"] = str(run_pipeline(
                    budget, mode, risk, want_short, rs_benchmark))
            except Exception as exc:
                st.warning(f"目前輸入的預算（{budget:,.0f} 元）在現行市場狀態與風控規則下無法完成配置：\n\n{exc}")
                return
    run_dir = st.session_state.get("run_dir")
    if not run_dir:
        return
    run_path = Path(run_dir)
    if not run_path.is_dir():
        return
    data, market, alloc = load(run_path / "data.json"), load(run_path / "market.json"), load(run_path / "alloc.json")
    totals = alloc["totals"]
    a, b, c, d = st.columns(4)
    a.metric("大盤方向", market["direction_label"])
    b.metric("投入金額", f"{totals['invested']:,} 元")
    c.metric("保留現金", f"{totals['cash_left']:,} 元")
    d.metric("全部停損最多虧", f"{totals['max_loss_if_all_stopped']:,} 元")
    st.info(market["reason"])
    for issue in data.get("issues", []):
        st.warning(issue)
    if alloc["orders"]:
        rows = [{"角色": o["role"], "代號": o["code"], "名稱": o["name"], "股數": o["qty"],
                 "約需金額": o["total_paid"], "停損價": o["stop_price"],
                 "停損最多虧": o["max_loss_if_stopped"]} for o in alloc["orders"]]
        st.subheader("模擬下單清單")
        st.dataframe(rows, use_container_width=True, hide_index=True)
    st.subheader("白話解說")
    st.markdown((run_path / "review.md").read_text(encoding="utf-8"))
    st.download_button("下載 HTML 報告", (run_path / "report.html").read_bytes(),
                       file_name="budget_picks_report.html", mime="text/html")


def show_symbol() -> None:
    st.header("指定股票／ETF 分析")
    st.caption("例如輸入 2330 或 0050；結果沿用既有 Stage、費用與停損算法。")
    symbol = st.text_input("股票／ETF 代號", value="2330", max_chars=6)
    budget = st.number_input("模擬預算（元）", min_value=1.0, value=30000.0, step=1000.0, key="symbol_budget")
    if st.button("分析這檔標的", type="primary"):
        if not market_data_ready():
            return
        with st.spinner("正在分析…"):
            try:
                st.session_state["symbol_result"] = analyze_symbol(symbol, budget)
            except Exception as exc:
                st.error(str(exc))
    result = st.session_state.get("symbol_result")
    if not result:
        return
    if not result.get("found"):
        st.error("；".join(result.get("warnings", ["找不到這個代號"])))
        return
    q, rec, order = result["quote"], result["recommendation"], result.get("order")
    st.subheader(f"{result['symbol']} {q['name']}")
    st.write(f"目前判斷：**{rec['label']}**（Stage {rec['stage']}）")
    x, y, z = st.columns(3)
    x.metric("參考價", f"{q['price']} 元")
    y.metric("可買股數", "無法買進" if not order else f"{order['qty']:,} 股")
    z.metric("停損價", "—" if not order else f"{order['stop_price']} 元")
    if order:
        st.write(f"模擬投入：{order['total_paid']:,} 元；停損最多虧：{order['max_loss_if_stopped']:,} 元")
    st.subheader("分析理由")
    for reason in result["analysis"].get("reasons", []):
        st.write(f"- {reason}")
    for warning in result.get("warnings", []):
        st.warning(warning)
    st.download_button("下載個別分析 HTML", render_html(result),
                       file_name=f"{result['symbol']}_analysis.html", mime="text/html")


st.title("台股預算選股")
st.caption("投資教育與模擬工具，不構成投資建議。")
tab1, tab2 = st.tabs(["預算配置", "指定標的分析"])
with tab1:
    show_allocator()
with tab2:
    show_symbol()
