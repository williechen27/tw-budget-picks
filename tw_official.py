"""
台股官方資料來源（證交所 TWSE、櫃買中心 TPEx）＋ 本機價格庫。

混合資料來源的做法：
    1. Yahoo Finance 仍是主要來源（2 年還原權值日K）。
    2. 每次成功下載的 Yahoo 資料都存進本機 `prices` 表。
    3. Yahoo 缺當日資料（整個掛掉，或某檔沒更新）時：
       用「本機價格庫的歷史 + 官方當日收盤」補成完整日K。
    4. 另外抓官方的三大法人買賣超、融資融券餘額，存進 `chips` 表（上市＋上櫃）。

注意：Yahoo 歷史是還原權值價，官方是實際成交價。只補「最新一天」時兩者相同；
若 Yahoo 連續多天失敗且期間有除權息，補上的價格會有落差，等 Yahoo 恢復後會被覆蓋。
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date

import pandas as pd
import requests

log = logging.getLogger("tw_official")

HEADERS = {"User-Agent": "Mozilla/5.0 (tw-budget-picks student project)"}
TWSE_INTERVAL = 1.5          # 證交所有頻率限制，每次請求間隔（秒）
INDEX_CODE = "^TWII"
_last_call = 0.0


# ══════════════════════════════════════════════════════════════
#  HTTP 與數字處理
# ══════════════════════════════════════════════════════════════

def _get_json(url: str, retries: int = 2) -> dict | None:
    global _last_call
    for i in range(retries + 1):
        wait = TWSE_INTERVAL - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()
        try:
            r = requests.get(url, headers=HEADERS, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            err = e
            log.debug(f"官方資料請求失敗（第 {i + 1} 次）{url}: {e}")
    log.warning(f"官方資料無法取得（已重試 {retries} 次）：{url.split('?')[0]}｜{type(err).__name__}: {err}")
    return None


def _post_json(url: str, data: dict, retries: int = 2) -> dict | None:
    """呼叫 TPEx 官方表格 API；官方頁面使用 POST + response=json。"""
    global _last_call
    for i in range(retries + 1):
        wait = TWSE_INTERVAL - (time.time() - _last_call)
        if wait > 0:
            time.sleep(wait)
        _last_call = time.time()
        try:
            r = requests.post(url, data=data, headers=HEADERS, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            err = e
            log.debug(f"官方資料 POST 失敗（第 {i + 1} 次）{url}: {e}")
    log.warning(f"官方資料 POST 無法取得（已重試 {retries} 次）：{url}｜{type(err).__name__}: {err}")
    return None


def _num(s) -> float | None:
    if s is None:
        return None
    s = str(s).replace(",", "").strip()
    if s in ("", "--", "---", "----", "X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _ymd(d: date) -> str:
    return d.strftime("%Y%m%d")


# ══════════════════════════════════════════════════════════════
#  官方資料抓取（每個函式抓「某一天」的全市場資料）
# ══════════════════════════════════════════════════════════════

def twse_quotes(d: date) -> tuple[pd.DataFrame, float | None]:
    """上市全部股票當日行情 + 加權指數收盤。休市或尚未公布時回傳空表。"""
    j = _get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX"
                  f"?date={_ymd(d)}&type=ALLBUT0999&response=json")
    if not j or j.get("stat") != "OK":
        if j:
            log.info(f"證交所 {d} 行情未提供：{j.get('stat')}")
        return pd.DataFrame(), None
    rows, twii = [], None
    for t in j.get("tables", []):
        fields = t.get("fields") or []
        if "證券代號" in fields:
            ix = {f: i for i, f in enumerate(fields)}
            for x in t.get("data", []):
                rows.append({
                    "code": x[ix["證券代號"]].strip(),
                    "open": _num(x[ix["開盤價"]]), "high": _num(x[ix["最高價"]]),
                    "low": _num(x[ix["最低價"]]), "close": _num(x[ix["收盤價"]]),
                    "volume": _num(x[ix["成交股數"]]),
                })
        elif "收盤指數" in fields:
            for x in t.get("data", []):
                if x[0].strip() == "發行量加權股價指數":
                    twii = _num(x[1])
    df = pd.DataFrame(rows).dropna(subset=["close"]) if rows else pd.DataFrame()
    return df, twii


def tpex_quotes(d: date) -> pd.DataFrame:
    """上櫃全部股票當日行情。"""
    j = _get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes"
                  f"?date={d.strftime('%Y/%m/%d')}&response=json")
    if not j or str(j.get("stat", "")).lower() != "ok":
        return pd.DataFrame()
    rows = []
    for t in j.get("tables", []):
        fields = t.get("fields") or []
        if "代號" not in fields or "收盤" not in fields:
            continue
        ix = {f: i for i, f in enumerate(fields)}
        for x in t.get("data", []):
            rows.append({
                "code": x[ix["代號"]].strip(),
                "open": _num(x[ix["開盤"]]), "high": _num(x[ix["最高"]]),
                "low": _num(x[ix["最低"]]), "close": _num(x[ix["收盤"]]),
                "volume": _num(x[ix["成交股數"]]),
            })
    return pd.DataFrame(rows).dropna(subset=["close"]) if rows else pd.DataFrame()


def twse_institutional(d: date) -> pd.DataFrame:
    """上市三大法人買賣超（單位：股）。"""
    j = _get_json("https://www.twse.com.tw/rwd/zh/fund/T86"
                  f"?date={_ymd(d)}&selectType=ALLBUT0999&response=json")
    if not j or j.get("stat") != "OK":
        return pd.DataFrame()
    ix = {f: i for i, f in enumerate(j["fields"])}
    rows = []
    for x in j.get("data", []):
        rows.append({
            "code": x[ix["證券代號"]].strip(),
            "foreign_net": _num(x[ix["外陸資買賣超股數(不含外資自營商)"]]),
            "trust_net": _num(x[ix["投信買賣超股數"]]),
            "dealer_net": _num(x[ix["自營商買賣超股數"]]),
            "inst_net": _num(x[ix["三大法人買賣超股數"]]),
        })
    return pd.DataFrame(rows)


def twse_margin(d: date) -> pd.DataFrame:
    """上市融資融券餘額（單位：張）。"""
    j = _get_json("https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN"
                  f"?date={_ymd(d)}&selectType=ALL&response=json")
    if not j or j.get("stat") != "OK":
        return pd.DataFrame()
    rows = []
    for t in j.get("tables", []):
        fields = t.get("fields") or []
        if not fields or fields[0] != "代號":
            continue
        # 欄位：代號 名稱 | 融資 買進 賣出 現金償還 前日餘額 今日餘額 限額 | 融券 買進 賣出 現券償還 前日餘額 今日餘額 限額 | …
        for x in t.get("data", []):
            m_prev, m_now = _num(x[5]), _num(x[6])
            s_prev, s_now = _num(x[11]), _num(x[12])
            rows.append({
                "code": x[0].strip(),
                "margin_balance": m_now,
                "margin_change": None if m_now is None or m_prev is None else m_now - m_prev,
                "short_balance": s_now,
                "short_change": None if s_now is None or s_prev is None else s_now - s_prev,
            })
    return pd.DataFrame(rows)


def _openapi_rows(j) -> list[dict]:
    """把 TPEx OpenAPI 常見的 list 或 fields/data 格式統一成 dict。"""
    if isinstance(j, list):
        return [x for x in j if isinstance(x, dict)]
    if not isinstance(j, dict):
        return []
    if isinstance(j.get("data"), list) and j["data"] and isinstance(j["data"][0], dict):
        return j["data"]
    fields = j.get("fields") or []
    return [dict(zip(fields, x)) for x in j.get("data", []) if isinstance(x, (list, tuple))]


def _pick(row: dict, *names):
    for name in names:
        if name in row:
            return row[name]
    return None


def _legacy_table_rows(j) -> list[dict]:
    """解析 TPEx 舊版 JSON（tables/fields/data）格式。"""
    if not isinstance(j, dict):
        return []
    rows = []
    for table in j.get("tables", []):
        fields = table.get("fields") or []
        for values in table.get("data", []):
            if isinstance(values, (list, tuple)):
                rows.append(dict(zip(fields, values)))
    return rows


def _legacy_table_data(j) -> list[tuple[list, list]]:
    """保留重複欄位的 TPEx tables/fields/data 原始列。"""
    if not isinstance(j, dict):
        return []
    out = []
    for table in j.get("tables", []):
        fields = table.get("fields") or []
        out.extend((fields, values) for values in table.get("data", [])
                   if isinstance(values, (list, tuple)))
    return out


def tpex_institutional(d: date) -> pd.DataFrame:
    """上櫃法人買賣超（單位：股）。

    TPEx 的逐檔頁面分成外資與投信，資料欄位單位是張；
    將買超與賣超兩頁合併，避免只留下買超股票。
    """
    base = "https://www.tpex.org.tw/www/zh-tw/"
    foreign: dict[str, dict[str, float | None]] = {}
    for search_type in ("buy", "sell"):
        j = _post_json(base + "insti/qfiiStat", {
            "type": "Daily", "searchType": search_type,
            "date": d.strftime("%Y%m%d"), "response": "json",
        })
        for fields, values in _legacy_table_data(j):
            try:
                code = str(values[fields.index("代號")]).strip()
            except (ValueError, IndexError):
                code = ""
            if not code or len(values) < 12:
                continue
            # fields: 排行、代號、名稱，外資非自營買賣超、外資自營買賣超、外資合計買賣超
            foreign[code] = {
                # values[11] 是外資及陸資合計買賣超（張）；TPEx 頁面沒有
                # 全部自營商逐檔明細，因此不把外資自營商欄位誤標成自營商合計。
                "foreign_net": (_num(values[11]) or 0) * 1000,
            }

    trust: dict[str, float] = {}
    for search_type in ("buy", "sell"):
        j = _post_json(base + "insti/sitcStat", {
            "type": "Daily", "searchType": search_type,
            "date": d.strftime("%Y%m%d"), "response": "json",
        })
        for fields, values in _legacy_table_data(j):
            try:
                code = str(values[fields.index("代號")]).strip()
            except (ValueError, IndexError):
                code = ""
            if code and len(values) >= 6:
                trust[code] = (_num(values[5]) or 0) * 1000

    out = []
    for code in sorted(set(foreign) | set(trust)):
        f = foreign.get(code, {})
        t = trust.get(code, 0)
        foreign_net = f.get("foreign_net")
        dealer_net = None
        out.append({
            "code": code,
            "foreign_net": foreign_net,
            "trust_net": t,
            "dealer_net": dealer_net,
            "inst_net": (foreign_net or 0) + t + (dealer_net or 0),
        })
    return pd.DataFrame(out)


def tpex_margin(d: date) -> pd.DataFrame:
    """上櫃融資融券餘額（單位：張）。"""
    j = _post_json("https://www.tpex.org.tw/www/zh-tw/margin/balance", {
        "date": d.strftime("%Y%m%d"), "response": "json",
    })
    rows = _legacy_table_rows(j)
    out = []
    for x in rows:
        code = str(x.get("代號", "")).strip()
        if not code:
            continue
        values = list(x.values())
        if len(values) < 15:
            continue
        m_prev, m_now = _num(values[2]), _num(values[6])
        s_prev, s_now = _num(values[10]), _num(values[14])
        m_change = None if m_now is None or m_prev is None else m_now - m_prev
        s_change = None if s_now is None or s_prev is None else s_now - s_prev
        out.append({
            "code": code, "margin_balance": m_now,
            "margin_change": m_change if m_change is not None else (
                None if m_now is None or m_prev is None else m_now - m_prev),
            "short_balance": s_now,
            "short_change": s_change if s_change is not None else (
                None if s_now is None or s_prev is None else s_now - s_prev),
        })
    return pd.DataFrame(out)


class OfficialDay:
    """某一天的官方資料，第一次用到時才下載，之後重複使用。"""

    def __init__(self, d: date):
        self.d = d
        self._twse = self._tpex = None
        self._twii = None

    def _load_twse(self):
        if self._twse is None:
            self._twse, self._twii = twse_quotes(self.d)
        return self._twse

    def _load_tpex(self):
        if self._tpex is None:
            self._tpex = tpex_quotes(self.d)
        return self._tpex

    def twii_close(self) -> float | None:
        self._load_twse()
        return self._twii

    def bar(self, code: str, market: str) -> dict | None:
        df = self._load_tpex() if market == "上櫃" else self._load_twse()
        if df.empty:
            return None
        hit = df[df["code"] == code]
        if hit.empty:
            return None
        r = hit.iloc[0].to_dict()
        # 當天沒成交時開高低為空，用收盤價補
        for k in ("open", "high", "low"):
            if r.get(k) is None or pd.isna(r.get(k)):
                r[k] = r["close"]
        return r

    def all_quotes(self) -> pd.DataFrame:
        a, b = self._load_twse(), self._load_tpex()
        parts = [x.assign(market=m) for x, m in ((a, "上市"), (b, "上櫃")) if not x.empty]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


# ══════════════════════════════════════════════════════════════
#  本機價格庫（SQLite）
# ══════════════════════════════════════════════════════════════

class PriceStore:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS prices(
            code TEXT, date TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            source TEXT,
            PRIMARY KEY(code, date)
        );
        CREATE TABLE IF NOT EXISTS chips(
            code TEXT, date TEXT,
            foreign_net REAL, trust_net REAL, dealer_net REAL, inst_net REAL,
            margin_balance REAL, margin_change REAL,
            short_balance REAL, short_change REAL,
            PRIMARY KEY(code, date)
        );
        """)
        conn.commit()

    def save(self, code: str, df: pd.DataFrame, source: str) -> None:
        if df is None or df.empty:
            return
        rows = [(code, str(pd.Timestamp(dt).date()),
                 _f(r.get("open")), _f(r.get("high")), _f(r.get("low")),
                 _f(r.get("close")), _f(r.get("volume")), source)
                for dt, r in df.iterrows()]
        self.conn.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()

    def load(self, code: str) -> pd.DataFrame:
        df = pd.read_sql_query(
            "SELECT date, open, high, low, close, volume FROM prices WHERE code=? ORDER BY date",
            self.conn, params=(code,))
        if df.empty:
            return df
        df.index = pd.to_datetime(df.pop("date"))
        return df

    def save_chips(self, d: date, inst: pd.DataFrame, margin: pd.DataFrame) -> int:
        if inst.empty and margin.empty:
            return 0
        if inst.empty:
            merged = margin
        elif margin.empty:
            merged = inst
        else:
            merged = inst.merge(margin, on="code", how="outer")
        cols = ["foreign_net", "trust_net", "dealer_net", "inst_net",
                "margin_balance", "margin_change", "short_balance", "short_change"]
        rows = [(r["code"], d.isoformat(), *[_f(r.get(c)) for c in cols])
                for r in merged.to_dict("records")]
        self.conn.executemany("INSERT OR REPLACE INTO chips VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        self.conn.commit()
        return len(rows)


def _f(v):
    try:
        return None if v is None or pd.isna(v) else float(v)
    except (TypeError, ValueError):
        return None


def append_bar(base: pd.DataFrame, d: date, bar: dict) -> pd.DataFrame:
    """在歷史日K後面補上一根（同一天已存在則取代）。"""
    row = pd.DataFrame([{k: bar.get(k) for k in ("open", "high", "low", "close", "volume")}],
                       index=[pd.Timestamp(d)])
    if base is None or base.empty:
        return row
    base = base[base.index.normalize() != pd.Timestamp(d)]
    return pd.concat([base[["open", "high", "low", "close", "volume"]], row]).sort_index()
