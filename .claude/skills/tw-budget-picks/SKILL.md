---
name: tw-budget-picks
description: 依使用者預算推薦台股配置（ETF／個股／混合），先判斷大盤做多、觀望或偏空，再產出股數、停損價與最大虧損。當使用者說「我有 X 萬可以買什麼」「幫我依預算選股」「推薦股票」「要做多還是做空」或輸入 /tw-budget-picks 時使用。
argument-hint: "[預算] [etf|stock|mixed] [low|mid|high]"
---

# 預算選股（tw-budget-picks）

課堂專題用的投資學習工具。由 5 個 Agent 分工：資料、市場環境、選股、配置風控、審核解說。
**所有數字由 `scripts/` 裡的 Python 計算；Agent 與你都不能自己編股價、股數或停損價。**

腳本統一用 `.claude/skills/tw-budget-picks/scripts/run.sh <腳本> [參數]` 執行（在專案根目錄）。

## 1. 問清楚需求

從使用者的話或參數取得以下資訊；缺少的才用 AskUserQuestion 一次問完：

| 項目 | 選項 | 預設 |
|---|---|---|
| 預算（元） | 任何金額；快捷：1 萬、3 萬、5 萬、10 萬 | 必填 |
| 投資模式 | `mixed` 混合（核心 ETF＋衛星個股）、`etf`、`stock` | `mixed` |
| 可承受虧損 | `low` 5%、`mid` 10%、`high` 20%（全部停損時占預算） | `mid` |

「萬」要換算成元（3 萬 = 30000）。做空意願先不問，等確定偏空再問。

## 2. 建立執行資料夾

```
RUN_DIR=$(.claude/skills/tw-budget-picks/scripts/run.sh new_run.py)
```

## 3. 資料與市場環境（同時執行）

在同一則回覆中，用 Agent 工具同時啟動兩個 Agent，prompt 都要附上 `RUN_DIR` 的完整路徑：

- `tw-data`：檢查資料
- `tw-market`：判斷方向

讀兩者回報：
- 資料 `usable: false` → 停止，告訴使用者原因與解法（例如先執行 `tw_stage2_v5.py --force`）。
- 讀 `RUN_DIR/market.json` 的 `direction`。若為 `short`，用 AskUserQuestion 問使用者：「大盤偏空，要空手觀望（建議），還是用反向 ETF 做空（最多投入預算 30%）？」

## 4. 選股

啟動 `tw-picker`，提供：RUN_DIR、模式、方向，偏空且使用者要做空時加 `--want-short`。

## 5. 配置風控

啟動 `tw-allocator`，提供：RUN_DIR、預算、風險等級、`--max-loss-pct`（low=5、mid=10、high=20）。

## 6. 審核解說

啟動 `tw-reviewer`，提供：RUN_DIR、使用者可承受的虧損 %。

- 回報第一行 `verdict` 為 `redo`：依 `redo_args` 再啟動一次 `tw-allocator`，然後再審核一次。**最多重算 1 次**；第二次仍是 `redo` 就照現況出報告，並在回覆中說明。
- `pass`：報告已產生在 `output/budget_picks_<日期>.html`。

## 7. 回覆使用者

用繁體中文、白話，給大學生看：

1. 一句話結論：方向（做多／觀望／偏空）、投入多少、保留多少現金。
2. 下單清單表格：代號、名稱、股數（張／零股）、約需金額、停損價。
3. 全部停損最多虧多少元。
4. 報告路徑（並用 `open` 指令打開）。
5. 結尾固定一句：「本結果僅供學習與模擬，不構成投資建議。」

不要把 5 個 Agent 的完整回報貼給使用者。
