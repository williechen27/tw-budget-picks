"""
④ 配置風控 Agent 使用：把預算換算成實際下單清單。

計算內容：
    - 依市場方向決定投入比例，其餘保留現金
    - 依預算級距決定檔數；混合模式 = 核心 ETF + 衛星個股
    - 整張 / 零股拆單、手續費（含最低手續費）、證交稅
    - 停損價（跌 8%，依台股升降單位取整）、全部停損時的最大虧損
    - 同一產業不超過衛星部位的 INDUSTRY_CAP

用法：
    python scripts/allocate.py --budget 30000 --risk mid --market market.json --picks picks.json [--max-loss-pct 10] [--out 檔案]
"""
from __future__ import annotations

import argparse
import math

from common import (BOARD_LOT, CORE_RATIO_BY_RISK, FEE_DISCOUNT, FEE_RATE,
                    INDUSTRY_CAP, MAX_FEE_RATIO, MIN_FEE_ODD, SHORT_MAX_HOLD_DAYS,
                    SHORT_MAX_RATIO, STOP_LOSS, TAX_ETF, TAX_STOCK, calc_fee,
                    industry_group,
                    dump, holdings_for_budget, load)


def tick_size(price: float, is_etf: bool) -> float:
    if is_etf:
        return 0.01 if price < 50 else 0.05
    for limit, tick in ((10, 0.01), (50, 0.05), (100, 0.1), (500, 0.5), (1000, 1.0)):
        if price < limit:
            return tick
    return 5.0


def stop_price(price: float, is_etf: bool) -> float:
    raw = price * (1 - STOP_LOSS)
    t = tick_size(raw, is_etf)
    return round(math.floor(raw / t + 1e-9) * t, 2)


def build_order(c: dict, amount: float, role: str) -> dict | None:
    """在 amount 元內盡量多買，回傳下單資訊；連 1 股都買不起則回傳 None。"""
    price = c["close"]
    is_etf = c["type"] == "etf"
    qty = int(amount // (price * (1 + FEE_RATE * FEE_DISCOUNT)))
    while qty > 0:
        lots, odd = divmod(qty, BOARD_LOT)
        cost = qty * price
        fee = (calc_fee(lots * BOARD_LOT * price, False) if lots else 0) + \
              (calc_fee(odd * price, True) if odd else 0)
        if cost + fee <= amount:
            break
        qty -= 1
    if qty <= 0:
        return None

    lots, odd = divmod(qty, BOARD_LOT)
    cost = round(qty * price, 2)
    buy_fee = (calc_fee(lots * BOARD_LOT * price, False) if lots else 0) + \
              (calc_fee(odd * price, True) if odd else 0)
    sp = stop_price(price, is_etf)
    tax_rate = TAX_ETF if is_etf else TAX_STOCK
    sell_value = qty * sp
    sell_fee = (calc_fee(lots * BOARD_LOT * sp, False) if lots else 0) + \
               (calc_fee(odd * sp, True) if odd else 0)
    sell_tax = round(sell_value * tax_rate)
    max_loss = round(cost - sell_value + buy_fee + sell_fee + sell_tax)

    return {
        "role": role,
        "type": c["type"],
        "code": c["code"],
        "name": c["name"],
        "industry": c.get("industry", ""),
        "price": price,
        "qty": qty,
        "lots": lots,
        "odd_shares": odd,
        "order_note": (f"{lots} 張" if lots else "") + (" + " if lots and odd else "")
                      + (f"{odd} 股零股" if odd else ""),
        "cost": cost,
        "buy_fee": buy_fee,
        "total_paid": round(cost + buy_fee),
        "stop_price": sp,
        "max_loss_if_stopped": max_loss,
        "reasons": c.get("reasons", []),
    }


def min_position() -> float:
    """手續費占比不超過 MAX_FEE_RATIO 的最小投入金額（以零股計）。"""
    return MIN_FEE_ODD / MAX_FEE_RATIO


def allocate_pool(cands: list[dict], pool: float, slots: int, role: str,
                  industry_cap: float | None, skipped: list) -> list[dict]:
    orders = []
    if slots <= 0 or pool <= 0 or not cands:
        return orders
    slots = max(1, min(slots, int(pool // min_position()) or 1))
    per = pool / slots
    max_per_ind = max(1, math.floor(slots * industry_cap)) if industry_cap else slots
    ind_count: dict[str, int] = {}
    for c in cands:
        if len(orders) >= slots:
            break
        ind = industry_group(c.get("industry", ""))
        if ind_count.get(ind, 0) >= max_per_ind:
            skipped.append({"code": c["code"], "name": c["name"],
                            "reason": f"同產業（{ind}）已達上限"})
            continue
        o = build_order(c, per, role)
        if o is None:
            skipped.append({"code": c["code"], "name": c["name"],
                            "reason": f"每檔預算 {per:,.0f} 元買不起 1 股（股價 {c['close']}）"})
            continue
        orders.append(o)
        ind_count[ind] = ind_count.get(ind, 0) + 1
    return orders


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, required=True)
    ap.add_argument("--risk", choices=["low", "mid", "high"], default="mid")
    ap.add_argument("--max-loss-pct", type=float, default=None,
                    help="使用者可承受的最大虧損（占預算 %）")
    ap.add_argument("--market", required=True)
    ap.add_argument("--picks", required=True)
    ap.add_argument("--out")
    args = ap.parse_args()

    market, picks = load(args.market), load(args.picks)
    budget, direction, mode = args.budget, picks["direction"], picks["mode"]
    exposure = market["exposure"]
    nmin, nmax = holdings_for_budget(budget)
    orders, skipped, notes = [], [], []

    if direction == "short":
        if picks.get("want_short") and picks.get("inverse"):
            inv = picks["inverse"][0]
            pool = budget * SHORT_MAX_RATIO
            o = build_order(inv, pool, "inverse")
            if o:
                o["max_hold_days"] = SHORT_MAX_HOLD_DAYS
                o["exit_conditions"] = [
                    "持有達 20 個交易日就檢查並出場",
                    "大盤轉回 Stage 1 或 Stage 2 就出場",
                ]
                orders.append(o)
            notes.append(f"偏空：反向 ETF 最多投入預算的 {SHORT_MAX_RATIO:.0%}，"
                         f"最多持有 {SHORT_MAX_HOLD_DAYS} 個交易日，大盤轉回 Stage 1/2 就出場。")
        else:
            notes.append("偏空：建議全部保留現金（空手）。")
    else:
        invest = budget * exposure
        if exposure < 1:
            notes.append(f"市場方向為觀望，只投入 {exposure:.0%} 預算。")
        if mode == "stock":
            orders = allocate_pool(picks["stocks"], invest, nmax, "satellite",
                                   INDUSTRY_CAP, skipped)
        elif mode == "etf":
            # 大盤型 ETF 彼此高度重疊，只留一檔；其餘名額給高股息／產業型
            cores = [e for e in picks["etfs"] if e.get("etf_kind") == "core"][:1]
            others = [e for e in picks["etfs"] if e.get("etf_kind") != "core"]
            orders = allocate_pool(cores + others, invest, min(nmax, len(cores + others)),
                                   "etf", INDUSTRY_CAP, skipped)
        else:  # mixed
            core_ratio = CORE_RATIO_BY_RISK[args.risk]
            cores = [e for e in picks["etfs"] if e.get("etf_kind") == "core"]
            core_pool = invest * core_ratio if picks["stocks"] else invest
            orders = allocate_pool(cores, core_pool, 1, "core", None, skipped)
            sat_pool = invest - sum(o["total_paid"] for o in orders)
            orders += allocate_pool(picks["stocks"], sat_pool, max(1, nmax - 1),
                                    "satellite", INDUSTRY_CAP, skipped)
            notes.append(f"混合模式：核心 ETF 約 {core_ratio:.0%}，其餘為衛星個股。")

    invested = sum(o["total_paid"] for o in orders)
    max_loss = sum(o["max_loss_if_stopped"] for o in orders)
    warnings = []
    if len(orders) < nmin and direction != "short":
        warnings.append(f"只配置到 {len(orders)} 檔，少於這個預算建議的 {nmin} 檔。")
    if args.max_loss_pct is not None and max_loss > budget * args.max_loss_pct / 100:
        warnings.append(f"全部停損最多虧 {max_loss:,} 元，超過可承受的 {args.max_loss_pct}%。")

    dump({
        "agent": "allocator",
        "budget": budget,
        "risk": args.risk,
        "mode": mode,
        "direction": direction,
        "exposure": exposure,
        "orders": orders,
        "skipped": skipped,
        "totals": {
            "invested": invested,
            "cash_left": round(budget - invested),
            "fees": sum(o["buy_fee"] for o in orders),
            "max_loss_if_all_stopped": max_loss,
            "max_loss_pct_of_budget": round(max_loss / budget * 100, 2) if budget else 0,
        },
        "notes": notes,
        "warnings": warnings,
    }, args.out)


if __name__ == "__main__":
    main()
