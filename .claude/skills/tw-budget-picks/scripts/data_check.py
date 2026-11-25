"""
① 資料 Agent 使用：檢查資料是否最新，並與證交所官方收盤價交叉比對。

用法：
    run.sh data_check.py [--refresh] [--out 檔案]

--refresh：資料過期且已過 14:30 時，自動執行 tw_stage2_v5.py --force 補資料。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date, datetime, timedelta

import requests

from common import DB_PATH, OUTPUT_DIR, PROJECT_DIR, connect_db, dump

TWSE_DAY_ALL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
DIFF_WARN = 0.01      # 收盤價差超過 1% 視為異常
CLOSE_READY = (14, 30)


def expected_trading_date(now: datetime) -> date:
    """最近一個應該已有收盤資料的平日（不含國定假日判斷）。"""
    d = now.date()
    if (now.hour, now.minute) < CLOSE_READY:
        d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def db_latest_date() -> str | None:
    with connect_db() as conn:
        row = conn.execute("SELECT MAX(date) FROM indicators").fetchone()
    return row[0] if row else None


def roc_to_iso(s: str) -> str:
    y, m, d = int(s[:-4]), int(s[-4:-2]), int(s[-2:])
    return date(y + 1911, m, d).isoformat()


def twse_crosscheck() -> dict:
    """抓證交所全市場日報，跟資料庫同一天的收盤價比對。"""
    try:
        r = requests.get(TWSE_DAY_ALL, timeout=20)
        r.raise_for_status()
        rows = r.json()
    except Exception as e:
        return {"ok": None, "error": f"證交所 API 無法連線：{e}"}
    if not rows:
        return {"ok": None, "error": "證交所 API 回傳空資料"}

    twse_date = roc_to_iso(rows[0]["Date"])
    official = {}
    for x in rows:
        try:
            official[x["Code"]] = float(x["ClosingPrice"])
        except (ValueError, KeyError):
            continue

    with connect_db() as conn:
        db_rows = conn.execute(
            "SELECT code, close FROM indicators WHERE date=?", (twse_date,)
        ).fetchall()
    if not db_rows:
        return {"ok": None, "twse_date": twse_date,
                "error": f"資料庫沒有 {twse_date} 的資料可比對"}

    mismatches, compared = [], 0
    for code, close in db_rows:
        if code not in official or not close:
            continue
        compared += 1
        diff = abs(close - official[code]) / official[code]
        if diff > DIFF_WARN:
            mismatches.append({"code": code, "db_close": round(close, 2),
                               "twse_close": official[code],
                               "diff_pct": round(diff * 100, 2)})
    return {"ok": not mismatches, "twse_date": twse_date,
            "compared": compared, "mismatches": mismatches}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()

    now = datetime.now()
    expected = expected_trading_date(now).isoformat()
    latest = db_latest_date()
    refreshed, refresh_log = False, None

    if args.refresh and (latest is None or latest < expected):
        if (now.hour, now.minute) >= CLOSE_READY or expected < now.date().isoformat():
            proc = subprocess.run(
                [sys.executable, str(PROJECT_DIR / "tw_stage2_v5.py"), "--force"],
                cwd=PROJECT_DIR, capture_output=True, text=True, timeout=900,
            )
            refreshed = proc.returncode == 0
            refresh_log = (proc.stdout + proc.stderr)[-1500:]
            latest = db_latest_date()

    last_success = None
    p = OUTPUT_DIR / "last_success.txt"
    if p.exists():
        last_success = p.read_text().strip()

    stale = latest is None or latest < expected
    cross = twse_crosscheck()

    issues = []
    if stale:
        issues.append(f"資料庫最新日期 {latest}，應有 {expected} 的資料（國定假日可忽略）")
    if cross.get("ok") is False:
        issues.append(f"{len(cross['mismatches'])} 檔收盤價與證交所差異超過 {DIFF_WARN:.0%}")
    if cross.get("ok") is None:
        issues.append(cross.get("error", "無法交叉比對"))

    dump({
        "agent": "data",
        "checked_at": now.isoformat(timespec="seconds"),
        "db_path": str(DB_PATH),
        "db_latest_date": latest,
        "expected_date": expected,
        "last_success": last_success,
        "stale": stale,
        "refreshed": refreshed,
        "refresh_log_tail": refresh_log,
        "twse_crosscheck": cross,
        "usable": latest is not None and cross.get("ok") is not False,
        "issues": issues,
    }, args.out)


if __name__ == "__main__":
    main()
