"""
⑤ 審核解說 Agent 使用：把各 Agent 的 JSON 與白話解說組成 HTML 報告。

用法：
    python scripts/report.py --run-dir output/skill_runs/<時間>
需要的檔案：data.json、market.json、picks.json、alloc.json；
review.md（解說文字）若不存在，會用 explain.py 依規則自動產生
輸出：<run-dir>/report.html，並複製一份到 output/budget_picks_<日期>.html
"""
from __future__ import annotations

import argparse
import html
import re
import shutil
from pathlib import Path

from common import OUTPUT_DIR, load, today_str
from explain import write_review

DISCLAIMER = ("本報告由課堂專題的程式自動產生，僅供投資學習與模擬使用，"
              "不構成任何投資建議。股市有風險，請自行判斷並承擔損益。")


def md_to_html(md: str) -> str:
    """極簡 Markdown 轉換：標題、清單、粗體、段落。"""
    out, in_list = [], False
    for line in md.splitlines():
        s = line.strip()
        s_html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(s))
        if s.startswith(("- ", "* ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{s_html[2:]}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if not s:
            continue
        if s.startswith("### "):
            out.append(f"<h4>{s_html[4:]}</h4>")
        elif s.startswith("## "):
            out.append(f"<h3>{s_html[3:]}</h3>")
        elif s.startswith("# "):
            out.append(f"<h3>{s_html[2:]}</h3>")
        else:
            out.append(f"<p>{s_html}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def fmt(n) -> str:
    return f"{n:,.0f}" if isinstance(n, (int, float)) else str(n)


def render(run: Path) -> str:
    data, market = load(run / "data.json"), load(run / "market.json")
    alloc = load(run / "alloc.json")
    review = (run / "review.md").read_text(encoding="utf-8") if (run / "review.md").exists() else ""
    t = alloc["totals"]
    idx = market.get("index", {})
    role_name = {"core": "核心 ETF", "satellite": "衛星個股", "etf": "ETF", "inverse": "反向 ETF"}

    rows = "".join(
        f"<tr><td>{role_name.get(o['role'], o['role'])}</td>"
        f"<td><b>{html.escape(o['code'])}</b> {html.escape(o['name'])}</td>"
        f"<td>{o['price']}</td><td>{fmt(o['qty'])} 股<br><small>{html.escape(o['order_note'])}</small></td>"
        f"<td>{fmt(o['total_paid'])}</td><td class='neg'>{o['stop_price']}</td>"
        f"<td class='neg'>-{fmt(o['max_loss_if_stopped'])}</td>"
        f"<td><small>{'<br>'.join(html.escape(x) for x in o['reasons'])}</small></td></tr>"
        for o in alloc["orders"]
    ) or "<tr><td colspan='8'>本次不建議買進任何標的，全部保留現金。</td></tr>"

    warns = alloc.get("warnings", []) + data.get("issues", [])
    warn_html = "".join(f"<li>{html.escape(w)}</li>" for w in warns)
    notes_html = "".join(f"<li>{html.escape(n)}</li>" for n in alloc.get("notes", []))
    direction_cls = {"long": "pos", "short": "neg"}.get(market["direction"], "mid")

    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>預算選股報告 {today_str()}</title>
<style>
:root {{ --bg:#0d1117; --card:#161b22; --line:#30363d; --text:#e6edf3; --muted:#8b949e;
        --pos:#3fb950; --neg:#f85149; --mid:#d29922; --accent:#58a6ff; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--text);
       font-family:-apple-system,"PingFang TC","Noto Sans TC",sans-serif; line-height:1.6; }}
main {{ max-width:1100px; margin:0 auto; padding:24px 16px 48px; }}
h1 {{ font-size:24px; margin:0 0 4px; }} h2 {{ font-size:18px; margin:32px 0 12px; }}
.sub {{ color:var(--muted); font-size:13px; }}
.tiles {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; margin-top:20px; }}
.tile {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:12px 16px; }}
.tile .k {{ color:var(--muted); font-size:12px; }} .tile .v {{ font-size:22px; font-weight:600; }}
.pos {{ color:var(--pos); }} .neg {{ color:var(--neg); }} .mid {{ color:var(--mid); }}
.scroll {{ overflow-x:auto; }}
table {{ width:100%; border-collapse:collapse; font-size:14px; min-width:760px; }}
th,td {{ text-align:left; padding:10px 8px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-weight:500; font-size:12px; }}
small {{ color:var(--muted); }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:8px; padding:4px 20px; }}
.warn {{ border-color:var(--mid); }}
footer {{ color:var(--muted); font-size:12px; margin-top:32px; }}
</style></head><body><main>
<h1>預算選股報告</h1>
<div class="sub">{today_str()}｜資料日期 {html.escape(str(data.get('db_latest_date')))}｜預算 {fmt(alloc['budget'])} 元｜模式 {alloc['mode']}｜風險 {alloc['risk']}</div>

<div class="tiles">
  <div class="tile"><div class="k">方向建議</div><div class="v {direction_cls}">{html.escape(market['direction_label'])}</div></div>
  <div class="tile"><div class="k">投入金額</div><div class="v">{fmt(t['invested'])}</div></div>
  <div class="tile"><div class="k">保留現金</div><div class="v">{fmt(t['cash_left'])}</div></div>
  <div class="tile"><div class="k">全部停損最多虧</div><div class="v neg">-{fmt(t['max_loss_if_all_stopped'])}</div><div class="k">占預算 {t['max_loss_pct_of_budget']}%</div></div>
</div>

<h2>大盤判斷</h2>
<div class="card"><p>{html.escape(market['reason'])}。加權指數 {idx.get('close','-')}，
距 150 日均線 {idx.get('pct_vs_ma150','-')}%，近 20 日 {idx.get('change_20d_pct','-')}%。</p></div>

<h2>下單清單</h2>
<div class="scroll"><table>
<tr><th>角色</th><th>標的</th><th>參考價</th><th>股數</th><th>約需金額</th><th>停損價</th><th>停損最多虧</th><th>選它的理由</th></tr>
{rows}
</table></div>
{f'<ul>{notes_html}</ul>' if notes_html else ''}

{f'<h2>注意事項</h2><div class="card warn"><ul>{warn_html}</ul></div>' if warn_html else ''}

<h2>白話解說</h2>
<div class="card">{md_to_html(review) or '<p>（尚未產生解說）</p>'}</div>

<footer>參考價為最近收盤價，實際成交價會不同。手續費以未打折費率與最低手續費估算。<br>{DISCLAIMER}</footer>
</main></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()
    run = Path(args.run_dir)
    if not (run / "review.md").exists():
        write_review(run)          # 沒有人工／AI 解說時，用規則版自動產生
    out = run / "report.html"
    out.write_text(render(run), encoding="utf-8")
    copy = OUTPUT_DIR / f"budget_picks_{today_str()}.html"
    shutil.copy(out, copy)
    print(str(copy))


if __name__ == "__main__":
    main()
