"""
預算選股 Skill 共用設定與工具。

所有數字（股價、股數、費用、停損）都由這裡和各腳本計算，
Agent 只負責判斷與解說，不自行產生數字。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path

# Windows 預設編碼是 cp950（Big5），印出 emoji 或部分中文會當掉；統一改用 UTF-8 輸出
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 子程式也用 UTF-8（給 subprocess.run(env=UTF8_ENV) 使用）
import os as _os
UTF8_ENV = {**_os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


# ── 路徑 ──────────────────────────────────────────────────────
SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_DIR = SCRIPTS_DIR.parent              # scripts/ → 專案根目錄
OUTPUT_DIR = PROJECT_DIR / "output"
DB_PATH = OUTPUT_DIR / "tw_weinstein.db"
RUNS_DIR = OUTPUT_DIR / "skill_runs"

# 讓腳本可以 import 現有的選股程式
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))


# ── 交易成本（可依券商調整）────────────────────────────────────
FEE_RATE = 0.001425          # 手續費率（單邊），未打折
FEE_DISCOUNT = 1.0           # 券商折扣，例如 6 折填 0.6
MIN_FEE_BOARD = 20           # 整股每筆最低手續費（元）
MIN_FEE_ODD = 1              # 零股每筆最低手續費（元），各券商不同
TAX_STOCK = 0.003            # 個股證交稅（賣出）
TAX_ETF = 0.001              # ETF 證交稅（賣出）
BOARD_LOT = 1000             # 一張 = 1000 股


# ── 風控參數 ──────────────────────────────────────────────────
STOP_LOSS = 0.08             # 跌 8% 停損（沿用 tw_stage2_v5 Config.STOP_LOSS）
INDUSTRY_CAP = 0.40          # 衛星部位中，同一產業最多占 40%
MAX_FEE_RATIO = 0.005        # 單筆手續費不超過投入金額的 0.5%

# 大盤方向 → 投入比例
EXPOSURE = {"long": 1.0, "neutral": 0.5, "short": 0.0}
SHORT_MAX_RATIO = 0.30       # 偏空且使用者選做空：反向 ETF 最多占預算 30%
SHORT_MAX_HOLD_DAYS = 20     # 反向 ETF 最多持有 20 個交易日

# 混合模式：核心 ETF 比例（依可承受虧損調整）
CORE_RATIO_BY_RISK = {"low": 0.8, "mid": 0.7, "high": 0.5}

# 預算級距 → 建議檔數（含核心 ETF）
def holdings_for_budget(budget: float) -> tuple[int, int]:
    if budget < 10_000:
        return 1, 2
    if budget < 100_000:
        return 2, 4
    if budget < 500_000:
        return 4, 6
    return 6, 10


# ── ETF 名單 ──────────────────────────────────────────────────
# kind: core = 大盤型（混合模式的核心）；dividend = 高股息；sector = 產業型；inverse = 反向
ETF_LIST = [
    {"code": "0050",   "name": "元大台灣50",       "kind": "core"},
    {"code": "006208", "name": "富邦台50",         "kind": "core"},
    {"code": "00692",  "name": "富邦公司治理",     "kind": "core"},
    {"code": "00850",  "name": "元大臺灣ESG永續",  "kind": "core"},
    {"code": "0056",   "name": "元大高股息",       "kind": "dividend"},
    {"code": "00878",  "name": "國泰永續高股息",   "kind": "dividend"},
    {"code": "00713",  "name": "元大台灣高息低波", "kind": "dividend"},
    {"code": "00919",  "name": "群益台灣精選高息", "kind": "dividend"},
    {"code": "00881",  "name": "國泰台灣5G+",      "kind": "sector"},
    {"code": "00891",  "name": "中信關鍵半導體",   "kind": "sector"},
    {"code": "00892",  "name": "富邦台灣半導體",   "kind": "sector"},
    {"code": "00632R", "name": "元大台灣50反1",    "kind": "inverse"},
]


# ── 工具 ──────────────────────────────────────────────────────
def connect_db() -> sqlite3.Connection:
    if not DB_PATH.exists():
        raise SystemExit(f"找不到資料庫 {DB_PATH}，請先執行 tw_stage2_v5.py --force 建立資料。")
    return sqlite3.connect(DB_PATH)


def stock_meta() -> dict[str, dict]:
    """代號 → {name, industry, market}，來自 tw_stage2_v5 內建清單。"""
    import tw_stage2_v5 as tw
    meta = {}
    for code, name, ind in tw.TWSE_TOP:
        meta[code] = {"name": name, "industry": ind, "market": "上市"}
    for code, name, ind in tw.TPEX_SELECT:
        meta[code] = {"name": name, "industry": ind, "market": "上櫃"}
    return meta


def calc_fee(amount: float, odd_lot: bool) -> int:
    fee = amount * FEE_RATE * FEE_DISCOUNT
    floor = MIN_FEE_ODD if odd_lot else MIN_FEE_BOARD
    return int(max(round(fee), floor))


# 產業歸類：細分類合併成大類，用於產業集中度檢查
INDUSTRY_GROUPS = {"銀行": "金融", "保險": "金融", "證券": "金融", "金控": "金融",
                   "IC設計": "半導體", "封測": "半導體", "記憶體": "半導體",
                   "航空": "航空航運", "航運": "航空航運",
                   "電腦": "電腦伺服器", "伺服器": "電腦伺服器", "機殼": "電腦伺服器"}


def industry_group(industry: str) -> str:
    return INDUSTRY_GROUPS.get(industry, industry)


def today_str() -> str:
    return date.today().isoformat()


def new_run_dir() -> Path:
    d = RUNS_DIR / datetime.now().strftime("%Y-%m-%d_%H%M%S")
    d.mkdir(parents=True, exist_ok=True)
    return d


def dump(obj, path: str | Path | None = None) -> None:
    """輸出 JSON 到 stdout，並視需要寫入檔案。"""
    text = json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    if path:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
    print(text)


def load(path: str | Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
