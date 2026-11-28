# AGENTS.md：交接手冊

給接手這個專案的 AI 程式助理（Codex 等）。開始任何工作前先讀完這份文件；給人類組員看的說明在 `README.md`。

最後更新：2026-11-28

---

## 1. 一分鐘了解專案

- **是什麼**：課堂分組專題（4 人，同學互評）。輸入預算 → 判斷大盤做多／觀望／偏空 → 產出「買哪幾檔、各買幾股（整張／零股）、停損價、全部停損最多虧多少」，加上白話解說與 HTML 報告。對象是預算不多的大學生。
- **選股方法**：Stan Weinstein 階段分析（Stage 2 = 股價在上升的 150 日均線之上），沿用 `tw_stage2_v5.py`。
- **定位**：投資**學習與模擬**工具，不是投資建議。所有輸出都要附免責聲明。
- **現況**：初版完成並合併到 `main`（PR #1、#2），GitHub Actions 在 Windows／macOS 全綠。接下來由三位組員各選一個方向迭代（見第 8 節）。
- **Repo**：https://github.com/williechen27/tw-budget-picks （私人；擁有者 `williechen27`，三位組員為 write 權限）

---

## 2. 與使用者合作的規則（必須遵守）

| 規則 | 說明 |
|---|---|
| **一律用繁體中文回覆** | 包含進度回報。程式碼、指令、檔名保持原樣。 |
| **commit／PR 不加任何 AI 署名** | 不要加 `Co-Authored-By`、`Generated with …` 之類的行。歷史紀錄已清除過，不要再加回來。 |
| **作者是 williechen27** | 本機 git 設定：`williechen27 <179612051+williechen27@users.noreply.github.com>`。不要改成其他名字或信箱。 |
| **README 不提任何 AI 工具** | README 是給同學看的，使用方式一律寫成直接執行 Python 指令。 |
| **不直接推到 `main`** | 開分支 → 發 PR → 自動測試綠勾 → 由使用者（或發 PR 的組員）合併。**不要自己合併 PR**，除非使用者明確要求。 |
| **數字由程式計算** | 股價、股數、費用、停損價一律由 `scripts/` 計算；說明文字不得自行編造數字。 |
| **誠實回報** | 測試失敗就貼出錯誤；沒驗證過的事明說沒驗證。 |
| **改寫歷史、force push、刪分支、改 repo 公開狀態** | 先問使用者。 |

使用者是大學生，對 git／終端機不熟：給操作步驟時要具體到每一行指令，並說明那一行在做什麼。

---

## 3. 環境

### 一般（組員與 CI）

- Python **3.12**，套件見 `requirements.txt`（yfinance、pandas、numpy、requests，版本已固定）。
- 組員三人都用 **Windows**（PowerShell + `.venv`），擁有者用 macOS。所有改動都必須在 Windows 能跑。

### 擁有者的 Mac（只有這台有）

- Python 環境：conda env `stock` → `/Users/willie/miniforge3/envs/stock/bin/python`（系統的 `python3` 沒有 yfinance）。
- 每日自動排程：launchd `~/Library/LaunchAgents/com.willie.tw-stage2-screener.plist`
  - 平日 15:30、17:30 加每 30 分鐘巡檢，執行 `caffeinate -s <stock python> tw_stage2_v5.py`，工作目錄是本專案根目錄。
  - **排程跑的是這個資料夾目前所在分支的程式**，所以本機平常要停在 `main`。
  - log：`output/launchd.log`；成功標記：`output/last_success.txt`。
  - 檢查狀態：`launchctl print gui/$(id -u)/com.willie.tw-stage2-screener`
- 本機有幾個舊的備份分支（`backup-*`、`backup2-*`、`feature/budget-skill`、`docs/web-ui-task`），是改寫歷史前的備份或已合併的分支，**沒有推上 GitHub，不要推**；使用者確認後可刪除。

---

## 4. 架構

```
使用者輸入（預算、模式、風險）
   │
   ├─ ① data_check.py      資料是否最新；與證交所／櫃買中心同日官方收盤價比對   → data.json
   ├─ ② market_regime.py   加權指數 Stage + 市場寬度 → long / neutral / short   → market.json
   ├─ ③ pick.py            Stage 2 個股與 ETF 候選、白話理由、籌碼資訊           → picks.json
   ├─ ④ allocate.py        整張／零股、手續費、停損價、最大虧損、產業上限         → alloc.json
   └─ ⑤ explain.py         規則版白話解說 → review.md；report.py → HTML 報告
```

- 一鍵執行：`scripts/run_all.py`（依序以子程序呼叫上面各腳本）。
- 每次執行的中間檔：`output/skill_runs/<日期_時間>/`；報告：`output/budget_picks_<日期>.html`（同日覆蓋）。
- 資料來源與資料庫由 `tw_stage2_v5.py`（每日選股主程式）建立，Skill 腳本只讀資料庫。

### 檔案地圖

| 檔案 | 用途 |
|---|---|
| `tw_stage2_v5.py` | 每日選股主程式：下載資料、算指標（MA、MACD、RS、Stage、s2score）、寫資料庫、產生 `tw_summary_*.html`。**約 1,700 行，改動要小心。** |
| `tw_official.py` | 官方資料（TWSE／TPEx 日行情、加權指數、三大法人、融資融券）與本機價格庫 `PriceStore` |
| `scripts/common.py` | 共用設定：手續費、停損、ETF 名單、預算級距、產業分類、UTF-8 輸出、`UTF8_ENV` |
| `scripts/run_all.py` | 一鍵執行入口 |
| `scripts/data_check.py` 等 | 各步驟（見上圖） |
| `scripts/run.sh` | 只給擁有者 Mac 上的另一套 AI 助理設定使用；README 不再提及 |
| `tests/test_core.py` | 22 項單元測試（不需網路與資料庫） |
| `.github/workflows/test.yml` | CI：Windows＋macOS 安裝、單元測試、建資料庫、一鍵執行、PowerShell 逐步指令 |
| `tw_backtest.py`、`tw_backtest_hist.py` | 回測（實盤推薦、2019–2026 歷史重播） |
| `.claude/` | 擁有者 Mac 上另一套 AI 助理的設定（指令與子代理，引用 `scripts/` 路徑）。**不要刪除或改名**；若搬動 `scripts/` 檔案，要同步更新裡面的路徑。 |
| `output/` | 資料庫、報告、log（已在 `.gitignore`，**永遠不要 commit**） |

### 資料庫 `output/tw_weinstein.db`（SQLite）

| 表 | 內容 |
|---|---|
| `indicators` | 每檔每日指標（close、ma150、stage、s2score、rs_line、breakout_days…） |
| `daily_top10` | 每日 Top10（「過去 5 日 ≥ 3 次上榜」用） |
| `prices` | 本機價格庫，`source` = `yahoo` 或 `official` |
| `chips` | 三大法人買賣超（股）、融資融券餘額（張），僅上市 |
| `positions`、`daily_pnl` | 持倉追蹤（`--buy`／`--sell`／`--positions`） |

擁有者 Mac 上的資料庫有備份：`output/tw_weinstein.backup_20261113.db`、`backup_20261125.db`。大改資料表前先備份。

---

## 5. 常用指令

```bash
python tw_stage2_v5.py --force                 # 建立／更新資料庫（週末假日自動用最近交易日）
python scripts/run_all.py --budget 30000       # 一鍵執行；可加 --mode etf|stock --risk low|high --want-short --refresh --open
python -m unittest discover tests -v           # 單元測試，約 1 秒
gh pr checks <編號>                             # 查 PR 的 CI 結果
gh run view <run id> --log-failed               # 看 CI 失敗原因
```

**每次改完、發 PR 前**：單元測試通過 ＋ 實際跑一次 `run_all.py`。

---

## 6. 關鍵規則與數字（改動前先理解）

- **Stage**：收盤 > MA150 且 MA150 斜率 > 0.02 → Stage 2；收盤 > MA150 但走平 → 3；收盤 < MA150 且斜率 < −0.02 → 4；其餘 → 1。
- **排序**：`Config.TARGET_SCORE = 58`，分數越接近 58 越優先（回測顯示高分股常已過熱）。最終推薦 = 過去 5 日 ≥ 3 次進入每日 Top10。
- **出場**：−8% 停損；+30% 賣一半；獲利 > 15% 後從高點回落 8% 出場；轉 Stage 4 全出；90 天獲利 < 5% 出場。
- **大盤方向**（`market_regime.py`，門檻 `BREADTH = 0.5` 為暫定值）：指數 Stage 2 且 ≥50% 股票在 Stage 2 → long（投入 100%）；指數 Stage 4 且 ≥50% 在 Stage 4 → short（預設空手；`--want-short` 時反向 ETF 最多 30% 預算、最多持有 20 交易日）；其他 → neutral（投入 50%）。
- **配置**：預算級距決定檔數（<1 萬 1–2 檔、1–10 萬 2–4、10–50 萬 4–6、≥50 萬 6–10）；混合模式核心 ETF 占 50–80%；衛星個股同一產業大類最多 40%（`INDUSTRY_GROUPS`）；ETF 模式大盤型 ETF 只留一檔。
- **費用**：手續費 0.1425%（未打折），整股最低 20 元、零股最低 1 元；證交稅個股 0.3%、ETF 0.1%。停損價依台股升降單位向下取整。
- **回測結論**（2019–2026，95 檔大型股，10 檔持股）：目前規則年化約 33%、Sharpe 約 2.0；0050 為 29.0%／1.32／MDD −33.8%。**只能說「略勝 0050、主要優勢是跌得比較少、有存活者偏差」**，不要說成大幅超越或保證獲利。

---

## 7. 已知陷阱（都踩過）

| 陷阱 | 現況／做法 |
|---|---|
| **Windows 編碼是 cp950** | 印出 emoji 或部分中文經過管線會當掉。所有入口已 `reconfigure` 成 UTF-8；子程序一律 `subprocess.run(..., encoding="utf-8", env=UTF8_ENV)`；讀寫檔案一律指定 `encoding="utf-8"`。新增程式碼要照做。 |
| **週末／假日建不出資料庫** | 已修：`--force` 時若今天沒開盤，改用最近交易日。CI 在週六會測到這條路徑。 |
| **Yahoo 不穩** | 混合資料來源：Yahoo 為主，存進 `prices`；缺當日資料時用官方日行情補。官方 API 請求間隔 1.5 秒。2 年歷史仍依賴 Yahoo。 |
| **還原權值 vs. 實際價** | Yahoo 是還原權值價、官方是實際價；只補最新一天時相同。RS 基準（加權指數）不含息，高殖利率股 RS 偏高（待辦）。 |
| **盤中資料會跳動** | 14:30 以前不視為當日定案資料。 |
| **新資料庫「本日推薦 = 0」** | 正常，`daily_top10` 需累積數日。`run_all.py` 不受影響。 |
| **macOS 系統更新後排程停擺** | 曾因 `~/Documents` 權限與 log 檔 `com.apple.macl` 屬性導致 `spawn failed`（exit 78）。解法：完全磁碟取用權限加入 python3.12 與 caffeinate；log 檔改名讓系統重建。 |
| **私人 repo＋免費方案** | 無法設定 `main` 分支保護，規則只能靠大家遵守。若改成公開（需使用者同意）即可設定「必須 PR＋CI 通過＋1 人審核」。 |
| **GitHub token 權限** | `gh` 已有 `workflow` 權限，可修改 `.github/workflows/`。 |

---

## 8. 迭代分工與待辦

組員都用 Windows。分工（名字待組內確認）：

| 方向 | 內容 |
|---|---|
| A 資料與籌碼 | 上櫃股票的法人／融資資料、國定假日判斷、回測籌碼能否加進評分 |
| B 大盤方向與做空 | 回測偏空門檻與反向 ETF 規則、改善急跌時大盤判斷落後（MA150 仍上彎被判成打底）、RS 改用 0050 還原價 |
| C 選股與配置 | ETF 名單、券商手續費參數、擴充測試、第二版「偏空觀察名單」（Stage 4 個股，只列不配置） |
| D 網頁版與展示 ⭐優先 | Streamlit 網頁版並部署成網址；完整規格見 README「待辦：網頁介面」 |

**合併策略**：每個 PR 通過就各自合併，不等最後一起合；一個 PR 只做一件事。`run_all.py` 拆成可重用函式（D 的工作）建議最先合併。README、`common.py`、`run_all.py` 是共用檔案，容易衝突。

完整待辦清單在 README「已知限制與待辦」。

---

## 9. 尚未決定的事（不要自行假設）

1. 繳交與上台報告日期
2. 組員各自認領哪個方向
3. ETF 名單要收哪幾檔
4. 示範用網頁版現場操作，或另備跑好的報告頁
5. repo 維持私人或改公開

---

## 10. 接手後的建議第一步

1. `git switch main && git pull`，確認在最新版本。
2. `python -m unittest discover tests -v` 全部通過。
3. `python scripts/run_all.py --budget 30000` 能產出報告。
4. `gh pr list`、`gh run list --limit 5` 看有沒有組員的 PR 或失敗的 CI。
5. 有任何不確定，先用繁體中文問使用者。
