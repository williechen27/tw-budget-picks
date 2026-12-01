# tw-budget-picks：台股預算選股系統

輸入預算，系統先判斷大盤該**做多、觀望還是偏空**，再告訴你「買哪幾檔、各買幾股、停損在哪、最多虧多少」。
專為預算不多的大學生設計，支援零股，也可以輸入任何金額。

選股規則來自 Stan Weinstein 的階段分析法，沿用本專案的 `tw_stage2_v5.py` 篩選程式。整套流程分成 5 個 Agent，各自負責一段工作。

> ⚠️ 本專案為課堂專題，僅供投資學習與模擬，不構成任何投資建議。

---

## 範例結果

2026-11-25 實際執行（預算 3 萬、混合模式、可承受虧損 10%）：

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

需要 **Python 3.12** 與 **Git**。Windows 和 macOS 都可以使用。

### Windows（PowerShell）

1. 安裝 [Python 3.12](https://www.python.org/downloads/)，安裝畫面記得勾選 **Add python.exe to PATH**。
2. 安裝 [Git for Windows](https://git-scm.com/download/win)。
3. 開啟 PowerShell，執行：

```powershell
git clone https://github.com/williechen27/tw-budget-picks.git
cd tw-budget-picks

py -3.12 -m venv .venv            # 建立虛擬環境（只需一次）
.venv\Scripts\Activate.ps1        # 啟用虛擬環境（每次開新視窗都要）
pip install -r requirements.txt

# 第一次要先建立資料庫：下載 95 檔股票的 2 年日K，約 10–30 秒
python tw_stage2_v5.py --force
```

如果啟用虛擬環境時出現「已停用指令碼執行」，先執行一次：
`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`

### macOS

```bash
git clone https://github.com/williechen27/tw-budget-picks.git
cd tw-budget-picks

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python tw_stage2_v5.py --force
```

---

## 使用方式

一行指令完成全部步驟：

```
python tw_stage2_v5.py --force
python scripts/run_all.py --budget 30000
```

若要改用 0050 還原價作為 RS 基準，資料建立與一鍵執行都要指定：

```powershell
python tw_stage2_v5.py --force --rs-benchmark 0050
python scripts/run_all.py --budget 30000 --rs-benchmark 0050
```

### Stage

| Stage | 意義 | 判斷方式 | 系統處理 |
|---|---|---|---|
| Stage 1 | 打底／整理期 | 股價接近或低於 MA150，均線沒有明顯下跌 | 觀察，不作為主要買進標的 |
| Stage 2 | 上升期 | 股價高於 MA150，且 MA150 明顯向上 | 系統主要挑選的階段 |
| Stage 3 | 做頭／高檔整理期 | 股價仍高於 MA150，但均線上升趨勢變平 | 小心追高，留意動能轉弱 |
| Stage 4 | 下跌期 | 股價低於 MA150，且 MA150 明顯向下 | 避免買進，持有中通常考慮出場 |
| Stage 0 | 資料不足 | 沒有足夠資料計算 MA150 | 不進行判斷 |

### 指定股票／ETF 個別分析

如果想單獨查看某一檔標的，可以輸入代號與模擬預算。股票會讀取本機 Stage 2 指標資料；ETF 會即時計算同一套趨勢指標，並沿用相同的手續費、停損價與最大虧損算法。

```powershell
python scripts/analyze_symbol.py --symbol 2330 --budget 30000 --out output/2330.json --html output/2330.html
```

也可以分析 ETF：

```powershell
python scripts/analyze_symbol.py --symbol 0050 --budget 30000 --html output/0050.html
```

輸入不存在的代號、資料庫沒有該檔資料，或預算不足以買進 1 股時，程式會輸出清楚的警告。結果僅供投資教育與模擬使用，不構成投資建議。

（請先啟用虛擬環境。Windows 與 macOS 指令相同。）

```
大盤方向：觀望（大盤為Stage 1 打底，上升期股票占 33%、下跌期占 33%，方向不明確）
預算 30,000 元｜投入 14,919 元｜保留現金 15,081 元

角色      代號      名稱                股數      約需金額       停損價
核心ETF   0050    元大台灣50           113    10,456      85.0
衛星個股    2891    中信金               21     1,449      63.3
...
全部停損最多虧 1,259 元（預算的 4.2%）
報告：output/budget_picks_2026-11-27.html
```

| 參數 | 說明 | 預設 |
|---|---|---|
| `--budget` | 預算（元），任何金額 | 必填 |
| `--mode` | `mixed` 混合（核心 ETF＋衛星個股）、`etf`、`stock` | `mixed` |
| `--risk` | 可承受虧損：`low` 5%、`mid` 10%、`high` 20%（全部停損時占預算）；也影響核心 ETF 比例 | `mid` |
| `--max-loss-pct` | 自訂可承受虧損 %，超過會發出警告 | 依 `--risk` |
| `--want-short` | 大盤偏空時模擬配置反向 ETF；不加則偏空時空手 | 不做空 |
| `--rs-benchmark` | RS 相對強度基準：`twii` 加權指數、`0050` 0050 還原價 | `twii` |
| `--refresh` | 資料過期時先自動補抓（14:30 以後才會執行） | 不補抓 |
| `--open` | 完成後用瀏覽器打開報告 | 不打開 |

### 逐步執行（除錯或修改單一步驟時使用）

每一步的結果存成 JSON，交給下一步使用。

**Windows（PowerShell）**

```powershell
$R = python scripts/new_run.py                                        # 建立本次執行的資料夾
python scripts/data_check.py --refresh --out $R/data.json             # ① 資料檢查
python scripts/market_regime.py --out $R/market.json                  # ② 大盤方向
$DIR = (Get-Content $R/market.json -Encoding utf8 | ConvertFrom-Json).direction
python scripts/pick.py --mode mixed --direction $DIR --out $R/picks.json   # ③ 選股
python scripts/allocate.py --budget 30000 --risk mid --max-loss-pct 10 `
  --market $R/market.json --picks $R/picks.json --out $R/alloc.json   # ④ 配置風控
python scripts/explain.py --run-dir $R --max-loss-pct 10              # ⑤ 白話解說
python scripts/report.py --run-dir $R                                 # ⑥ 報告
```

**macOS（bash／zsh）**

```bash
R=$(python scripts/new_run.py)
python scripts/data_check.py --refresh --out $R/data.json
python scripts/market_regime.py --out $R/market.json
DIR=$(python -c "import json;print(json.load(open('$R/market.json'))['direction'])")
python scripts/pick.py --mode mixed --direction $DIR --out $R/picks.json
python scripts/allocate.py --budget 30000 --risk mid --max-loss-pct 10 \
  --market $R/market.json --picks $R/picks.json --out $R/alloc.json
python scripts/explain.py --run-dir $R --max-loss-pct 10
python scripts/report.py --run-dir $R
```

`explain.py` 依規則寫出白話解說 `$R/review.md`（結論、選股理由、出場規則、風險提醒）。也可以改用自己寫的解說覆蓋這個檔案，再執行 `report.py`。

---

## 運作方式

```
使用者輸入（預算、模式、可承受虧損）
        │
  ┌─────┴─────┐
 ① 資料      ② 市場環境        ← 兩者互不相依，可同時執行
  └─────┬─────┘
 ③ 選股
        │
 ④ 配置風控  ◀──┐ 審核不通過就退回重算
        │       │
 ⑤ 審核解說 ────┘
        │
   HTML 報告  output/budget_picks_<日期>.html
```

**設計原則：數字一律由程式計算，判斷和解說另外處理。** 每次執行的 JSON 存在 `output/skill_runs/<時間>/`，方便檢查每一步的結果。

| Agent | 負責什麼 | 腳本 | 輸出 |
|---|---|---|---|
| ① 資料 | 確認資料是最新的；和證交所／櫃買中心同一天的官方收盤價交叉比對 | `data_check.py` | `data.json` |
| ② 市場環境 | 判斷大盤在第幾個 Stage，以及多少股票在上升期／下跌期 | `market_regime.py` | `market.json` |
| ③ 選股 | 用 Stage 2 規則挑個股與 ETF，附上白話理由 | `pick.py` | `picks.json` |
| ④ 配置風控 | 換算整張／零股、手續費、停損價、最大虧損，限制產業集中 | `allocate.py` | `alloc.json` |
| ⑤ 審核解說 | 檢查趨勢是否穩定、產業是否集中、虧損是否超過上限，寫成白話解說並彙整成報告 | `explain.py`、`report.py` | `review.md`、`report.html` |

### 大盤方向怎麼判斷

| 大盤狀態 | 方向 | 系統怎麼做 |
|---|---|---|
| 加權指數 Stage 2，且 ≥ 50% 股票在上升期 | 做多 | 投入 100% |
| 長期為做多，但近 5／20 日出現至少兩項急跌訊號 | 做多（風險警示） | 方向維持做多，但先投入 50% |
| 其他情況 | 觀望 | 投入 50%，其餘保留現金 |
| 加權指數 Stage 4，且 ≥ 50% 股票在下跌期 | 偏空 | 預設空手；選擇做空時，才配置反向 ETF（最多 30%、最多持有 20 個交易日） |

急跌警示不會直接把長期 Stage 改判成偏空。系統會檢查以下訊號，至少兩項同時成立才降低做多投入比例至 50%：

- 近 20 個交易日下跌至少 8%
- 近 5 個交易日下跌至少 5%
- 收盤跌破 MA20 且 MA20 斜率轉負
- 收盤跌破 MA60
- Stage 4 股票占比至少 35%

這些門檻是第一版風控規則，尚未完成歷史回測，不能視為最佳化後的投資策略。

### 個股怎麼挑

1. **Stage 2 才考慮**：股價在 150 日均線之上，而且均線往上。
2. **評分（0–100）**：剛突破均線、相對強度接近一年高點、MACD 轉強、有量、離均線約 7% 的股票分數較高。
3. **排序**：過去 5 天上榜次數多的優先，再依分數越接近 58 分越好。回測顯示高分股常常已經漲過頭。
4. **出場規則**：跌 8% 停損；賺 30% 先賣一半；從最高點回落 8% 出場；轉成 Stage 4 全部賣出；持有 90 天獲利不到 5% 出場。

### 怎麼配置

- **預算越多，檔數越多**：1 萬以下 1–2 檔；1–10 萬 2–4 檔；10–50 萬 4–6 檔；50 萬以上 6–10 檔。
- **混合模式**：核心 ETF 占 50–80%（依風險等級調整），其餘買衛星個股。
- **同一產業最多占衛星部位的 40%**。產業先合併成大類再計算，例如「銀行」併入「金融」、「IC設計」併入「半導體」，分類表在 `common.py`。ETF 模式中，大盤型 ETF 只留一檔。
- 手續費用未打折費率估算，整股每筆最低 20 元、零股最低 1 元；證交稅個股 0.3%、ETF 0.1%。這些參數都可以在 `common.py` 調整。

---

## 專案結構

```
.
├── tw_stage2_v5.py          # 每日選股程式（Weinstein Stage 2），本系統的資料來源
├── tw_official.py           # 官方資料（證交所／櫃買中心）與本機價格庫
├── tw_backtest.py           # 實盤推薦回測
├── tw_backtest_hist.py      # 2019–2026 歷史回測
├── requirements.txt
├── tests/test_core.py       # 單元測試（手續費、停損、零股、配置、日期）
└── scripts/
    ├── run_all.py           # 一鍵執行全部步驟
    ├── common.py            # 共用設定：手續費、停損、ETF 名單、預算級距、產業分類
    ├── new_run.py           # 建立執行資料夾
    ├── data_check.py        # ① 資料
    ├── market_regime.py     # ② 市場環境
    ├── pick.py              # ③ 選股
    ├── allocate.py          # ④ 配置風控
    ├── explain.py           # ⑤ 白話解說（規則版）
    └── report.py            # ⑤ 報告
```

`output/`（資料庫、報告、log）不放進 git，每個人在自己的電腦上產生。

---

## 資料來源（混合）

| 資料 | 來源 | 用途 |
|---|---|---|
| 個股、ETF、加權指數 2 年日K | Yahoo Finance（`yfinance`） | **主要來源**，所有技術指標都用這份資料計算 |
| 上市／上櫃當日行情、加權指數收盤 | 證交所、櫃買中心官方網站 | **備援＋核對**：Yahoo 缺當日資料時自動補上；並與資料庫同一天的收盤價比對，差異超過 1% 就警告 |
| 三大法人買賣超、融資融券餘額（上市／上櫃） | 證交所、櫃買中心官方網站 | **參考資訊**：顯示在選股理由中，**未納入評分** |

運作方式（程式在 `tw_official.py`）：

1. 每次下載的 Yahoo 日K都存進本機價格庫（資料庫的 `prices` 表）。
2. Yahoo 缺當日資料時（整個掛掉或某檔沒更新），用「本機歷史＋官方當日收盤」補成完整日K，並在 log 顯示各來源檔數。
3. 籌碼資料存在 `chips` 表。融資融券約晚上 9 點才公布，所以每次執行也會補抓前一個交易日。
4. 上櫃逐檔法人資料目前顯示外資及陸資、投信；完整自營商逐檔資料尚未納入，畫面不會將它誤稱為完整三大法人。

注意事項：

- **14:30 以後**的資料才算定案；Yahoo 盤中回傳的是還在變動的價格。
- Yahoo 歷史是還原權值價、官方是實際成交價。只補最新一天時兩者相同；若 Yahoo 連續多天失敗且期間有除權息，補上的價格會有落差，Yahoo 恢復後會自動覆蓋。
- 本機價格庫需要先累積歷史（成功跑過一次即可），官方資料才能接手補資料。
- 證交所有頻率限制，程式每次請求間隔 1.5 秒。

## 回測結果

2019–2026，95 檔大型股，10 檔持股，含交易成本：

| 策略 | 年化報酬 | Sharpe | 最大回撤 |
|---|---|---|---|
| 目前規則（越接近 58 分越優先） | 約 33% | 約 2.0 | 小於 −20% |
| 舊規則（分數越高越優先） | 26.1% | 1.61 | −20.5% |
| 0050 買進持有 | 29.0% | 1.32 | −33.8% |

**目前規則在回測中報酬略勝 0050，主要優勢是跌得比較少。** 但回測用的是「現在的」大型股名單，有存活者偏差，實際表現可能較差。
勝率不到一半，主要靠少數大漲股獲利，所以一定要守停損。

---

## 已知限制與待辦（給組員迭代）

- [x] **網頁介面（本機版）**：`app.py` 已提供預算配置與指定標的分析；部署成公開網址仍待處理。
- [ ] **籌碼資料納入評分**：上市與上櫃法人、融資目前只顯示不評分；要先回測才能加進評分。上櫃逐檔自營商資料尚未納入。
- [ ] **歷史資料完全改用官方來源**：目前 2 年歷史仍依賴 Yahoo；若要完全脫離，需用官方資料逐日回補並自行計算還原權值。
- [ ] **做空規則未回測**：「50% 股票在同一 Stage」的門檻、反向 ETF 規則都是暫定值。
- [ ] **RS 基準待比較**：預設使用加權指數；可用 `--rs-benchmark 0050` 改用 0050 還原價，正式掃描、ETF 選股、Streamlit 與歷史回測都支援此選項，先完成歷史回測再決定預設值。
- [ ] **國定假日**：資料新鮮度只判斷週末，國定假日會被誤判成資料過期。
- [ ] **選股範圍**：固定 95 檔大型股，回測有存活者偏差。
- [x] **大盤判斷落後**：已加入近 5／20 日跌幅、MA20／MA60 與 Stage 4 寬度的急跌警示；目前只降低做多投入比例，門檻仍待回測。
- [ ] **第二版加分項**：Stage 4 個股的偏空觀察名單（只列出、不給配置）。

### 網頁介面現況與後續部署

**目標**：現在要開終端機、打指令才能使用，對評分的同學和一般大學生門檻太高。做一個網頁版，用滑鼠輸入預算、按一個按鈕就能看到建議，並部署成網址讓同學直接打開。

**工具**：[Streamlit](https://streamlit.io/)（Python 網頁框架，不需要寫 HTML／JavaScript）。

**介面草圖**

```
┌─────────────────────────────────────┐
│  台股預算選股                        │
│                                     │
│  預算：[ 30000 ] 元                  │
│  [1萬] [3萬] [5萬] [10萬]            │
│  模式：(•) 混合  ( ) ETF  ( ) 個股    │
│  可承受虧損：  低 ──●── 高           │
│                                     │
│        [ 產生建議 ]                  │
├─────────────────────────────────────┤
│  方向：觀望｜投入 14,919｜現金 15,081 │
│  全部停損最多虧 1,259 元              │
│  ┌ 下單清單表格 ┐                   │
│  └ 白話解說   ┘                    │
│  [下載完整報告]                      │
│  ⚠ 僅供學習與模擬，不構成投資建議      │
└─────────────────────────────────────┘
```

**目前已完成**

1. 根目錄已有 `app.py`，`requirements.txt` 已加入 `streamlit`。
2. **不重寫計算邏輯。** 網頁透過既有腳本產生資料夾與報告，並支援 RS 基準比較。
3. 輸入元件：
   - 預算：`st.number_input`，加上 1 萬／3 萬／5 萬／10 萬快捷按鈕
   - 模式：`st.radio`（混合／ETF／個股）
   - 可承受虧損：`st.select_slider`（低 5%／中 10%／高 20%）
   - 做空：只在大盤判定為「偏空」時顯示勾選框，並說明風險
4. 輸出：
   - 上方用 `st.metric` 顯示方向、投入金額、保留現金、最大虧損
   - 下單清單用 `st.dataframe`（代號、名稱、股數、金額、停損價、理由）
   - 白話解說：直接顯示 `review.md`（`st.markdown`）
   - `st.download_button` 下載完整 HTML 報告
   - 資料有問題時（`data.json` 的 `issues`）用 `st.warning` 顯示
   - 頁面底部固定顯示免責聲明
5. 目前網頁不會自動執行完整資料更新；若資料庫不存在或資料過期，請先在終端機執行 `python tw_stage2_v5.py --force`。

**部署（讓同學用網址打開）**

1. 到 [Streamlit Community Cloud](https://streamlit.io/cloud) 用 GitHub 帳號登入
2. 選這個 repo、`main` 分支、主程式 `app.py`
3. repo 是私人的，需授權 Streamlit 讀取（或由 repo 擁有者改成公開）
4. 雲端每次重新啟動都會重建資料庫，第一次打開約需等 30–60 秒；資料不會永久保存

**尚未完成**

- [ ] 部署成網址，手機也能開
- [ ] README 補上網頁版的使用說明與網址

## 網頁版快速啟動

專案根目錄的 `app.py` 提供 Streamlit 網頁，包含預算配置與指定標的分析：

```powershell
pip install -r requirements.txt
streamlit run app.py
```

瀏覽器開啟終端機顯示的本機網址即可使用；網頁和終端機共用同一套計算腳本。

## 測試

修改 `scripts/` 或 `tw_official.py` 後，先跑測試確認計算沒被改壞（不需要網路與資料庫，約 1 秒）：

```bash
python -m unittest discover tests -v
```

新增功能時，請一併在 `tests/` 加上對應的測試。

**自動測試（GitHub Actions）**：每次推程式碼或發 Pull Request，GitHub 會自動在雲端的 **Windows 與 macOS** 上安裝套件、跑單元測試、下載真實資料並跑完整流程（含 README 的 PowerShell 逐步指令）。結果在 repo 的 **Actions** 分頁，紅色叉叉代表有東西壞了，請先修好再合併。

## 協作方式

- `main`：穩定版本，隨時都要能跑。**不要直接在 `main` 上改程式。**
- 每個人從 `main` 開自己的分支，改完發 Pull Request（PR）回 `main`，審核通過、自動測試是綠勾勾才合併。

### 開始一項新工作

```bash
git switch main
git pull                              # 先拿到最新版本
git switch -c feature/backtest-short  # 開自己的分支，名稱描述要做的事
```

### 改完之後

```bash
python -m unittest discover tests     # 測試全部通過
python scripts/run_all.py --budget 30000   # 實際跑一次

git add -A
git commit -m "簡短說明改了什麼"
git push -u origin feature/backtest-short
```

推上去後，到 GitHub repo 頁面按 **Compare & pull request**，確認是 `base: main` ← `compare: 你的分支`，寫下改了什麼、怎麼測試的，再按 **Create pull request**。

### 合併前

- PR 頁面下方的自動測試要是**綠勾勾**；紅叉叉就點進去看錯誤訊息，修好再推一次。
- 至少請一位組員看過再按 **Merge pull request**。
- 合併後，其他人開始新工作前記得 `git switch main` 再 `git pull`。

## 常見問題

**Q：Windows 上出現 `python` 不是內部或外部命令？**
重新安裝 Python 並勾選 **Add python.exe to PATH**，或改用 `py -3.12` 代替 `python`。記得先啟用虛擬環境（`.venv\Scripts\Activate.ps1`）。

**Q：Windows 畫面中文變亂碼？**
請用 **PowerShell** 或 **Windows Terminal**，不要用舊版「命令提示字元」。程式本身已統一用 UTF-8 輸出，報告 HTML 不受影響。

**Q：剛建好資料庫，`tw_stage2_v5.py` 顯示「本日推薦 = 0」？**
正常。「最終推薦」需要過去 5 天中至少 3 天上榜，新資料庫只有 1 天紀錄，要每天執行累積幾天後才會出現。`run_all.py` 的配置不受影響。

**Q：執行時說找不到資料庫？**
先執行 `python tw_stage2_v5.py --force`。

**Q：資料檢查說資料過期？**
如果當天是國定假日（台股休市）可以忽略。否則加上 `--refresh` 重跑 `data_check.py`，它會在 14:30 以後自動補抓資料。

**Q：macOS 排程（launchd）更新系統後就不跑了？**
到「系統設定 → 隱私權與安全性 → 完整取用磁碟」加入 Python 和 `/usr/bin/caffeinate`。
如果 `launchctl print` 顯示 `spawn failed`，檢查 log 檔是否被加上 `com.apple.macl` 屬性；有的話把 log 檔改名，讓系統重新建立。
