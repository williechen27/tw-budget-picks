"""
一鍵執行：資料檢查 → 大盤方向 → 選股 → 配置風控 → 白話解說 → HTML 報告。

用法：
    python scripts/run_all.py --budget 30000
    python scripts/run_all.py --budget 30000 --mode etf --risk low
    python scripts/run_all.py --budget 30000 --want-short --open

各步驟的 JSON 存在 output/skill_runs/<時間>/，報告輸出到 output/budget_picks_<日期>.html。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import webbrowser
from pathlib import Path

from common import OUTPUT_DIR, UTF8_ENV, load, new_run_dir, today_str

SCRIPTS = Path(__file__).resolve().parent
MAX_LOSS_BY_RISK = {"low": 5, "mid": 10, "high": 20}
ROLE = {"core": "核心ETF", "satellite": "衛星個股", "etf": "ETF", "inverse": "反向ETF"}


def step(name: str, script: str, *args: str) -> None:
    print(f"▶ {name}…", flush=True)
    proc = subprocess.run([sys.executable, str(SCRIPTS / script), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=UTF8_ENV)
    if proc.returncode != 0:
        print(proc.stdout[-2000:], proc.stderr[-2000:], sep="\n", file=sys.stderr)
        sys.exit(f"✗ {name} 失敗（{script}），請看上方錯誤訊息。")


def main() -> None:
    ap = argparse.ArgumentParser(description="台股預算選股：一鍵產生配置建議與報告")
    ap.add_argument("--budget", type=float, required=True, help="預算（元），例如 30000")
    ap.add_argument("--mode", choices=["mixed", "etf", "stock"], default="mixed",
                    help="mixed 混合（預設）、etf、stock")
    ap.add_argument("--risk", choices=["low", "mid", "high"], default="mid",
                    help="可承受虧損：low 5%%、mid 10%%（預設）、high 20%%")
    ap.add_argument("--max-loss-pct", type=float, default=None,
                    help="自訂可承受虧損 %%（預設依 --risk）")
    ap.add_argument("--want-short", action="store_true",
                    help="大盤偏空時，用反向 ETF 做空（預設空手）")
    ap.add_argument("--rs-benchmark", choices=["twii", "0050"], default="twii",
                    help="RS 基準：twii=加權指數（預設）、0050=0050 還原價")
    ap.add_argument("--refresh", action="store_true",
                    help="資料過期時先自動補抓（14:30 以後才會執行）")
    ap.add_argument("--open", action="store_true", help="完成後用瀏覽器打開報告")
    args = ap.parse_args()

    if args.budget <= 0:
        sys.exit("預算必須大於 0。")
    max_loss = args.max_loss_pct if args.max_loss_pct is not None else MAX_LOSS_BY_RISK[args.risk]
    run = new_run_dir()
    f = lambda name: str(run / name)

    step("① 資料檢查", "data_check.py", *(["--refresh"] if args.refresh else []),
         "--out", f("data.json"))
    data = load(run / "data.json")
    if not data["usable"]:
        sys.exit("✗ 資料無法使用：" + "；".join(data["issues"])
                 + "\n  請先執行 python tw_stage2_v5.py --force 更新資料。")

    step("② 大盤方向", "market_regime.py", "--out", f("market.json"))
    market = load(run / "market.json")

    step("③ 選股", "pick.py", "--mode", args.mode, "--direction", market["direction"],
         *(["--want-short"] if args.want_short else []),
         "--rs-benchmark", args.rs_benchmark, "--out", f("picks.json"))
    step("④ 配置風控", "allocate.py", "--budget", str(args.budget), "--risk", args.risk,
         "--max-loss-pct", str(max_loss), "--market", f("market.json"),
         "--picks", f("picks.json"), "--out", f("alloc.json"))
    step("⑤ 白話解說", "explain.py", "--run-dir", str(run), "--max-loss-pct", str(max_loss))
    step("⑥ 產生報告", "report.py", "--run-dir", str(run))

    alloc = load(run / "alloc.json")
    t = alloc["totals"]
    print(f"\n大盤方向：{market['direction_label']}（{market['reason']}）")
    if data["issues"]:
        print("資料提醒：" + "；".join(data["issues"]))
    print(f"預算 {args.budget:,.0f} 元｜投入 {t['invested']:,} 元｜保留現金 {t['cash_left']:,} 元\n")
    if alloc["orders"]:
        print(f"{'角色':<8}{'代號':<8}{'名稱':<12}{'股數':>8}  {'約需金額':>8}  {'停損價':>8}")
        for o in alloc["orders"]:
            print(f"{ROLE.get(o['role'], o['role']):<8}{o['code']:<8}{o['name']:<12}"
                  f"{o['qty']:>8,}  {o['total_paid']:>8,}  {o['stop_price']:>8}")
        print(f"\n全部停損最多虧 {t['max_loss_if_all_stopped']:,} 元（預算的 {t['max_loss_pct_of_budget']}%）")
    else:
        print("本次不建議買進，全部保留現金。")
        if market["direction"] == "short" and not args.want_short:
            print("（大盤偏空。若要用反向 ETF 做空，加上 --want-short 重新執行。）")
    for w in alloc["warnings"]:
        print(f"⚠ {w}")

    report = OUTPUT_DIR / f"budget_picks_{today_str()}.html"
    print(f"\n報告：{report}\n本結果僅供學習與模擬，不構成投資建議。")
    if args.open:
        webbrowser.open(report.resolve().as_uri())


if __name__ == "__main__":
    main()
