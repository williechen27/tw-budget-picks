# 台股預算選股 Skill（課堂專題）

輸入預算，判斷大盤該做多、觀望還是偏空，產出「買哪幾檔、各買幾股、停損在哪、最多虧多少」的配置建議。
選股規則沿用 Weinstein Stage 2 篩選程式 `tw_stage2_v5.py`。

> 本專案僅供投資學習與模擬，不構成投資建議。

## 快速開始

1. 安裝套件（Python 3.12）：`pip install -r requirements.txt`
2. 建立資料庫（第一次約 1–2 分鐘，會下載 95 檔股票 2 年日K）：
   ```
   python tw_stage2_v5.py --force
   ```
3. 如果 `python` 不是你裝套件的那個，設定環境變數：`export TW_PYTHON=/path/to/python`
4. 在專案根目錄開啟 Claude Code，輸入：
   ```
   /tw-budget-picks 30000 mixed mid
   ```
   報告會輸出到 `output/budget_picks_<日期>.html`。

## 架構

```
使用者輸入（預算、模式、可承受虧損）
        │
  Skill 主流程  .claude/skills/tw-budget-picks/SKILL.md
        │
  ┌─────┴─────┐
 ① tw-data   ② tw-market      ← 同時執行
  └─────┬─────┘
 ③ tw-picker
        │
 ④ tw-allocator  ◀──┐ 審核不通過，退回重算（最多 1 次）
        │           │
 ⑤ tw-reviewer ─────┘
        │
   HTML 報告
```

原則：**數字一律由 Python 腳本計算，Agent 只負責判斷、檢查與解說。**
Agent 之間透過 `output/skill_runs/<時間>/` 裡的 JSON 檔交接。

| Agent | 定義檔 | 腳本 | 輸出 |
|---|---|---|---|
| ① 資料 | `.claude/agents/tw-data.md` | `data_check.py` | `data.json` |
| ② 市場環境 | `.claude/agents/tw-market.md` | `market_regime.py` | `market.json` |
| ③ 選股 | `.claude/agents/tw-picker.md` | `pick.py` | `picks.json` |
| ④ 配置風控 | `.claude/agents/tw-allocator.md` | `allocate.py` | `alloc.json` |
| ⑤ 審核解說 | `.claude/agents/tw-reviewer.md` | `report.py` | `review.md`、`report.html` |

可調參數（手續費折扣、最低手續費、停損比例、ETF 名單、預算級距）集中在
`.claude/skills/tw-budget-picks/scripts/common.py`。

## 不經 Claude，單獨測試腳本

```
S=.claude/skills/tw-budget-picks/scripts
R=$($S/run.sh new_run.py)
$S/run.sh data_check.py --out $R/data.json
$S/run.sh market_regime.py --out $R/market.json
$S/run.sh pick.py --mode mixed --direction neutral --out $R/picks.json
$S/run.sh allocate.py --budget 30000 --risk mid --max-loss-pct 10 --market $R/market.json --picks $R/picks.json --out $R/alloc.json
$S/run.sh report.py --run-dir $R
```

## 初版已知限制（給組員迭代）

- **做空規則未回測**：市場方向的門檻（50% 股票在同一 Stage）與反向 ETF 規則都是暫定值，需要用 `tw_backtest_hist.py` 的資料回測。
- **RS 基準偏差**：個股用還原權值價，加權指數不含息，高殖利率股 RS 偏高。可改用 0050 還原價當基準。
- **產業分類**：「金融」與「銀行」被視為不同產業，產業上限檢查會漏掉；審核 Agent 會提醒，但最好統一分類。
- **國定假日**：資料新鮮度只判斷週末，國定假日會被誤判為資料過期。
- **選股範圍**：固定 95 檔大型股，有存活者偏差。
- **第二版加分項**：Stage 4 個股的偏空觀察名單（只列出、不給配置）。

## 分支規則

- `main`：穩定版本
- `feature/budget-skill`：初版開發
- 組員迭代請從 `feature/budget-skill` 開自己的分支，例如 `feature/backtest-short`、`feature/etf-list`，完成後發 PR。
