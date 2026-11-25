# tw-budget-picks：台股預算選股 Skill

輸入預算，系統先判斷大盤該**做多、觀望還是偏空**，再告訴你「買哪幾檔、各買幾股、停損在哪、最多虧多少」。
專為預算不多的大學生設計，支援零股，也可以輸入任何金額。

選股規則來自 Stan Weinstein 的階段分析法，沿用本專案的 `tw_stage2_v5.py` 篩選程式。整套流程由 Claude Code 的 1 個 Skill 加 5 個 Agent 組成。

> ⚠️ 本專案為課堂專題，僅供投資學習與模擬，不構成任何投資建議。

---

## 使用範例

在專案根目錄開啟 Claude Code，輸入：

```
/tw-budget-picks 30000 mixed mid
```

| 參數 | 說明 | 選項 |
|---|---|---|
| 預算 | 任何金額（元） | 例如 `10000`、`30000`、`1000000` |
| 模式 | 要買什麼 | `mixed` 混合（預設）、`etf`、`stock` |
| 可承受虧損 | 全部停損時最多虧預算的幾 % | `low` 5%、`mid` 10%（預設）、`high` 20% |

參數也可以省略，直接說「我有 3 萬可以買什麼？」，Claude 會再問缺少的資訊。

**2026-11-25 實際執行結果（預算 3 萬、混合模式、可承受虧損 10%）：**

> 大盤方向不明，建議觀望：只投入一半預算，其餘保留現金。

| 角色 | 標的 | 股數 | 約需金額 | 停損價 |
|---|---|---|---|---|
| 核心 ETF | 0050 元大台灣50 | 116 股零股 | 10,490 | 83.05 |
| 衛星個股 | 2891 中信金 | 22 股零股 | 1,452 | 60.6 |
| 衛星個股 | 2618 長榮航 | 32 股零股 | 1,464 | 42.0 |
| 衛星個股 | 2379 瑞昱 | 2 股零股 | 1,400 | 643.0 |

全部停損最多虧 1,251 元（預算的 4.2%）。報告另外輸出成 HTML，內容包含選股理由、出場規則和風險提醒。

---

## 安裝

需要 Python 3.12 與 [Claude Code](https://claude.com/claude-code)。

```bash
git clone https://github.com/williechen27/tw-budget-picks.git
cd tw-budget-picks
git switch feature/budget-skill
pip install -r requirements.txt

# 第一次要先建立資料庫：下載 95 檔股票的 2 年日K，約 10–30 秒
python tw_stage2_v5.py --force
```

如果 `python` 不是你安裝套件的那個環境，用環境變數指定：

```bash
export TW_PYTHON=/path/to/your/python
```

---

## 運作方式

```
使用者輸入（預算、模式、可承受虧損）
        │
  Skill 主流程 ─── .claude/skills/tw-budget-picks/SKILL.md
        │
  ┌─────┴─────┐
 ① 資料      ② 市場環境        ← 兩者同時執行
  └─────┬─────┘
 ③ 選股
        │
 ④ 配置風控  ◀──┐ 審核不通過就退回重算（最多 1 次）
        │       │
 ⑤ 審核解說 ────┘
        │
   HTML 報告  output/budget_picks_<日期>.html
```

**設計原則：數字一律由 Python 計算，Agent 只負責判斷、檢查和解說。** 這樣可以避免 AI 編出不存在的股價或停損價。
Agent 之間用 JSON 檔交接，每次執行的檔案存在 `output/skill_runs/<時間>/`。

| Agent | 負責什麼 | 腳本 | 輸出 |
|---|---|---|---|
| ① 資料 `tw-data` | 確認資料是最新的；和證交所官方收盤價交叉比對 | `data_check.py` | `data.json` |
| ② 市場環境 `tw-market` | 判斷大盤在第幾個 Stage，以及多少股票在上升期／下跌期 | `market_regime.py` | `market.json` |
| ③ 選股 `tw-picker` | 用 Stage 2 規則挑個股與 ETF，標出趨勢不穩的候選 | `pick.py` | `picks.json` |
| ④ 配置風控 `tw-allocator` | 換算整張／零股、手續費、停損價、最大虧損，限制產業集中 | `allocate.py` | `alloc.json` |
| ⑤ 審核解說 `tw-reviewer` | 從反方角度挑毛病，用白話寫解說，產出報告 | `report.py` | `review.md`、HTML |

### 大盤方向怎麼判斷

| 大盤狀態 | 方向 | 系統怎麼做 |
|---|---|---|
| 加權指數 Stage 2，且 ≥ 50% 股票在上升期 | 做多 | 投入 100% |
| 其他情況 | 觀望 | 投入 50%，其餘保留現金 |
| 加權指數 Stage 4，且 ≥ 50% 股票在下跌期 | 偏空 | 預設空手；使用者選擇做空時，才配置反向 ETF（最多 30%、最多持有 20 個交易日） |

### 個股怎麼挑

1. **Stage 2 才考慮**：股價在 150 日均線之上，而且均線往上。
2. **評分（0–100）**：剛突破均線、相對強度接近一年高點、MACD 轉強、有量、離均線約 7% 的股票分數較高。
3. **排序**：過去 5 天上榜次數多的優先，再依分數越接近 58 分越好。回測顯示高分股常常已經漲過頭。
4. **出場規則**：跌 8% 停損；賺 30% 先賣一半；從最高點回落 8% 出場；轉成 Stage 4 全部賣出；持有 90 天獲利不到 5% 出場。

### 怎麼配置

- **預算越多，檔數越多**：1 萬以下 1–2 檔；1–10 萬 2–4 檔；10–50 萬 4–6 檔；50 萬以上 6–10 檔。
- **混合模式**：核心 ETF 占 50–80%（依可承受虧損調整），其餘買衛星個股。
- **同一產業最多占衛星部位的 40%。**
- 手續費用未打折費率估算，整股每筆最低 20 元、零股最低 1 元；證交稅個股 0.3%、ETF 0.1%。這些參數都可以在 `common.py` 調整。

---

## 專案結構

```
.
├── tw_stage2_v5.py          # 每日選股程式（Weinstein Stage 2），Skill 的資料來源
├── tw_backtest.py           # 實盤推薦回測
├── tw_backtest_hist.py      # 2019–2026 歷史回測
├── requirements.txt
└── .claude/
    ├── agents/              # 5 個 Agent 的定義
    │   ├── tw-data.md
    │   ├── tw-market.md
    │   ├── tw-picker.md
    │   ├── tw-allocator.md
    │   └── tw-reviewer.md
    └── skills/tw-budget-picks/
        ├── SKILL.md         # 主流程
        └── scripts/
            ├── common.py        # 共用設定：手續費、停損、ETF 名單、預算級距
            ├── run.sh           # 自動挑選 Python 環境
            ├── new_run.py
            ├── data_check.py
            ├── market_regime.py
            ├── pick.py
            ├── allocate.py
            └── report.py
```

`output/`（資料庫、報告、log）不放進 git，每個人在自己的電腦上產生。

### 不經 Claude，單獨測試腳本

```bash
S=.claude/skills/tw-budget-picks/scripts
R=$($S/run.sh new_run.py)
$S/run.sh data_check.py    --out $R/data.json
$S/run.sh market_regime.py --out $R/market.json
$S/run.sh pick.py          --mode mixed --direction neutral --out $R/picks.json
$S/run.sh allocate.py      --budget 30000 --risk mid --max-loss-pct 10 \
                           --market $R/market.json --picks $R/picks.json --out $R/alloc.json
$S/run.sh report.py        --run-dir $R
```

---

## 資料來源與回測

- **股價**：Yahoo Finance（`yfinance`），盤後 14:30 以後才是定案資料。
- **交叉比對**：證交所 OpenAPI 全市場日報。證交所資料會晚一天，所以比對的是前一個交易日。
- **回測**（2019–2026，95 檔大型股，10 檔持股，含交易成本）：

  | 策略 | 年化報酬 | Sharpe | 最大回撤 |
  |---|---|---|---|
  | 目前規則（越接近 58 分越優先） | 約 33% | 約 2.0 | 小於 −20% |
  | 舊規則（分數越高越優先） | 26.1% | 1.61 | −20.5% |
  | 0050 買進持有 | 29.0% | 1.32 | −33.8% |

  **目前規則在回測中報酬略勝 0050，主要優勢是跌得比較少。** 但回測用的是「現在的」大型股名單，有存活者偏差，實際表現可能較差。
  勝率不到一半，主要靠少數大漲股獲利，所以一定要守停損。

---

## 已知限制（給組員迭代）

- [ ] **做空規則未回測**：「50% 股票在同一 Stage」的門檻、反向 ETF 規則都是暫定值。
- [ ] **RS 基準偏差**：個股用還原權值價，加權指數不含息，高殖利率股的 RS 會偏高。可改用 0050 還原價當基準。
- [ ] **產業分類不一致**：「金融」與「銀行」被當成不同產業，產業上限會漏掉。
- [ ] **國定假日**：資料新鮮度只判斷週末，國定假日會被誤判成資料過期。
- [ ] **選股範圍**：固定 95 檔大型股，回測有存活者偏差。
- [ ] **大盤判斷落後**：急跌時 150 日均線仍上彎，可能被判成「打底」而不是「下跌」。可以加入近 20 日跌幅等條件。
- [ ] **第二版加分項**：Stage 4 個股的偏空觀察名單（只列出、不給配置）。

## 協作方式

- `main`：穩定版本
- `feature/budget-skill`：初版開發中
- 迭代請從 `feature/budget-skill` 開自己的分支，例如 `feature/backtest-short`、`feature/etf-list`，完成後發 Pull Request。

## 常見問題

**Q：執行時說找不到資料庫？**
先執行 `python tw_stage2_v5.py --force`。

**Q：`/tw-budget-picks` 沒出現，或找不到 Agent？**
Skill 和 Agent 在 Claude Code 啟動時載入。請在專案根目錄重新開啟 Claude Code。

**Q：macOS 排程（launchd）更新系統後就不跑了？**
到「系統設定 → 隱私權與安全性 → 完整取用磁碟」加入 Python 和 `/usr/bin/caffeinate`。
如果 `launchctl print` 顯示 `spawn failed`，檢查 log 檔是否被加上 `com.apple.macl` 屬性；有的話把 log 檔改名，讓系統重新建立。
