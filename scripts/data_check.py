"""
① 資料 Agent 使用：檢查資料是否最新，並與證交所／櫃買中心官方收盤價交叉比對（同一天）。

用法：
    python scripts/data_check.py [--refresh] [--out 檔案]

--refresh：資料過期且已過 14:30 時，自動執行 tw_stage2_v5.py --force 補資料。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date, datetime, timedelta


from common import DB_PATH, OUTPUT_DIR, PROJECT_DIR, UTF8_ENV, connect_db, dump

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


def official_crosscheck(d: str) -> dict:
    """用證交所／櫃買中心「同一天」的官方收盤價，核對資料庫的收盤價（上市＋上櫃）。"""
    import tw_official as off
    official = off.OfficialDay(date.fromisoformat(d)).all_quotes()
    if official.empty:
        return {"ok": None, "date": d, "error": f"官方 {d} 行情尚未公布或無法連線"}
    off_close = dict(zip(official["code"], official["close"]))

    with connect_db() as conn:
        db_rows = conn.execute("SELECT code, close FROM indicators WHERE date=?", (d,)).fetchall()
        src = dict(conn.execute(
            "SELECT source, COUNT(*) FROM prices WHERE date=? GROUP BY source", (d,)
        ).fetchall()) if conn.execute(
            "SELECT name FROM sqlite_master WHERE name='prices'").fetchone() else {}

    mismatches, compared = [], 0
    for code, close in db_rows:
        if code not in off_close or not close:
            continue
        compared += 1
        diff = abs(close - off_close[code]) / off_close[code]
        if diff > DIFF_WARN:
            mismatches.append({"code": code, "db_close": round(close, 2),
                               "official_close": off_close[code],
                               "diff_pct": round(diff * 100, 2)})
    return {"ok": not mismatches, "date": d, "compared": compared,
            "mismatches": mismatches, "price_sources": src}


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
                encoding="utf-8", errors="replace", env=UTF8_ENV,
            )
            refreshed = proc.returncode == 0
            refresh_log = (proc.stdout + proc.stderr)[-1500:]
            latest = db_latest_date()

    last_success = None
    p = OUTPUT_DIR / "last_success.txt"
    if p.exists():
        last_success = p.read_text(encoding="utf-8").strip()

    stale = latest is None or latest < expected
    cross = official_crosscheck(latest) if latest else {"ok": None, "error": "資料庫沒有資料"}

    issues = []
    if stale:
        issues.append(f"資料庫最新日期 {latest}，應有 {expected} 的資料（國定假日可忽略）")
    if cross.get("ok") is False:
        issues.append(f"{len(cross['mismatches'])} 檔收盤價與證交所差異超過 {DIFF_WARN:.0%}")
    if cross.get("ok") is None:
        issues.append(cross.get("error", "無法交叉比對"))
    n_off = cross.get("price_sources", {}).get("official", 0)
    if n_off:
        issues.append(f"{latest} 有 {n_off} 檔的當日價格來自官方資料（Yahoo 當天缺資料），已自動補上")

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
        "official_crosscheck": cross,
        "usable": latest is not None and cross.get("ok") is not False,
        "issues": issues,
    }, args.out)


if __name__ == "__main__":
    main()
