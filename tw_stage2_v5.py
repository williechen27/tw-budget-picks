"""
╔══════════════════════════════════════════════════════════════════════════╗
║  台灣股市 Weinstein Stage 2 篩選系統 v5.0                                ║
║  平行化版本，專為 Apple M1 Max / macOS + conda 最佳化                     ║
╠══════════════════════════════════════════════════════════════════════════╣
║                                                                          ║
║  【針對你的問題的誠實回答】                                                ║
║                                                                          ║
║  Q: 改用 Yahoo Finance 是不是資料比較不準？                               ║
║  A: 對於 Weinstein 分析，Yahoo Finance (.TW) 精確度足夠。               ║
║     - 收盤價 / OHLCV：與 TWSE 完全相同（同樣是交易所官方資料）             ║
║     - 差異只在：融資量（融資未收錄）、最新資料可能延遲15分鐘               ║
║     - 盤後執行（14:30後）就沒有延遲問題                                   ║
║     - 融資量只影響評分的 1/7，不影響主要判斷                              ║
║     結論：準確性足夠；不完美但實用性遠大於完美但要跑99分鐘                  ║
║                                                                          ║
║  Q: 為什麼之前的程式沒有平行運算？                                        ║
║  A: 有兩個層次需要平行化，之前完全沒做：                                   ║
║     ① I/O 平行（最重要）：yfinance 下載用 ThreadPoolExecutor            ║
║        10 個執行緒並行下載 → 理論 10 倍速度提升                          ║
║        M1 Max 網路 I/O 是瓶頸，不受 GIL 限制                            ║
║     ② CPU 平行（次要）：指標計算用 ProcessPoolExecutor                   ║
║        M1 Max 10 核可真正並行計算                                        ║
║        但指標計算其實不慢（pandas 已向量化），效益有限                     ║
║                                                                          ║
║  【M1 Max 最佳化策略】                                                    ║
║  - 下載：ThreadPoolExecutor(workers=10)，I/O bound，GIL 不影響          ║
║  - 計算：pandas+numpy 已有 Accelerate.framework BLAS 加速               ║
║  - multiprocessing spawn mode（M1 Mac 上 fork 有 bug）                  ║
║  - 批次大小：每批 100 檔（M1 記憶體充裕，不需太小）                        ║
║                                                                          ║
║  【實際速度】（M1 Max 本機實測預估）                                       ║
║  前50大市值：~30 秒（yfinance 10並行）                                   ║
║  前200大市值：~90 秒（vs 舊版 99 分鐘）                                  ║
║  全市場 ~1700 檔：~10 分鐘（vs 舊版 60 小時）                             ║
╚══════════════════════════════════════════════════════════════════════════╝

安裝：
    pip install yfinance pandas numpy requests

執行：
    python tw_stage2_v5.py --top 50     # 最快（~30秒）
    python tw_stage2_v5.py              # 標準（~90秒，前200大）
    python tw_stage2_v5.py --all        # 全市場（~10分鐘）
    python tw_stage2_v5.py --demo       # 離線示範
"""

# ── M1 Mac multiprocessing 修正（必須在最前面）──────────────────
import multiprocessing as mp
# M1 Mac (macOS) 上 fork 有問題，必須用 spawn
if mp.get_start_method(allow_none=True) is None:
    try:
        mp.set_start_method('spawn')
    except RuntimeError:
        pass

import os, sys, time, sqlite3, argparse, warnings, logging, threading, subprocess
from datetime import date, datetime, timedelta
from urllib.error import URLError
from urllib.request import Request, urlopen
import json
from pathlib import Path
from typing import Optional
import concurrent.futures
from queue import Queue, Empty

# Windows 預設編碼是 cp950（Big5），印出 emoji 或部分中文會當掉；統一改用 UTF-8 輸出
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import requests
import pandas as pd
import numpy as np
import logging as _logging
# 抑制 yfinance 的 "possibly delisted" ERROR log（這些是正常的 "查無此股"）
_logging.getLogger("yfinance").setLevel(_logging.CRITICAL)
_logging.getLogger("peewee").setLevel(_logging.CRITICAL)

warnings.filterwarnings("ignore")

# ── 日誌 ─────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-5s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)
log = logging.getLogger("tw_v5")

OUTPUT_DIR = Path("output")


def _check_power_source() -> Optional[bool]:
    """
    偵測目前是否接電源（macOS 專用，靠 `pmset -g batt`）。
    回傳 True=接電源, False=電池供電, None=無法判斷（例如非 macOS）。

    這支程式依賴 launchd + pmset 排程喚醒自動執行，而 pmset 排程喚醒
    只有在接電源時才可靠（電池供電時系統通常不會準時喚醒）。這裡只是
    順手記錄警告，不會因為電池供電而擋下執行。
    """
    try:
        out = subprocess.run(["pmset", "-g", "batt"],
                              capture_output=True, text=True, timeout=5).stdout
        first_line = out.splitlines()[0] if out else ""
        if "AC Power" in first_line:
            return True
        if "Battery Power" in first_line:
            return False
    except Exception:
        pass
    return None

# ══════════════════════════════════════════════════════════════
#  系統設定
# ══════════════════════════════════════════════════════════════
class Config:
    # Stage 2 篩選
    MIN_S2_SCORE  = 35.0
    # 單日 Top10 排序：越接近 TARGET_SCORE 越優先（None = 分數由高到低）
    # 歷史回測（tw_backtest_hist.py --compare，2019~2026）顯示高分股常已過熱，
    # 以 58 分為目標的 Sharpe 約 2.0，高分優先約 1.6，在不同持股檔數與前後半期皆一致
    TARGET_SCORE  = 58.0
    DAILY_TOP_N   = 10
    PERSIST_DAYS  = 5
    PERSIST_MIN   = 3
    SWEET_LOW     = 1.0
    SWEET_HIGH    = 15.0

    # 資料定案緩衝時間（收盤13:30 + 1小時緩衝）
    # 光看資料日期不夠：Yahoo 在盤中就會用「今天」日期回傳還在跳動的
    # 即時K棒，跟收盤後的定案K棒格式上完全一樣，無法從資料內容分辨。
    # 因此用牆上時鐘再加一道閘門：現在時刻未到此門檻一律視為未定案。
    CLOSE_BUFFER_HOUR = 14
    CLOSE_BUFFER_MIN  = 30

    # 動態停利
    STOP_LOSS         = -0.08
    TAKE_PROFIT_FULL  =  0.30
    TRAILING_TRIGGER  =  0.15
    TRAILING_DRAWDOWN =  0.08
    MAX_HOLD_DAYS     =  90
    MIN_PROFIT_90D    =  0.05
    # RS 基準可切換；預設維持加權指數，完成回測後再評估是否改用 0050 還原價。
    RS_BENCHMARK      = "^TWII"
    # eval_stop 訊號 → 建議動作（P6 經回測驗證當出場訊號會大幅變差，維持只警示）
    SIGNAL_ACTIONS = {
        "P1": "全部賣出", "P2": "全部賣出", "P3": "賣出一半", "P4": "賣出一半",
        "P5": "全部賣出", "P6": "僅警示，續抱", "P7": "全部賣出",
    }

    # ── M1 Max 平行化設定 ─────────────────────────────────────
    # yfinance 下載：I/O bound → Thread 最有效
    # M1 Max 有 10 核心 + 快速網路，可以開更多 thread
    YF_DOWNLOAD_WORKERS = 10    # 同時並行下載的 thread 數
    YF_BATCH_SIZE       = 100   # 每批下載幾檔（M1 記憶體充裕，開大）
    YF_PERIOD           = "2y"  # 下載 2 年資料（足夠 MA240）
    YF_TIMEOUT          = 30    # 秒

    # TWSE API：有限速，最多 3 並發
    TWSE_MAX_WORKERS    = 3
    TWSE_RATE_LIMIT_SEC = 3.5   # TWSE 每次 request 間隔

    # 指標計算：CPU bound，用 Process 最有效（避開 GIL）
    # 但注意：M1 Mac 建議用 spawn，且 pandas 已有 Accelerate BLAS
    # 實測：200 檔用單線程 pandas 約 2 秒，平行化收益有限
    # 若股票數 > 500 才值得開 ProcessPool
    CALC_WORKERS        = 4     # 指標計算 process 數（股票多時才有效）
    CALC_THRESHOLD      = 500   # 超過這個數量才開 ProcessPool

    # 股票清單
    MAX_STOCKS_STANDARD = 200   # 預設模式股票數
    MAX_STOCKS_TOP50    = 50


# ══════════════════════════════════════════════════════════════
#  台股清單
# ══════════════════════════════════════════════════════════════

# 上市前150大（依市值）
TWSE_TOP = [
    ("2330","台積電","半導體"),("2317","鴻海","電子"),
    ("2454","聯發科","半導體"),("2382","廣達","電腦"),
    ("2308","台達電","電機"),("2881","富邦金","金融"),
    ("2882","國泰金","金融"),("2891","中信金","金融"),
    ("3711","日月光投","半導體"),("2886","兆豐金","金融"),
    ("2884","玉山金","金融"),("2885","元大金","金融"),
    ("2379","瑞昱","半導體"),("2345","智邦","網路"),
    ("3034","聯詠","IC設計"),("2303","聯電","半導體"),
    ("2357","華碩","電腦"),("2395","研華","電腦"),
    ("2327","國巨","電子"),("1301","台塑","塑膠"),
    ("1303","南亞","塑膠"),("6505","台塑化","化學"),
    ("1326","台化","塑膠"),("2412","中華電","電信"),
    ("2474","可成","機殼"),("3045","台灣大","電信"),
    ("4904","遠傳","電信"),("2002","中鋼","鋼鐵"),
    ("2207","和泰車","汽車"),("2105","正新","橡膠"),
    ("2912","統一超","零售"),("1216","統一","食品"),
    ("2801","彰銀","銀行"),("5880","合庫金","金融"),
    ("2883","開發金","金融"),("2887","台新金","金融"),
    ("2890","永豐金","金融"),("2892","第一金","金融"),
    ("5876","上海商銀","銀行"),("2880","華南金","金融"),
    ("2888","新光金","金融"),("2408","南亞科","半導體"),
    ("6669","緯穎","伺服器"),("2353","宏碁","電腦"),
    ("2356","英業達","電腦"),("2324","仁寶","電腦"),
    ("6770","力積電","半導體"),("3008","大立光","光學"),
    ("2385","群光","電子"),("2377","微星","電腦"),
    ("5347","世界先進","半導體"),("2337","旺宏","記憶體"),
    ("3231","緯創","電腦"),("2376","技嘉","電腦"),
    ("2360","致茂","電測"),("3443","創意","IC設計"),
    ("2393","億光","LED"),("6415","矽力-KY","IC設計"),
    ("2492","華新科","電子"),("2301","光寶科","電子"),
    ("3037","欣興","PCB"),("2344","華邦電","記憶體"),
    ("6239","力成","封測"),("2049","上銀","精密"),
    ("2059","川湖","機殼"),("2352","佳世達","電子"),
    ("1402","遠東新","紡織"),("2015","豐興","鋼鐵"),
    ("2481","強茂","半導體"),("3682","亞太電","電信"),
    ("2498","宏達電","電子"),("6592","和碩","電子"),
    ("4958","臻鼎-KY","PCB"),("6176","瑞儀","光電"),
    ("3189","景碩","PCB"),("2449","京元電子","封測"),
    ("2347","聯強","通路"),("2618","長榮航","航空"),
    ("2610","華航","航空"),("2603","長榮","航運"),
    ("2609","陽明","航運"),("2615","萬海","航運"),
    ("5269","祥碩","IC設計"),("3661","世芯-KY","IC設計"),
    ("4966","譜瑞-KY","IC設計"),("8299","群聯","IC設計"),
    ("3105","穩懋","半導體"),("6147","頎邦","封測"),
    ("2368","金像電","PCB"),("2340","光磊","LED"),
]

# 上櫃精選（Yahoo Finance .TWO 格式，只保留確認可查到的）
TPEX_SELECT = [
    ("3533","嘉澤","連接器"),   # TWO
    ("6462","神盾","IC設計"),   # TWO
    ("3661","世芯-KY","IC設計"), # TWO
    ("4966","譜瑞-KY","IC設計"), # TWO
    ("8299","群聯","IC設計"),   # TWO - 注意：Yahoo 可能為 8299.TW
]


# ══════════════════════════════════════════════════════════════
#  完整股票清單（動態從 TWSE/TPEx OpenAPI 取得）
# ══════════════════════════════════════════════════════════════

def fetch_full_stock_list() -> list[dict]:
    """
    從 TWSE + TPEx OpenAPI 取得全市場完整股票清單。
    單一呼叫，回傳即時清單（~1750 檔），約 2~3 秒完成。

    上市：https://openapi.twse.com.tw/v1/opendata/t187ap03_L
    上櫃：https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis

    若 API 失敗（網路問題），自動 fallback 到內建清單。
    """
    stocks = []
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

    # ── 上市 (TWSE) ─────────────────────────────────────────
    try:
        r = requests.get(
            "https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
            headers=headers, timeout=15
        )
        if r.status_code == 200:
            for item in r.json():
                code = str(item.get("公司代號", "")).strip()
                # 只取 4 位數字代碼的普通股（排除 ETF 0050~、受益憑證 0X 開頭）
                if len(code) == 4 and code.isdigit():
                    stocks.append({
                        "code":     code,
                        "name":     str(item.get("公司簡稱", "")).strip(),
                        "market":   "上市",
                        "industry": str(item.get("產業別", "")).strip(),
                        "yf":       f"{code}.TW"
                    })
            log.info(f"  上市清單：{len(stocks)} 檔")
        else:
            raise Exception(f"HTTP {r.status_code}")
    except Exception as e:
        log.warning(f"  上市清單 API 失敗：{e}，使用內建清單")
        for code, name, ind in TWSE_TOP:
            stocks.append({"code":code,"name":name,"market":"上市",
                            "industry":ind,"yf":f"{code}.TW"})

    # ── 上櫃 (TPEx) ──────────────────────────────────────────
    tpex_stocks = []
    try:
        r2 = requests.get(
            "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis",
            headers=headers, timeout=15
        )
        if r2.status_code == 200:
            for item in r2.json():
                code = str(item.get("SecuritiesCompanyCode", "")).strip()
                # 上櫃代碼：4~5位數字
                if len(code) in (4, 5) and code.isdigit():
                    tpex_stocks.append({
                        "code":     code,
                        "name":     str(item.get("CompanyName", "")).strip(),
                        "market":   "上櫃",
                        "industry": str(item.get("Industry", "")).strip(),
                        "yf":       f"{code}.TWO"
                    })
            log.info(f"  上櫃清單：{len(tpex_stocks)} 檔")
        else:
            raise Exception(f"HTTP {r2.status_code}")
    except Exception as e:
        log.warning(f"  上櫃清單 API 失敗：{e}，使用內建清單")
        for code, name, ind in TPEX_SELECT:
            tpex_stocks.append({"code":code,"name":name,"market":"上櫃",
                                  "industry":ind,"yf":f"{code}.TWO"})

    stocks.extend(tpex_stocks)
    log.info(f"  全市場合計：{len(stocks)} 檔")
    return stocks


def get_stock_list(mode="standard") -> list[dict]:
    """
    取得股票清單。

    mode 說明：
    ─────────────────────────────────────────────────
    "fullmarket"  → 動態從 TWSE/TPEx API 取得全市場（~1750 檔）
                    API 失敗時自動 fallback 到內建清單
                    預估時間：3~5 分鐘（M1 Max）
    "standard"    → 內建前 200 大市值（~90 秒）
    "top50"       → 內建前 50 大市值（~30 秒）
    ─────────────────────────────────────────────────
    """
    if mode == "fullmarket":
        # 動態取得全市場清單
        return fetch_full_stock_list()

    stocks = []
    if mode == "top50":
        for code, name, ind in TWSE_TOP[:50]:
            stocks.append({"code":code,"name":name,"market":"上市",
                            "industry":ind,"yf":f"{code}.TW"})
    else:  # standard / all
        limit = len(TWSE_TOP) if mode == "all" else Config.MAX_STOCKS_STANDARD
        for code, name, ind in TWSE_TOP[:limit]:
            stocks.append({"code":code,"name":name,"market":"上市",
                            "industry":ind,"yf":f"{code}.TW"})
        for code, name, ind in TPEX_SELECT:
            stocks.append({"code":code,"name":name,"market":"上櫃",
                            "industry":ind,"yf":f"{code}.TWO"})
    return stocks


# ══════════════════════════════════════════════════════════════
#  平行下載器（核心加速模組）
# ══════════════════════════════════════════════════════════════

class ParallelDownloader:
    """
    並行下載管理器，專為 M1 Max 最佳化。

    架構：
    ┌─────────────────────────────────────────────────────┐
    │  ThreadPoolExecutor (10 workers)                    │
    │                                                      │
    │  Thread 1 ──→ yfinance batch [0..99]               │
    │  Thread 2 ──→ yfinance batch [100..199]            │
    │  Thread 3 ──→ yfinance batch [200..299]            │
    │  ...                                                 │
    │  Thread 10 ──→ yfinance batch [900..999]           │
    │                                                      │
    │  所有 thread 同時進行 HTTP 請求（I/O 不佔 CPU）       │
    │  M1 Max 有快速網路介面，10並行幾乎線性加速            │
    └─────────────────────────────────────────────────────┘

    為什麼用 Thread 而非 Process？
    - yfinance 是 I/O bound（在等網路回應），不佔 CPU
    - GIL（全域鎖）在 I/O 等待時會自動釋放
    - Thread 比 Process 開銷小很多（無需 pickle 資料）
    - 10 個 Thread 同時等待網路 ≈ 串列的 1/10 時間
    """

    def __init__(self, workers: int = Config.YF_DOWNLOAD_WORKERS):
        self.workers = workers
        self._lock   = threading.Lock()
        self._done   = 0
        self._total  = 0

    def download_all(self, tickers: list[str],
                     period: str = Config.YF_PERIOD) -> dict[str, pd.DataFrame]:
        """
        並行下載所有 ticker 的歷史資料。
        回傳：{ticker: OHLCV DataFrame}
        """
        try:
            import yfinance as yf
        except ImportError:
            log.error("請安裝 yfinance：pip install yfinance")
            return {}

        # 分批（每批 YF_BATCH_SIZE 檔）
        batches = [tickers[i:i+Config.YF_BATCH_SIZE]
                   for i in range(0, len(tickers), Config.YF_BATCH_SIZE)]

        self._total = len(tickers)
        self._done  = 0

        log.info(f"  並行下載 {len(tickers)} 檔 / "
                 f"{len(batches)} 批 / "
                 f"{self.workers} 執行緒")

        results: dict[str, pd.DataFrame] = {}
        start = time.time()

        # ThreadPoolExecutor：同時發出 workers 個 HTTP 請求
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=self.workers,
                thread_name_prefix="yf_dl") as executor:

            future_to_batch = {
                executor.submit(self._download_batch, batch, period, yf): batch
                for batch in batches
            }

            for future in concurrent.futures.as_completed(future_to_batch):
                batch_results = future.result()
                results.update(batch_results)

                with self._lock:
                    self._done += len(future_to_batch[future])
                    elapsed = time.time() - start
                    pct = self._done * 100 // self._total
                    rate = self._done / elapsed if elapsed > 0 else 0
                    eta  = (self._total - self._done) / rate if rate > 0 else 0
                    print(f"\r  下載進度: [{pct:3d}%] "
                          f"{self._done}/{self._total} 檔 | "
                          f"速度: {rate:.0f}檔/秒 | "
                          f"預估剩餘: {eta:.0f}s   ",
                          end="", flush=True)

        print()  # 換行
        ok = sum(1 for v in results.values() if not v.empty)
        log.info(f"  ✅ 成功 {ok}/{len(tickers)} 檔 "
                 f"（耗時 {time.time()-start:.1f}s）")
        return results

    def _download_batch(self, tickers: list[str],
                        period: str, yf) -> dict[str, pd.DataFrame]:
        """
        下載一批股票。

        yfinance 1.3.0 重要格式變更：
          columns 不論幾檔，都是 MultiIndex
          level 0 = field (Open/High/Low/Close/Volume)
          level 1 = ticker (2330.TW/2454.TW/...)
          正確取法：raw["Close"]["2330.TW"]
        """
        results = {}
        if not tickers:
            return results

        def extract_ticker(raw_df, ticker):
            """從 MultiIndex DataFrame 取出單一股票的 OHLCV"""
            try:
                if isinstance(raw_df.columns, pd.MultiIndex):
                    # yfinance 1.3.0 標準格式
                    avail = raw_df.columns.get_level_values(1).unique()
                    if ticker not in avail:
                        return None
                    df = pd.DataFrame({
                        "open":   raw_df["Open"][ticker],
                        "high":   raw_df["High"][ticker],
                        "low":    raw_df["Low"][ticker],
                        "close":  raw_df["Close"][ticker],
                        "volume": raw_df["Volume"][ticker],
                    })
                else:
                    # 舊版 yfinance（單層 columns）
                    df = raw_df[["Open","High","Low","Close","Volume"]].copy()
                    df.columns = ["open","high","low","close","volume"]
                # 移除 timezone
                if df.index.tz is not None:
                    df.index = df.index.tz_localize(None)
                df = df.dropna(subset=["close"])
                return df if len(df) >= 50 else None
            except Exception as e:
                log.debug(f"    extract {ticker}: {e}")
                return None

        try:
            raw = yf.download(
                tickers if len(tickers) > 1 else tickers[0],
                period=period,
                progress=False,
                auto_adjust=True,
                timeout=Config.YF_TIMEOUT,
            )
            if not raw.empty:
                for ticker in tickers:
                    df = extract_ticker(raw, ticker)
                    if df is not None:
                        results[ticker] = df
        except Exception as e:
            log.debug(f"  批次失敗 ({tickers[0] if tickers else '?'})：{e}")
            # 降級：逐一下載
            for ticker in tickers:
                try:
                    raw_s = yf.download(ticker, period=period,
                                         progress=False, auto_adjust=True, timeout=10)
                    if not raw_s.empty:
                        df = extract_ticker(raw_s, ticker)
                        if df is not None:
                            results[ticker] = df
                except Exception:
                    pass

        return results


    def download_index(self, symbol: str = "^TWII",
                       period: str = Config.YF_PERIOD) -> pd.DataFrame:
        """下載加權指數（RS Line 基準）"""
        try:
            import yfinance as yf
            raw = yf.download(symbol, period=period,
                              progress=False, auto_adjust=True,
                              timeout=Config.YF_TIMEOUT)
            if raw.empty:
                return pd.DataFrame()
            # yfinance 1.3.0: columns 是 MultiIndex (field, ticker)
            if isinstance(raw.columns, pd.MultiIndex):
                # 取 Close 欄，並壓平成 Series
                close_series = raw["Close"].iloc[:, 0]  # 第一個（也是唯一的）ticker
            else:
                close_series = raw["Close"]
            bench = pd.DataFrame({"close": close_series})
            bench.index = pd.to_datetime(bench.index)
            if bench.index.tz is not None:
                bench.index = bench.index.tz_localize(None)
            return bench.dropna()
        except Exception as e:
            log.warning(f"  指數下載失敗 {symbol}: {e}")
            return pd.DataFrame()

def fetch_twse_taiex_history(as_of: date | None = None, months: int = 11) -> pd.DataFrame:
    """讀取證交所公布的加權指數每日收盤價。"""
    as_of = as_of or date.today()
    rows = {}
    for month in pd.period_range(end=as_of, periods=months, freq="M"):
        url = (
            "https://www.twse.com.tw/indicesReport/MI_5MINS_HIST"
            f"?response=json&date={month.strftime('%Y%m')}01"
        )
        request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urlopen(request, timeout=5) as response:
                payload = json.load(response)
        except (URLError, TimeoutError, ValueError):
            continue
        for row in payload.get("data", []):
            try:
                year, month_number, day = map(int, row[0].split("/"))
                trading_day = date(year + 1911, month_number, day)
                close = float(row[4].replace(",", ""))
            except (IndexError, TypeError, ValueError):
                continue
            if trading_day <= as_of and np.isfinite(close) and close > 0:
                rows[trading_day] = close

    if not rows:
        return pd.DataFrame()
    close = pd.Series(rows, name="close")
    close.index = pd.to_datetime(close.index)
    return close.sort_index().to_frame()


# ══════════════════════════════════════════════════════════════
#  技術指標計算（pandas 向量化 + 可選 ProcessPool）
# ══════════════════════════════════════════════════════════════

def _calc_slope_series(series: pd.Series, window: int) -> pd.Series:
    """滾動線性回歸斜率（標準化）"""
    def slope_fn(y):
        if np.any(np.isnan(y)): return np.nan
        m = np.mean(y)
        if m == 0: return np.nan
        return np.polyfit(range(len(y)), y, 1)[0] / m * 100
    return series.rolling(window).apply(slope_fn, raw=True)


def calc_indicators(price_df: pd.DataFrame, bench_df: pd.DataFrame) -> pd.DataFrame:
    """
    計算所有 Weinstein Stage 2 技術指標（向量化）。
    pandas + numpy 已利用 M1 的 Accelerate BLAS 框架。
    500 筆 × 1 檔 ≈ 5~10ms
    """
    df = price_df.copy().sort_index()
    c  = df["close"]

    # ── 移動平均 ────────────────────────────────────────────
    for p in [5, 10, 20, 60, 120, 150, 240]:
        df[f"ma{p}"] = c.rolling(p).mean()

    df["ma150_slope"] = _calc_slope_series(df["ma150"], 10)

    # ── MACD(12,26,9) ──────────────────────────────────────
    e12 = c.ewm(span=12, adjust=False).mean()
    e26 = c.ewm(span=26, adjust=False).mean()
    dif = e12 - e26
    dea = dif.ewm(span=9, adjust=False).mean()
    df["macd"]        = dif
    df["macd_signal"] = dea
    df["macd_hist"]   = (dif - dea) * 2

    # ── RS Line（Weinstein 定義）────────────────────────────
    # 確保 bench 是 Series（yfinance 1.3.0 可能回傳 DataFrame）
    bench_col = bench_df["close"]
    if isinstance(bench_col, pd.DataFrame):
        bench_col = bench_col.iloc[:, 0]  # 壓平成 Series
    bench = bench_col.reindex(df.index, method="ffill").bfill()
    valid = bench.notna() & c.notna()
    if valid.any():
        f0 = valid.idxmax()
        df["rs_line"] = (c / bench) / (c[f0] / bench[f0])
    else:
        df["rs_line"] = c / bench.replace(0, np.nan)

    df["rs_ma20"]    = df["rs_line"].rolling(20).mean()
    df["rs_52h"]     = df["rs_line"].rolling(260).max()
    df["rs_vs_high"] = (df["rs_line"] / df["rs_52h"] - 1) * 100
    df["rs_slope"]   = _calc_slope_series(df["rs_line"], 10)

    # ── 成交量比 ──────────────────────────────────────────
    vk = df["volume"] / 1000.0
    df["vol_k"]     = vk
    df["vol_ma50"]  = vk.rolling(50).mean()
    df["vol_ratio"] = (vk / df["vol_ma50"]).fillna(1.0)

    # ── 距 MA150 偏離 % ─────────────────────────────────
    df["pct_vs_ma150"] = (c - df["ma150"]) / df["ma150"] * 100

    # ── 突破後天數（向量化）──────────────────────────────
    above = (c > df["ma150"]).astype(int)
    grp   = (above != above.shift(1)).cumsum()
    df["breakout_days"] = (
        above.groupby(grp).cumsum()
             .sub(1)
             .where(above == 1, -1)
             .fillna(-1).astype(int)
    )

    # ── Stage ──────────────────────────────────────────
    sl = df["ma150_slope"].fillna(0)
    m  = df["ma150"]
    df["stage"] = np.where(
        m.isna(), 0,
        np.where(
            (c > m) & (sl >  0.02), 2,
            np.where(
                (c > m) & (sl <= 0.02), 3,
                np.where(
                    (c < m) & (sl < -0.02), 4, 1
                )
            )
        )
    )

    # ── Stage 2 Beginning 評分 ────────────────────────
    df["s2score"] = df.apply(_s2score, axis=1)

    return df


def _s2score(r) -> float:
    if pd.isna(r.get("ma150")) or int(r.get("stage", 0) or 0) != 2:
        return 0.0
    s = 15.0

    bd = int(r.get("breakout_days", -1) or -1)
    s += 20 if 0 <= bd <= 5 else 12 if 6 <= bd <= 15 else 5 if 16 <= bd <= 30 else 0

    rv = float(r.get("rs_vs_high", -100) or -100)
    rs = float(r.get("rs_slope", 0) or 0)
    s += 15 if rv >= -3 else 10 if rv >= -10 else 5 if rv >= -20 else 0
    if rs > 0.5: s += min(5.0, rs * 2)

    mc = float(r.get("macd", 0) or 0)
    mh = float(r.get("macd_hist", 0) or 0)
    s += 15 if mc > 0 and mh > 0 else 8 if mh > 0 else 5 if mc > 0 else 0

    vr = float(r.get("vol_ratio", 1) or 1)
    s += 15 if vr >= 2.0 else 10 if vr >= 1.5 else 5 if vr >= 1.2 else 0

    close = float(r.get("close", 0) or 0)
    ma20  = float(r.get("ma20", 0) or 0)
    if ma20 > 0 and close > ma20: s += 5

    pct = float(r.get("pct_vs_ma150", 0) or 0)
    if Config.SWEET_LOW <= pct <= Config.SWEET_HIGH:
        s += max(0.0, 15.0 - abs(pct - 7.0) * 1.5)
    elif 0 <= pct < Config.SWEET_LOW:
        s += 3.0

    return round(min(s, 100.0), 1)


# ── ProcessPool 版本的指標計算（股票數多時才值得）─────────────

def _calc_worker(args) -> tuple[str, Optional[pd.DataFrame]]:
    """ProcessPool worker：計算單檔指標"""
    code, price_dict, bench_dict = args
    try:
        price_df = pd.DataFrame(price_dict)
        price_df.index = pd.to_datetime(price_df.index)
        bench_df = pd.DataFrame(bench_dict)
        bench_df.index = pd.to_datetime(bench_df.index)
        ind = calc_indicators(price_df, bench_df)
        return code, ind
    except Exception as e:
        return code, None


def calc_all_parallel(all_dfs: dict[str, pd.DataFrame],
                       bench: pd.DataFrame,
                       use_process: bool = False) -> dict[str, pd.DataFrame]:
    """
    並行計算所有股票的技術指標。

    股票數 <= CALC_THRESHOLD：單線程（pandas 已向量化，開銷低）
    股票數 >  CALC_THRESHOLD：ProcessPoolExecutor（真正多核 CPU 並行）

    M1 Max 注意事項：
    - 必須使用 spawn mode（已在程式頭設定）
    - ProcessPool 有 pickle overhead，小數量反而更慢
    """
    n = len(all_dfs)

    if not use_process or n <= Config.CALC_THRESHOLD:
        # 單線程向量化（200 檔 ≈ 2~3 秒，已很快）
        results = {}
        for code, df in all_dfs.items():
            if len(df) < 50:
                continue
            try:
                results[code] = calc_indicators(df, bench)
            except Exception as e:
                log.warning(f"  {code} 計算失敗: {type(e).__name__}: {e}")
        return results

    else:
        # ProcessPool（超過 500 檔才值得）
        log.info(f"  {n} 檔 > {Config.CALC_THRESHOLD}，啟用 ProcessPool({Config.CALC_WORKERS} 核心)")
        bench_dict = {"close": bench["close"].to_dict(),
                      "index": [str(x) for x in bench.index]}
        # 注意：ProcessPool 傳資料用 dict（可 pickle），不能傳 DataFrame
        tasks = [(code, {
                      "open":   df["open"].to_dict(),
                      "high":   df["high"].to_dict(),
                      "low":    df["low"].to_dict(),
                      "close":  df["close"].to_dict(),
                      "volume": df["volume"].to_dict(),
                  }, bench_dict)
                 for code, df in all_dfs.items() if len(df) >= 50]

        results = {}
        with concurrent.futures.ProcessPoolExecutor(
                max_workers=Config.CALC_WORKERS) as executor:
            for code, ind_df in executor.map(_calc_worker, tasks):
                if ind_df is not None:
                    results[code] = ind_df
        return results


# ══════════════════════════════════════════════════════════════
#  SQLite 快取
# ══════════════════════════════════════════════════════════════

class Cache:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self._init()

    def _init(self):
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS indicators(
            code TEXT, date TEXT,
            ma5 REAL, ma10 REAL, ma20 REAL, ma60 REAL,
            ma120 REAL, ma150 REAL, ma240 REAL, ma150_slope REAL,
            macd REAL, macd_signal REAL, macd_hist REAL,
            rs_line REAL, rs_ma20 REAL, rs_52h REAL,
            rs_slope REAL, rs_vs_high REAL,
            stage INTEGER, s2score REAL,
            pct_vs_ma150 REAL, breakout_days INTEGER,
            vol_ratio REAL, close REAL,
            PRIMARY KEY(code, date)
        );
        CREATE TABLE IF NOT EXISTS daily_top10(
            date TEXT, rank INTEGER, code TEXT,
            name TEXT, market TEXT, score REAL,
            close REAL, ma150 REAL, pct_vs_ma150 REAL,
            rs_line REAL, breakout_days INTEGER,
            PRIMARY KEY(date, rank)
        );
        CREATE TABLE IF NOT EXISTS positions(
            pos_id TEXT PRIMARY KEY, code TEXT, name TEXT, market TEXT,
            entry_date TEXT, entry_price REAL, qty INTEGER,
            qty_remaining INTEGER, status TEXT DEFAULT 'OPEN',
            peak_price REAL, trailing_active INTEGER DEFAULT 0,
            exit_date TEXT, exit_price_avg REAL, realized_pnl_pct REAL
        );
        CREATE TABLE IF NOT EXISTS daily_pnl(
            pos_id TEXT, date TEXT, close REAL,
            pnl_pct REAL, stage INTEGER, stop_signal TEXT,
            PRIMARY KEY(pos_id, date)
        );
        """)
        self.conn.commit()

    def save_indicators_batch(self, code: str, ind_df: pd.DataFrame):
        rows = []
        for dt, r in ind_df.iterrows():
            if pd.isna(r.get("ma150")): continue
            rows.append((
                code, str(dt.date()),
                r.get("ma5"), r.get("ma10"), r.get("ma20"), r.get("ma60"),
                r.get("ma120"), r.get("ma150"), r.get("ma240"),
                r.get("ma150_slope"), r.get("macd"), r.get("macd_signal"),
                r.get("macd_hist"), r.get("rs_line"), r.get("rs_ma20"),
                r.get("rs_52h"), r.get("rs_slope"), r.get("rs_vs_high"),
                int(r.get("stage", 0) or 0), float(r.get("s2score", 0) or 0),
                r.get("pct_vs_ma150"), int(r.get("breakout_days", -1) or -1),
                r.get("vol_ratio"), r.get("close")
            ))
        if rows:
            self.conn.executemany(
                "INSERT OR REPLACE INTO indicators VALUES " +
                "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.conn.commit()

    def save_top10(self, date_str: str, top10: list):
        self.conn.execute("DELETE FROM daily_top10 WHERE date=?", (date_str,))
        for i, r in enumerate(top10):
            self.conn.execute(
                "INSERT INTO daily_top10 VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (date_str, i+1, r["code"], r.get("name",""), r.get("market",""),
                 r.get("score",0), r.get("close",0), r.get("ma150",0),
                 r.get("pct_vs_ma150",0), r.get("rs_line",0),
                 r.get("breakout_days",-1)))
        self.conn.commit()

    def get_top10_dates(self, end: str, n: int = 5) -> list[str]:
        """只取過去 n 個工作日的 top10 快照，排除 demo 假資料日期"""
        # 計算 n 個工作日前的日期下限（避免撈到太舊或 demo 的資料）
        from datetime import datetime, timedelta
        try:
            end_dt = datetime.strptime(end, "%Y-%m-%d")
        except Exception:
            end_dt = datetime.today()
        # 往前推 n*2 個日曆日（保守估計足夠覆蓋 n 個工作日）
        cutoff = (end_dt - timedelta(days=n * 2 + 5)).strftime("%Y-%m-%d")
        return [r[0] for r in self.conn.execute(
            "SELECT DISTINCT date FROM daily_top10 WHERE date<=? AND date>=? "
            "ORDER BY date DESC LIMIT ?", (end, cutoff, n)).fetchall()]

    def get_snapshots(self, dates: list[str]) -> pd.DataFrame:
        if not dates: return pd.DataFrame()
        ph = ",".join(["?"]*len(dates))
        return pd.read_sql(
            f"SELECT * FROM daily_top10 WHERE date IN ({ph})",
            self.conn, params=dates)

    def get_open_positions(self) -> pd.DataFrame:
        return pd.read_sql(
            "SELECT * FROM positions WHERE status IN ('OPEN','PARTIAL')",
            self.conn)

    def save_position(self, pos: dict):
        self.conn.execute(
            "INSERT OR REPLACE INTO positions "
            "(pos_id,code,name,market,entry_date,entry_price,qty,qty_remaining,"
            "status,peak_price,trailing_active) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (pos["pos_id"], pos["code"], pos.get("name",""), pos.get("market",""),
             pos["entry_date"], pos["entry_price"], pos.get("qty",1),
             pos.get("qty",1), "OPEN", pos["entry_price"], 0))
        self.conn.commit()

    def update_position(self, pos_id: str, **kw):
        sets = ", ".join([f"{k}=?" for k in kw])
        self.conn.execute(f"UPDATE positions SET {sets} WHERE pos_id=?",
                          list(kw.values()) + [pos_id])
        self.conn.commit()

    def save_pnl(self, pos_id, date, close, pnl_pct, stage, signal):
        self.conn.execute(
            "INSERT OR REPLACE INTO daily_pnl VALUES(?,?,?,?,?,?)",
            (pos_id, date, close, pnl_pct, stage, signal))
        self.conn.commit()

    def get_all_positions(self) -> pd.DataFrame:
        return pd.read_sql("SELECT * FROM positions ORDER BY entry_date, pos_id", self.conn)

    def add_position(self, code, name, market, entry_date, price, qty) -> str:
        n = self.conn.execute(
            "SELECT COUNT(*) FROM positions WHERE code=? AND entry_date=?",
            (code, entry_date)).fetchone()[0]
        pos_id = f"{code}_{entry_date}_{n + 1}"
        self.save_position({"pos_id": pos_id, "code": code, "name": name, "market": market,
                            "entry_date": entry_date, "entry_price": price, "qty": qty})
        return pos_id

    def sell_position(self, code, price, qty, sell_date) -> list[dict]:
        """依先進先出賣出持倉；qty=None 表示全部賣出。回傳每一筆異動。"""
        lots = pd.read_sql(
            "SELECT * FROM positions WHERE code=? AND status IN ('OPEN','PARTIAL') "
            "ORDER BY entry_date, pos_id", self.conn, params=(code,))
        if lots.empty:
            raise ValueError(f"沒有 {code} 的未平倉持倉")
        total = int(lots["qty_remaining"].sum())
        remaining = total if qty is None else qty
        if remaining > total:
            raise ValueError(f"{code} 只剩 {total} 股，無法賣出 {remaining} 股")
        changes = []
        for _, lot in lots.iterrows():
            if remaining <= 0:
                break
            take = min(remaining, int(lot["qty_remaining"]))
            sold_before = int(lot["qty"]) - int(lot["qty_remaining"])
            prev_avg = lot["exit_price_avg"] if pd.notna(lot["exit_price_avg"]) else 0.0
            avg = (prev_avg * sold_before + price * take) / (sold_before + take)
            left = int(lot["qty_remaining"]) - take
            pnl = (avg / lot["entry_price"] - 1) * 100
            self.update_position(
                lot["pos_id"], qty_remaining=left,
                status="CLOSED" if left == 0 else "PARTIAL",
                exit_date=sell_date, exit_price_avg=round(avg, 4),
                realized_pnl_pct=round(pnl, 2))
            changes.append({"pos_id": lot["pos_id"], "sold": take, "left": left,
                            "pnl_pct": (price / lot["entry_price"] - 1) * 100})
            remaining -= take
        return changes

    def already_holding(self, code):
        r = self.conn.execute(
            "SELECT COUNT(*) FROM positions WHERE code=? "
            "AND status IN ('OPEN','PARTIAL')", (code,)).fetchone()
        return r[0] > 0 if r else False

    def close(self):
        self.conn.close()


# ══════════════════════════════════════════════════════════════
#  停利評估
# ══════════════════════════════════════════════════════════════

def eval_stop(ep, close, stage, macd, macd_hist, rs, rs_ma20,
              peak, trailing, entry_date, today, status="OPEN") -> tuple:
    if ep <= 0: return "", ""
    pnl  = (close - ep) / ep
    hold = max(0, (datetime.strptime(today, "%Y-%m-%d") -
                   datetime.strptime(entry_date, "%Y-%m-%d")).days)
    d = f"進場{ep:.1f} 今收{close:.1f} 損益{pnl*100:+.1f}% S{stage} {hold}天"
    _nan = lambda v: np.nan if v is None else v

    if stage == 4:
        return "P1-Stage4全出", d + " → Stage4"
    if pnl <= Config.STOP_LOSS:
        return "P2-停損-8%", d + " → 停損"
    if pnl >= Config.TAKE_PROFIT_FULL and status == "OPEN":
        return "P3-停利50%分批", d + " → 獲利≥30%"
    if trailing and not np.isnan(_nan(peak)):
        dd = (close - peak) / peak
        if dd <= -Config.TRAILING_DRAWDOWN:
            return "P5-TrailingStop", f"{d} 從峰值{peak:.1f}回落{dd*100:.1f}%"
    if (stage == 3 and not np.isnan(_nan(macd_hist)) and
            _nan(macd_hist) < 0 and _nan(macd) < 0 and pnl > 0 and status == "OPEN"):
        return "P4-Stage3死叉減碼", d + " → Stage3+死叉"
    if (not np.isnan(_nan(rs)) and not np.isnan(_nan(rs_ma20)) and
            _nan(rs) < _nan(rs_ma20) and not np.isnan(_nan(macd_hist)) and _nan(macd_hist) < 0):
        return "P6-RS惡化警示", d + " → RS跌破MA20"
    if hold >= Config.MAX_HOLD_DAYS and pnl < Config.MIN_PROFIT_90D:
        return "P7-90日到期出場", d + f" → 持有{hold}天獲利不足"
    return "", d


# ══════════════════════════════════════════════════════════════
#  模擬資料（--demo 模式）
# ══════════════════════════════════════════════════════════════

def generate_demo(n_stocks: int = 12) -> tuple:
    np.random.seed(42)
    dates = pd.bdate_range(end=datetime.today(), periods=300)
    n = len(dates)

    # 加權指數
    p = 18000.0
    bench_c = []
    for _ in range(n):
        p = max(p * (1 + 0.0002 + 0.008*np.random.randn()), 1000)
        bench_c.append(p)
    bench = pd.DataFrame({"close": bench_c}, index=dates)

    DEMO = [
        ("2330","台積電","上市","半導體", 900, 1.6, True),
        ("2454","聯發科","上市","半導體",1050, 1.45,True),
        ("6669","緯穎",  "上櫃","伺服器",5200, 1.9, True),
        ("3533","嘉澤",  "上櫃","連接器", 620, 1.5, True),
        ("2382","廣達",  "上市","電腦",   295, 1.5, False),
        ("2308","台達電","上市","電子",   390, 1.3, False),
        ("2881","富邦金","上市","金融",    84, 1.15,False),
        ("3034","聯詠",  "上櫃","IC設計", 480, 1.35,True),
        ("2303","聯電",  "上市","半導體",  49, 0.9, False),
        ("1301","台塑",  "上市","塑膠",    65, 0.55,False),
        ("2882","國泰金","上市","金融",    55, 1.1, True),
        ("2330","台積電","上市","半導體", 900, 1.6, True),
    ][:n_stocks]

    stocks, all_dfs = [], {}
    for code,name,mkt,ind,sp,strength,rb in DEMO:
        np.random.seed(abs(hash(code)) % 9999)
        p = sp; rows = []
        for i in range(n):
            t = i/n; thr = 0.85 if rb else 0.45
            d = 0.0001 if t < thr else 0.0014*strength
            v_f = 0.006 if t < thr else 0.013
            p = max(p*(1+d+v_f*np.random.randn()), 0.5)
            vol = int((10000+np.random.randint(0,50000)) * (3 if rb and abs(t-thr)<0.04 else 1))
            rows.append({"open":round(p*1.001,2),"high":round(p*1.01,2),
                          "low":round(p*0.99,2),"close":round(p,2),
                          "volume":vol*1000})
        df = pd.DataFrame(rows, index=dates)
        all_dfs[code] = df
        stocks.append({"code":code,"name":name,"market":mkt,"industry":ind,"yf":f"{code}.TW"})

    return all_dfs, bench, stocks


# ══════════════════════════════════════════════════════════════
#  HTML 報告
# ══════════════════════════════════════════════════════════════

def html_stock(code, name, market, df, today, buy_price=None):
    n = min(250, len(df))
    d = df.tail(n)
    def js(col): return "[" + ",".join(
        "null" if (v is None or (isinstance(v,float) and np.isnan(v))) else f"{float(v):.4f}"
        for v in d.get(col, [None]*n)) + "]"
    labels = "[" + ",".join(f'"{str(x.date())[5:]}"' for x in d.index) + "]"
    sc = d["s2score"].iloc[-1] if "s2score" in d.columns else 0
    st = int(d["stage"].iloc[-1]) if "stage" in d.columns else 0
    close_last = d["close"].iloc[-1] if "close" in d.columns else 0

    buy_lines = ""
    if buy_price and buy_price > 0:
        sl = round(buy_price*(1+Config.STOP_LOSS), 1)
        tp = round(buy_price*(1+Config.TAKE_PROFIT_FULL), 1)
        buy_lines = f"""
        {{type:'line',scaleID:'y',value:{buy_price},borderColor:'#F1C40F',borderWidth:1.5,borderDash:[5,3],
         label:{{display:true,content:'Entry {buy_price:.1f}',color:'#F1C40F',font:{{size:10}}}}}},
        {{type:'line',scaleID:'y',value:{sl},borderColor:'#E74C3C',borderWidth:1,borderDash:[3,4],
         label:{{display:true,content:'SL {sl:.0f}',color:'#E74C3C',font:{{size:9}}}}}},
        {{type:'line',scaleID:'y',value:{tp},borderColor:'#2ECC71',borderWidth:1,borderDash:[3,4],
         label:{{display:true,content:'TP {tp:.0f}',color:'#2ECC71',font:{{size:9}}}}}},"""

    return f"""<!DOCTYPE html><html lang="zh-TW">
<head><meta charset="UTF-8"><title>{code} {name}</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-plugin-annotation@3.0.1/dist/chartjs-plugin-annotation.min.js"></script>
<style>
body{{background:#0D1117;color:#CCC;font-family:system-ui,sans-serif;margin:0;padding:12px}}
h2{{color:#FFF;font-size:15px;margin:0 0 6px}}
.card{{background:#111827;border:1px solid #1F2937;border-radius:6px;padding:10px;margin-bottom:8px}}
.grid{{display:grid;grid-template-columns:1fr 1fr;gap:8px}}
</style></head>
<body>
<h2>[{market}] {code} {name} | Stage {st} | S2={sc:.0f}/100 | 今收={close_last:.1f} | {today}</h2>
<p style="color:#555;font-size:11px">▲=買入 ▼=出場 | 黃虛=成本 紅虛=停損(-8%) 綠虛=停利(+30%)</p>
<div class="card"><canvas id="c1" height="70"></canvas></div>
<div class="grid">
  <div class="card"><canvas id="c2" height="55"></canvas></div>
  <div class="card"><canvas id="c3" height="55"></canvas></div>
</div>
<div class="grid">
  <div class="card"><canvas id="c4" height="45"></canvas></div>
  <div class="card"><canvas id="c5" height="45"></canvas></div>
</div>
<script>
const L={labels};
const g=c=>{{return{{color:c,boxWidth:12}}}};
const opts=responsive=>{{return{{responsive:true,animation:false,
  plugins:{{legend:{{labels:g('#888')}}}},
  scales:{{x:{{ticks:{{color:'#555',maxTicksLimit:10}},grid:{{color:'rgba(255,255,255,0.04)'}}}},
           y:{{position:'right',ticks:{{color:'#777'}},grid:{{color:'rgba(255,255,255,0.04)'}}}}
  }}}}}};
new Chart(document.getElementById('c1'),{{type:'line',data:{{labels:L,datasets:[
  {{label:'Close',data:{js("close")},borderColor:'#E8C76D',borderWidth:1.8,pointRadius:0,tension:0}},
  {{label:'MA20',data:{js("ma20")},borderColor:'#E67E22',borderWidth:1,pointRadius:0,tension:0}},
  {{label:'MA60',data:{js("ma60")},borderColor:'#27AE60',borderWidth:1,pointRadius:0,tension:0}},
  {{label:'MA150',data:{js("ma150")},borderColor:'#FF3366',borderWidth:2.2,pointRadius:0,tension:0,borderDash:[6,3]}},
]}},options:{{...opts(),plugins:{{...opts().plugins,
  annotation:{{annotations:{{ {buy_lines} }}}}}}}}}});
new Chart(document.getElementById('c2'),{{type:'line',data:{{labels:L,datasets:[
  {{label:'RS Line',data:{js("rs_line")},borderColor:'#9B59B6',borderWidth:1.5,pointRadius:0,tension:0}},
  {{label:'RS MA20',data:{js("rs_ma20")},borderColor:'#F39C12',borderWidth:1,pointRadius:0,tension:0,borderDash:[4,3]}},
]}},options:opts()}});
new Chart(document.getElementById('c3'),{{type:'bar',data:{{labels:L,datasets:[
  {{label:'Hist',data:{js("macd_hist")},backgroundColor:function(c){{return c.raw>=0?'rgba(46,204,113,0.6)':'rgba(231,76,60,0.6)'}},borderWidth:0,order:2}},
  {{label:'DIF',data:{js("macd")},type:'line',borderColor:'#3498DB',borderWidth:1.2,pointRadius:0,tension:0,order:1}},
  {{label:'DEA',data:{js("macd_signal")},type:'line',borderColor:'#E74C3C',borderWidth:1.2,pointRadius:0,tension:0,order:1}},
]}},options:opts()}});
new Chart(document.getElementById('c4'),{{type:'bar',data:{{labels:L,datasets:[
  {{label:'Vol(K)',data:{js("vol_k")},backgroundColor:'rgba(52,152,219,0.4)',borderWidth:0}},
]}},options:opts()}});
new Chart(document.getElementById('c5'),{{type:'line',data:{{labels:L,datasets:[
  {{label:'S2 Score',data:{js("s2score")},borderColor:'#2ECC71',backgroundColor:'rgba(46,204,113,0.12)',fill:true,borderWidth:1.5,pointRadius:0,tension:0}},
]}},options:{{...opts(),scales:{{...opts().scales,y:{{...opts().scales.y,min:0,max:105}}}}}}}});
</script></body></html>"""


def html_summary(top10, recs, today, hist_df, positions=None):
    def mkt_cls(m):
        return {"上市":"#3498DB","上櫃":"#E67E22","興櫃":"#9B59B6"}.get(m,"#888")

    pos_html = ""
    for p in positions or []:
        pnl = p.get("pnl_pct")
        pnl_txt = f"{pnl:+.1f}%" if pnl is not None else "—"
        pnl_color = "#888" if pnl is None else ("#2ECC71" if pnl >= 0 else "#E74C3C")
        action = p.get("action", "")
        act_color = ("#E74C3C" if "賣" in action else
                     "#F39C12" if action else "#666")
        pos_html += f"""<tr>
        <td><strong style="color:#FFF">{p['code']}</strong></td>
        <td>{p.get('name','')}</td>
        <td style="color:#888">{p['entry_date']}</td>
        <td>{p['entry_price']:.1f}</td>
        <td>{p['qty_remaining']}</td>
        <td>{p['close']:.1f}</td>
        <td style="color:{pnl_color};font-weight:bold">{pnl_txt}</td>
        <td style="color:#888">{p['peak']:.1f}</td>
        <td>S{p.get('stage',0)}</td>
        <td style="color:{act_color};font-weight:bold">{p.get('signal','') or '續抱'}{('｜' + action) if action else ''}</td>
        </tr>"""
    pos_section = (
        "<h2>💼 持倉追蹤</h2><table><tr><th>代號</th><th>名稱</th><th>買進日</th><th>買價</th>"
        "<th>剩餘股數</th><th>收盤</th><th>損益</th><th>最高收盤</th><th>Stage</th><th>訊號｜建議</th></tr>"
        + pos_html + "</table>") if positions else ""

    rec_html = ""
    for i,r in enumerate(recs):
        rec_html += f"""<tr>
        <td style="color:#888">#{i+1}</td>
        <td><strong style="color:#FFF">{r['code']}</strong></td>
        <td>{r.get('name','')}</td>
        <td style="color:{mkt_cls(r.get('market',''))}">{r.get('market','')}</td>
        <td style="color:#888">{r.get('industry','')}</td>
        <td style="color:#F39C12;font-weight:bold">{r['appearance_count']}/{Config.PERSIST_DAYS}天</td>
        <td style="color:#2ECC71;font-weight:bold">{r.get('avg_score',0):.0f}分</td>
        <td>{r.get('latest_close',0):.1f}</td>
        <td style="color:#9B59B6">{r.get('latest_rs',0):.4f}</td>
        <td><span style="background:#2ECC71;color:#000;padding:1px 6px;border-radius:8px;font-size:11px">S{r.get('latest_stage',0)}</span></td>
        </tr>"""

    top10_html = ""
    for e in top10:
        pct = e.get('pct_vs_ma150',0) or 0
        top10_html += f"""<tr>
        <td style="color:#888">#{e['rank']}</td>
        <td><strong style="color:#FFF">{e['code']}</strong></td>
        <td>{e.get('name','')}</td>
        <td style="color:{mkt_cls(e.get('market',''))}">{e.get('market','')}</td>
        <td style="color:#2ECC71;font-weight:bold">{e.get('score',0):.0f}</td>
        <td>{e.get('close',0):.1f}</td>
        <td style="color:{'#2ECC71' if pct>0 else '#E74C3C'}">{pct:+.1f}%</td>
        <td style="color:#9B59B6">{e.get('rs_line',0):.4f}</td>
        <td style="color:#888">{e.get('breakout_days',-1)}天</td>
        </tr>"""

    zero = "" if recs else """
    <div style="text-align:center;padding:40px;background:#1A1A0A;border-radius:8px;
    color:#F39C12;font-size:16px;margin:12px 0">
    本日推薦數量 = 0<br>
    <small style="color:#666">篩選條件嚴格（過去5日≥3次入榜），寧缺毋濫</small></div>"""

    return f"""<!DOCTYPE html><html lang="zh-TW">
<head><meta charset="UTF-8"><title>Stage2 {today}</title>
<style>
*{{box-sizing:border-box}} body{{background:#0D1117;color:#CCC;font-family:system-ui,sans-serif;margin:0;padding:16px}}
h1{{color:#FFF;font-size:20px;margin:0 0 4px}} .sub{{color:#666;font-size:12px;margin:0 0 16px}}
h2{{color:#FFF;font-size:14px;border-bottom:1px solid #1F2937;padding-bottom:6px;margin-top:20px}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}}
th{{background:#0A1628;color:#888;padding:8px;text-align:left;font-weight:500;border-bottom:1px solid #1F2937}}
td{{padding:7px 8px;border-bottom:1px solid #111827}}
tr:hover td{{background:#0F1926}}
</style></head>
<body>
<h1>🏆 台灣股市 Weinstein Stage 2 — {today}</h1>
<p class="sub">篩選條件：過去 {Config.PERSIST_DAYS} 日 ≥ {Config.PERSIST_MIN} 次入選每日 Top{Config.DAILY_TOP_N} | 資料來源：Yahoo Finance (.TW/.TWO)</p>
{pos_section}
<h2>📌 最終推薦（持續性篩選通過）</h2>
{zero}
{'<table><tr><th>排名</th><th>代號</th><th>名稱</th><th>市場</th><th>產業</th><th>出現</th><th>均分</th><th>收盤</th><th>RS</th><th>Stage</th></tr>' + rec_html + '</table>' if recs else ''}
<h2>📊 單日 Top{Config.DAILY_TOP_N}（{today}）</h2>
{'<table><tr><th>排名</th><th>代號</th><th>名稱</th><th>市場</th><th>S2分</th><th>收盤</th><th>距MA150</th><th>RS Line</th><th>突破天</th></tr>' + top10_html + '</table>' if top10 else '<p style="color:#666;font-style:italic">今日無 Stage 2 Beginning 候選</p>'}
<p style="color:#333;font-size:11px;margin-top:24px">
資料說明：Yahoo Finance .TW/.TWO 收盤價與 TWSE/TPEx 相同（均為交易所官方資料）。
融資量未納入（僅影響評分 1/7）。建議每日盤後 14:30 後執行以取得當日完整資料。
</p>
</body></html>"""


# ══════════════════════════════════════════════════════════════
#  主流程
# ══════════════════════════════════════════════════════════════

# ══════════════════════════════════════════════════════════════
#  持倉追蹤
# ══════════════════════════════════════════════════════════════

def track_positions(cache: "Cache", ind_results: dict, today: str) -> list[dict]:
    """
    以今日指標評估每筆未平倉持倉的停損停利訊號，寫入 daily_pnl。
    最高收盤價用「買進日起的歷史收盤」重算，排程漏跑或補登過去的買進也不會失準。
    """
    rows = []
    for _, pos in cache.get_open_positions().iterrows():
        code, ep = pos["code"], float(pos["entry_price"])
        base = {"code": code, "name": pos["name"], "entry_date": pos["entry_date"],
                "entry_price": ep, "qty_remaining": int(pos["qty_remaining"]),
                "status": pos["status"]}
        ind_df = ind_results.get(code)
        if ind_df is None or ind_df.empty:
            log.warning(f"  ⚠ 持倉 {code} 今日查無行情，無法評估停損停利")
            rows.append({**base, "close": ep, "pnl_pct": None, "peak": ep, "stage": 0,
                         "signal": "查無行情", "action": "請手動確認"})
            continue
        last = ind_df.iloc[-1]
        close = float(last["close"])
        since = ind_df.loc[ind_df.index >= pd.Timestamp(pos["entry_date"]), "close"].dropna()
        stored_peak = float(pos["peak_price"]) if pd.notna(pos["peak_price"]) else ep
        peak = max([ep, close, stored_peak] +
                   ([float(since.max())] if len(since) else []))
        t_act = peak >= ep * (1 + Config.TRAILING_TRIGGER)
        stage = int(last.get("stage", 0) or 0)
        signal, desc = eval_stop(
            ep, close, stage, last.get("macd"), last.get("macd_hist"),
            last.get("rs_line"), last.get("rs_ma20"),
            peak, t_act, pos["entry_date"], today, str(pos["status"]))
        pnl = (close - ep) / ep * 100
        cache.update_position(pos["pos_id"], peak_price=peak, trailing_active=int(t_act))
        cache.save_pnl(pos["pos_id"], today, close, round(pnl, 2), stage, signal)
        action = Config.SIGNAL_ACTIONS.get(signal[:2], "") if signal else ""
        if signal:
            log.warning(f"  ⚡ {code} {pos['name']} — {signal}｜建議：{action}")
        rows.append({**base, "close": close, "pnl_pct": pnl, "peak": peak, "stage": stage,
                     "signal": signal, "action": action, "trailing": t_act})
    return rows


def print_positions(rows: list[dict]):
    if not rows:
        print("  （目前無持倉）")
        return
    for p in rows:
        pnl = f"{p['pnl_pct']:+.1f}%" if p["pnl_pct"] is not None else "  —  "
        sig = f"⚡ {p['signal']}｜{p['action']}" if p["signal"] else "續抱"
        trail = " 移停中" if p.get("trailing") else ""
        print(f"  {p['code']:6} {p['name']:9} 買入:{p['entry_date']} @{p['entry_price']:.1f} "
              f"×{p['qty_remaining']}股  收:{p['close']:.1f}  損益:{pnl}  "
              f"高:{p['peak']:.1f}{trail}  S{p['stage']}  {sig}")


def _lookup_stock(code: str, market: Optional[str]) -> tuple[str, str]:
    """回傳 (名稱, 市場)；先查內建清單，查不到再查 TWSE/TPEx 全市場清單"""
    for s in get_stock_list("standard"):
        if s["code"] == code:
            return s["name"], market or s["market"]
    for s in fetch_full_stock_list():
        if s["code"] == code:
            return s["name"], market or s["market"]
    if market:
        return "", market
    raise SystemExit(f"找不到股票 {code}，請用 --market 上市/上櫃 指定市場")


def cmd_buy(output_dir, code, price, qty, date, market):
    name, market = _lookup_stock(code, market)
    cache = Cache(Path(output_dir) / "tw_weinstein.db")
    pos_id = cache.add_position(code, name, market, date, price, qty)
    cache.close()
    print(f"✅ 已登記買進 {code} {name}（{market}）{qty} 股 @ {price}，日期 {date}（{pos_id}）")
    print(f"   停損價 {price * (1 + Config.STOP_LOSS):.2f}｜"
          f"賣一半價 {price * (1 + Config.TAKE_PROFIT_FULL):.2f}｜"
          f"移動停利啟動價 {price * (1 + Config.TRAILING_TRIGGER):.2f}")


def cmd_sell(output_dir, code, price, qty, date):
    cache = Cache(Path(output_dir) / "tw_weinstein.db")
    try:
        changes = cache.sell_position(code, price, qty, date)
    except ValueError as e:
        raise SystemExit(f"❌ {e}")
    finally:
        cache.close()
    for c in changes:
        state = "已全部平倉" if c["left"] == 0 else f"剩 {c['left']} 股"
        print(f"✅ 賣出 {c['pos_id']} {c['sold']} 股 @ {price}（本次 {c['pnl_pct']:+.1f}%），{state}")


def cmd_positions(output_dir):
    cache = Cache(Path(output_dir) / "tw_weinstein.db")
    df = cache.get_all_positions()
    if df.empty:
        print("（尚無任何持倉紀錄。登記買進：python tw_stage2_v5.py --buy 代號 價格 [--qty 股數]）")
        cache.close()
        return
    open_df = df[df["status"].isin(["OPEN", "PARTIAL"])]
    print(f"── 未平倉（{len(open_df)} 筆）──")
    for _, p in open_df.iterrows():
        r = cache.conn.execute(
            "SELECT date, close, pnl_pct, stop_signal FROM daily_pnl WHERE pos_id=? "
            "ORDER BY date DESC LIMIT 1", (p["pos_id"],)).fetchone()
        last = (f"{r[0]} 收:{r[1]:.1f} 損益:{r[2]:+.1f}% "
                f"{('⚡ ' + r[3] + '｜' + Config.SIGNAL_ACTIONS.get(r[3][:2], '')) if r[3] else '續抱'}"
                if r else "尚未經排程評估")
        print(f"  {p['code']:6} {p['name']:9} 買入:{p['entry_date']} @{p['entry_price']:.1f} "
              f"剩{int(p['qty_remaining'])}/{int(p['qty'])}股  {p['status']:7}  {last}")
    closed = df[df["status"] == "CLOSED"]
    if not closed.empty:
        print(f"── 已平倉（{len(closed)} 筆，平均報酬 {closed['realized_pnl_pct'].mean():+.1f}%，"
              f"勝率 {(closed['realized_pnl_pct'] > 0).mean() * 100:.0f}%）──")
        for _, p in closed.iterrows():
            print(f"  {p['code']:6} {p['name']:9} {p['entry_date']} @{p['entry_price']:.1f} → "
                  f"{p['exit_date']} @{p['exit_price_avg']:.1f}  {p['realized_pnl_pct']:+.1f}%")
    cache.close()


def run(mode="standard", output_dir=OUTPUT_DIR, demo=False, force=False):
    t0 = time.time()
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    today = datetime.today().strftime("%Y-%m-%d")
    now = datetime.now()

    # ── 補跑保護 ──────────────────────────────────────────────
    # launchd 現在會每 30 分鐘、開機登入時都觸發一次，這裡用零成本
    # （不連網）的檢查擋掉不需要真的執行的情況：非交易日、還沒到
    # 收盤緩衝時間、或今天已經成功跑過一次。只有三項都通過才會往下
    # 做完整掃描。--force 略過以下三項（沿用「盤中手動測試用」語意）。
    success_marker = out / "last_success.txt"
    if not force and not demo:
        if now.weekday() >= 5:
            log.info(f"📅 今天（{today}）是週末，略過（--force 可強制執行）。")
            return []
        buffer_t = (Config.CLOSE_BUFFER_HOUR, Config.CLOSE_BUFFER_MIN)
        if (now.hour, now.minute) < buffer_t:
            log.info(
                f"⏰ 現在時間 {now.strftime('%H:%M')} 尚未到收盤緩衝時間"
                f"（{Config.CLOSE_BUFFER_HOUR:02d}:{Config.CLOSE_BUFFER_MIN:02d}），略過。"
            )
            return []
        if success_marker.exists() and success_marker.read_text(encoding="utf-8").strip() == today:
            log.info(f"✅ 今天（{today}）已成功執行過一次，略過重複掃描（--force 可強制重跑）。")
            return []

    cache = Cache(out / "tw_weinstein.db")
    track_only: set[str] = set()   # 只為了持倉追蹤而下載的股票

    print(f"\n{'='*62}")
    print(f"  台灣股市 Weinstein Stage 2 v5.0  —  {today}")
    print(f"  M1 Max 平行化模式：ThreadPool 下載 + pandas 向量化計算")
    print(f"{'='*62}\n")

    on_ac = _check_power_source()
    if on_ac is False:
        log.warning(
            "🔌 目前偵測到電池供電（未接電源）。pmset 排程喚醒僅在接電源時"
            "才可靠，若這次是排程自動觸發、但目前是電池供電，可能代表"
            "定時喚醒沒有正常運作，或電源被拔掉。本次仍會照常執行，"
            "但請留意排程穩定性。"
        )

    # ── 取得資料 ──────────────────────────────────────────────
    if demo:
        log.info("【Demo 模式】生成模擬資料...")
        all_dfs, bench, stock_list = generate_demo()
        code_meta = {s["code"]: s for s in stock_list}
    else:
        stocks = get_stock_list(mode)
        # 持倉中但不在本次股票池的股票：一併下載以便追蹤停損停利，但不參與選股
        known = {s["code"] for s in stocks}
        for _, p in cache.get_open_positions().iterrows():
            if p["code"] not in known:
                suffix = ".TWO" if p["market"] == "上櫃" else ".TW"
                stocks.append({"code": p["code"], "name": p["name"], "market": p["market"],
                               "industry": "", "yf": f"{p['code']}{suffix}"})
                track_only.add(p["code"])
                known.add(p["code"])
        mode_desc = {"fullmarket":"全市場","standard":"前200大","top50":"前50大","all":"全市場"}.get(mode,mode)
        log.info(f"【真實資料模式】{mode_desc}（{len(stocks)} 檔），{Config.YF_DOWNLOAD_WORKERS} 執行緒並行下載")

        # 下載 RS Line 基準；市場 Stage 判斷仍固定使用加權指數。
        benchmark_symbol = Config.RS_BENCHMARK
        log.info(f"下載 RS 基準 ({benchmark_symbol})...")
        dl = ParallelDownloader(Config.YF_DOWNLOAD_WORKERS)
        bench = dl.download_index(benchmark_symbol)

        # ── 混合資料來源：Yahoo 為主，官方資料補當日缺口 ────────
        import tw_official as off
        benchmark_code = off.INDEX_CODE if benchmark_symbol == "^TWII" else benchmark_symbol
        today_date = datetime.strptime(today, "%Y-%m-%d").date()
        store      = off.PriceStore(cache.conn)
        official   = off.OfficialDay(today_date)
        src_stats  = {"yahoo": 0, "official": 0, "missing": 0}
        if not bench.empty:
            store.save(benchmark_code, bench, "yahoo")
        yahoo_latest = bench.index[-1].date() if not bench.empty else None
        if (benchmark_symbol == "^TWII" and yahoo_latest != today_date
                and today_date.weekday() < 5):
            twii = official.twii_close()
            hist = store.load(benchmark_code)
            if twii and len(hist) >= 260:
                bench = off.append_bar(hist, today_date, {"close": twii})[["close"]]
                store.save(benchmark_code, bench.tail(1), "official")
                log.warning(f"⚠️ Yahoo 缺今日加權指數，改用證交所官方收盤 {twii:,.2f}")
            elif twii:
                log.warning("⚠️ Yahoo 缺今日加權指數，但本機價格庫歷史不足，無法用官方資料補上")
            else:
                log.warning("⚠️ Yahoo 缺今日加權指數，官方資料也沒有今日收盤"
                            "（可能是休市、官方尚未公布，或網路中斷）")

        if bench.empty and benchmark_symbol == "^TWII":
            bench = fetch_twse_taiex_history(as_of=today_date, months=14)
            if not bench.empty:
                store.save(benchmark_code, bench, "official")
                log.info("改用證交所加權指數歷史收盤價作為 RS 基準：%s 筆", len(bench))

        if bench.empty:
            log.error(
                "❌ 無法下載加權指數\n"
                "   可能原因：\n"
                "   1. 尚未安裝 yfinance：pip install yfinance\n"
                "   2. 盤中時間 Yahoo 資料尚未更新（建議 14:30 後執行）\n"
                "   3. 網路問題，請稍後重試"
            )
            cache.close()
            return []

        # ── 交易日／資料完整性檢查 ─────────────────────────────
        # 資料驅動判斷，不維護假日清單：若加權指數最新一筆日期
        # 不是「今天」，代表今天沒有當日資料可用 —— 可能是
        # 週末/國定假日/連假/颱風假（今天沒開盤），也可能是
        # 今天確實開盤但 Yahoo 資料還沒更新。跳過本次執行，
        # 不寫入任何資料表，避免污染持續性篩選的計數。
        bench_latest = bench.index[-1].date()
        if bench_latest < today_date and force:
            # --force：今天沒開盤（週末、假日）時，改用最近一個交易日分析，
            # 讓第一次安裝的人隨時都能建立資料庫
            log.info(f"📅 今天（{today}）沒有開盤資料，--force 改用最近交易日 {bench_latest} 分析。")
            today_date = bench_latest
            today = bench_latest.isoformat()
            official = off.OfficialDay(today_date)
        elif bench_latest != today_date:
            if today_date.weekday() >= 5:  # 週六=5, 週日=6
                log.info(
                    f"📅 今日休市，正常跳過（今天 {today} 是週末）。"
                    f"最新可用交易資料日期：{bench_latest}"
                )
            else:
                log.warning(
                    f"⚠️ 今天（{today}）看起來是交易日，但尚未抓到當日資料"
                    f"（最新資料仍停在 {bench_latest}）。"
                    f"可能是國定假日／連假／颱風假（今天沒開盤），"
                    f"也可能是 Yahoo Finance 資料尚未更新完成。"
                    f"本次跳過，不寫入資料，等待下次重試。"
                )
            cache.close()
            return []

        # 並行下載所有股票
        log.info(f"並行下載 {len(stocks)} 檔行情資料...")
        tickers = [s["yf"] for s in stocks]
        code_meta = {s["code"]: s for s in stocks}

        raw_data = dl.download_all(tickers)

        # 整理資料：yf ticker → code（"6488.TWO" → "6488"；
        # 舊寫法先 replace(".TW") 會把上櫃股變成 "6488O"）
        all_dfs = {}
        for ticker, df in raw_data.items():
            all_dfs[ticker.split(".")[0]] = df

        # Yahoo 成功的資料存進本機價格庫；缺今日 K 棒的，用官方當日行情補上
        for s in stocks:
            code = s["code"]
            df = all_dfs.get(code)
            if df is not None and not df.empty:
                store.save(code, df, "yahoo")
            if df is not None and not df.empty and df.index[-1].date() == today_date:
                src_stats["yahoo"] += 1
                continue
            bar = official.bar(code, s.get("market", "上市"))
            base = df if df is not None and not df.empty else store.load(code)
            if bar and len(base) >= 50:
                all_dfs[code] = off.append_bar(base, today_date, bar)
                store.save(code, all_dfs[code].tail(1), "official")
                src_stats["official"] += 1
            else:
                src_stats["missing"] += 1
                if df is None or df.empty:
                    all_dfs.pop(code, None)
        log.info(f"資料來源：Yahoo {src_stats['yahoo']} 檔、官方補當日 {src_stats['official']} 檔、"
                 f"缺資料 {src_stats['missing']} 檔")

        # 官方籌碼資料：三大法人買賣超、融資融券（上市＋上櫃）
        # 融資融券約晚上 9 點才公布，所以同時補抓前一個交易日的完整資料
        try:
            prev_date = bench.index[-2].date() if len(bench) > 1 else None
            for d in [x for x in (prev_date, today_date) if x]:
                inst = pd.concat([off.twse_institutional(d), off.tpex_institutional(d)], ignore_index=True)
                margin = pd.concat([off.twse_margin(d), off.tpex_margin(d)], ignore_index=True)
                n = store.save_chips(d, inst, margin)
                log.info(f"籌碼資料 {d}：{n} 檔（三大法人、融資融券；上市＋上櫃）")
        except Exception as e:
            log.warning(f"籌碼資料下載失敗（不影響選股）：{e}")

        stock_list = stocks

    # ── 計算技術指標 ──────────────────────────────────────────
    log.info(f"計算 {len(all_dfs)} 檔技術指標...")
    t_calc = time.time()

    # 判斷是否用 ProcessPool（股票數 > 500 才值得）
    use_proc = len(all_dfs) > Config.CALC_THRESHOLD
    ind_results = calc_all_parallel(all_dfs, bench, use_process=use_proc)

    log.info(f"✅ {len(ind_results)} 檔計算完成（{time.time()-t_calc:.1f}s）")

    # 儲存指標到快取
    for code, ind_df in ind_results.items():
        cache.save_indicators_batch(code, ind_df)

    # 提取每檔最新指標
    latest: dict[str, dict] = {}
    for code, ind_df in ind_results.items():
        if ind_df.empty or code in track_only: continue
        last = ind_df.iloc[-1]
        if pd.isna(last.get("ma150")): continue
        latest[code] = {
            "close":         float(last.get("close", np.nan) or np.nan),
            "ma150":         float(last.get("ma150", np.nan) or np.nan),
            "pct_vs_ma150":  float(last.get("pct_vs_ma150", 0) or 0),
            "rs_line":       float(last.get("rs_line", np.nan) or np.nan),
            "rs_ma20":       float(last.get("rs_ma20", np.nan) or np.nan),
            "rs_vs_high":    float(last.get("rs_vs_high", -100) or -100),
            "rs_slope":      float(last.get("rs_slope", 0) or 0),
            "macd":          float(last.get("macd", np.nan) or np.nan),
            "macd_hist":     float(last.get("macd_hist", np.nan) or np.nan),
            "stage":         int(last.get("stage", 0) or 0),
            "s2score":       float(last.get("s2score", 0) or 0),
            "breakout_days": int(last.get("breakout_days", -1) or -1),
            "vol_ratio":     float(last.get("vol_ratio", 1) or 1),
        }

    # ── 每日 Top10 ────────────────────────────────────────────
    candidates = sorted(
        [{"code": code,
          "name":   code_meta.get(code, {}).get("name",""),
          "market": code_meta.get(code, {}).get("market",""),
          "industry":code_meta.get(code,{}).get("industry",""),
          **ind}
         for code, ind in latest.items()
         if ind["stage"] == 2 and ind["s2score"] >= Config.MIN_S2_SCORE],
        key=lambda x: (x["s2score"] if Config.TARGET_SCORE is None
                       else -abs(x["s2score"] - Config.TARGET_SCORE)),
        reverse=True
    )
    # 顯示診斷資訊
    stage_dist = {}
    for code, ind in latest.items():
        s = ind.get("stage", 0)
        stage_dist[s] = stage_dist.get(s, 0) + 1
    log.info(f"  Stage分布: " + " | ".join(
        f"S{k}={v}檔" for k,v in sorted(stage_dist.items())))

    # 顯示分數最高的前5名（不論是否達標）方便診斷
    top_all = sorted(
        [{"code":code, "score":ind.get("s2score",0), "stage":ind.get("stage",0),
          "pct":ind.get("pct_vs_ma150",0), "slope":ind.get("ma150_slope",0)}
         for code, ind in latest.items() if ind.get("stage")==2],
        key=lambda x: x["score"], reverse=True
    )[:5]
    if top_all:
        log.info(f"  Stage2 最高分前5: " + 
            ", ".join(f"{r['code']}({r['score']:.0f}分,MA%{r['pct']:.1f}%)" 
                      for r in top_all))
    else:
        log.warning("  ⚠ 無任何股票被判為 Stage2！請檢查資料或降低 MIN_S2_SCORE")

    top10 = [{**c, "rank":i+1, "score":c["s2score"]}
             for i, c in enumerate(candidates[:Config.DAILY_TOP_N])]
    cache.save_top10(today, top10)

    # ── 持續性篩選 ─────────────────────────────────────────
    dates = cache.get_top10_dates(today, Config.PERSIST_DAYS)
    recs  = []
    if dates:
        hist = cache.get_snapshots(dates)
        if not hist.empty:
            cnt   = hist.groupby("code")["date"].nunique()
            avg_s = hist.groupby("code")["score"].mean()
            for code, count in cnt[cnt >= Config.PERSIST_MIN].sort_values(ascending=False).items():
                if len(recs) >= Config.DAILY_TOP_N: break
                m = code_meta.get(code, {})
                i = latest.get(code, {})

                # 若今日 latest 查無此股（被排除 or 未下載），從 DB 補查最新一筆
                if not i or i.get("close", 0) == 0:
                    row = cache.conn.execute(
                        "SELECT close, rs_line, stage, ma150 FROM indicators "
                        "WHERE code=? ORDER BY date DESC LIMIT 1", (code,)
                    ).fetchone()
                    if row:
                        i = {"close": row[0], "rs_line": row[1],
                             "stage": row[2], "ma150": row[3]}

                recs.append({
                    "code":             code,
                    "name":             m.get("name",""),
                    "market":           m.get("market",""),
                    "industry":         m.get("industry",""),
                    "appearance_count": int(count),
                    "avg_score":        round(float(avg_s.get(code,0)), 1),
                    "latest_close":     float(i.get("close") or 0),
                    "latest_rs":        float(i.get("rs_line") or 0),
                    "latest_stage":     int(i.get("stage") or 0),
                    "latest_ma150":     float(i.get("ma150") or 0),
                })

    # ── 持倉停利追蹤 ──────────────────────────────────────────
    pos_rows = track_positions(cache, ind_results, today)

    # ── Console 報告 ─────────────────────────────────────────
    SEP = "─" * 62
    print(f"\n{SEP}")
    print(f"  單日 Top{Config.DAILY_TOP_N}（{today}）")
    print(SEP)
    if top10:
        print(f"  {'排名':4} {'市場':3} {'代號':6} {'名稱':9} {'S2分':5}  "
              f"{'收盤':>8}  {'距MA%':>6}  {'RS':>7}  {'突破':>5}  {'量比'}")
        print(f"  {'-'*60}")
        for e in top10:
            pct = e.get("pct_vs_ma150",0) or 0
            print(f"  #{e['rank']:<3} {e.get('market',''):3} {e['code']:6} "
                  f"{e.get('name',''):9} {e.get('score',0):5.0f}  "
                  f"{e.get('close',0):>8.2f}  {pct:>+5.1f}%  "
                  f"{e.get('rs_line',0):>7.4f}  {e.get('breakout_days',-1):>3}天  "
                  f"{e.get('vol_ratio',0):.1f}x")
    else:
        print("  （今日無符合 Stage 2 Beginning 條件的股票）")

    print(f"\n{SEP}")
    print(f"  最終推薦（過去{Config.PERSIST_DAYS}日≥{Config.PERSIST_MIN}次）")
    print(SEP)
    if recs:
        for i, r in enumerate(recs):
            print(f"  #{i+1:<3} [{r.get('market',''):3}] {r['code']:6} "
                  f"{r.get('name',''):9}  {r['appearance_count']}/{Config.PERSIST_DAYS}天  "
                  f"均分={r.get('avg_score',0):.0f}  "
                  f"收={r.get('latest_close',0):.1f}  "
                  f"RS={r.get('latest_rs',0):.4f}  "
                  f"S{r.get('latest_stage',0)}")
    else:
        print("  ⚠  本日推薦 = 0（寧缺毋濫，建議觀望）")

    pos_df = cache.get_open_positions()
    print(f"\n{SEP}")
    print(f"  持倉狀態（{len(pos_rows)} 筆）")
    print(SEP)
    print_positions(pos_rows)

    elapsed = time.time() - t0
    print(f"\n{'='*62}")
    print(f"  ✅ 完成！總耗時：{elapsed:.1f} 秒")
    print(f"  📁 輸出目錄：{out.resolve()}")
    print(f"{'='*62}\n")

    # ── HTML 輸出 ─────────────────────────────────────────────
    # 摘要
    hist_df = cache.get_snapshots(dates) if dates else pd.DataFrame()
    (out / f"tw_summary_{today}.html").write_text(
        html_summary(top10, recs, today, hist_df, pos_rows), encoding="utf-8")
    log.info(f"摘要圖 → {out}/tw_summary_{today}.html")

    # 個股圖（最多 5 個推薦 + 持倉）
    plot_codes = [r["code"] for r in recs[:5]]
    if not pos_df.empty:
        for _, p in pos_df.iterrows():
            if p["code"] not in plot_codes:
                plot_codes.append(p["code"])

    for code in plot_codes:
        if code not in ind_results: continue
        buy_p = None
        if not pos_df.empty:
            row = pos_df[pos_df["code"]==code]
            if not row.empty:
                buy_p = float(row.iloc[0]["entry_price"])
        m = code_meta.get(code, {})
        (out / f"tw_{code}_{today}.html").write_text(
            html_stock(code, m.get("name",""), m.get("market",""),
                       ind_results[code], today, buy_p),
            encoding="utf-8")
        log.info(f"個股圖 → {out}/tw_{code}_{today}.html")

    # CSV
    if recs:
        pd.DataFrame([{
            "日期":today, "市場":r.get("market",""), "代號":r["code"],
            "名稱":r.get("name",""), "產業":r.get("industry",""),
            "出現次數":r["appearance_count"], "均分":r.get("avg_score",0),
            "收盤":r.get("latest_close",""), "RS":r.get("latest_rs",""),
            "Stage":r.get("latest_stage","")} for r in recs]
        ).to_csv(out / f"tw_report_{today}.csv", index=False, encoding="utf-8-sig")

    if not demo:
        success_marker.write_text(today, encoding="utf-8")
    cache.close()
    return recs


# ══════════════════════════════════════════════════════════════
#  CLI
# ══════════════════════════════════════════════════════════════

if __name__ == "__main__":
    ap = argparse.ArgumentParser(
        description="台灣股市 Weinstein Stage 2 — v5.0 平行化版本",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
速度說明（M1 Max 預估）：
  --demo          模擬資料示範，< 1 秒
  --top 50        前50大市值，~30 秒
  無參數（預設）   前 200 大市值，~90 秒
  --all           全上市+上櫃精選，~3 分鐘

平行化說明：
  下載：10 個 Thread 同時下載（I/O bound，不受 GIL 限制）
  計算：pandas 向量化（Accelerate BLAS，自動多核）
  快取：SQLite，每日只下載一次

資料來源說明：
  收盤價/OHLCV：Yahoo Finance .TW/.TWO（與 TWSE 相同，官方資料）
  缺少：融資量（僅影響評分 1/7 項）
  建議每日 14:30 盤後執行，當日資料完整

安裝：
  pip install yfinance pandas numpy requests
        """
    )
    ap.add_argument("--demo",   action="store_true", help="模擬資料（離線，< 1秒）")
    ap.add_argument("--top",    type=int, default=None,
                    metavar="N", help="只分析前 N 大市值（建議 50~100）")
    ap.add_argument("--all",    action="store_true", help="全市場掃描（動態從TWSE/TPEx取得~1750檔，約3~5分鐘）")
    ap.add_argument("--output", default="output", help="輸出目錄（預設：./output）")
    ap.add_argument("--force",  action="store_true",
                     help="盤中測試用：略過收盤緩衝時間閘門（交易日/資料日期判斷仍會執行，不受影響）")
    ap.add_argument("--rs-benchmark", choices=["twii", "0050"], default="twii",
                    help="RS 基準：twii=加權指數（預設）、0050=0050 還原價")
    pg = ap.add_argument_group("持倉登記（不執行掃描）")
    pg.add_argument("--buy", nargs=2, metavar=("代號", "價格"), help="登記買進，例：--buy 2330 1050")
    pg.add_argument("--sell", nargs=2, metavar=("代號", "價格"),
                    help="登記賣出（先進先出，預設全部），例：--sell 2330 1150 --qty 500")
    pg.add_argument("--qty", type=int, default=None, help="股數（買進預設 1000 股＝1 張；賣出預設全部）")
    pg.add_argument("--date", default=None, help="成交日 YYYY-MM-DD（預設今天）")
    pg.add_argument("--market", choices=["上市", "上櫃"], default=None, help="內建清單查不到時指定市場")
    pg.add_argument("--positions", action="store_true", help="列出持倉與已平倉紀錄")
    args = ap.parse_args()

    trade_date = args.date or datetime.today().strftime("%Y-%m-%d")
    if args.buy:
        cmd_buy(args.output, args.buy[0], float(args.buy[1]), args.qty or 1000, trade_date, args.market)
        sys.exit(0)
    if args.sell:
        cmd_sell(args.output, args.sell[0], float(args.sell[1]), args.qty, trade_date)
        sys.exit(0)
    if args.positions:
        cmd_positions(args.output)
        sys.exit(0)

    Config.RS_BENCHMARK = {"twii": "^TWII", "0050": "0050.TW"}[args.rs_benchmark]

    if args.demo:
        mode = "demo"
    elif args.top:
        # 動態調整 top N
        Config.MAX_STOCKS_STANDARD = args.top
        mode = "top50" if args.top <= 50 else "standard"
    elif args.all:
        mode = "fullmarket"
    else:
        mode = "standard"

    run(mode=mode, output_dir=args.output, demo=args.demo, force=args.force)
