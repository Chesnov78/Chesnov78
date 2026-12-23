"""Rule-based backtests on the stored end-of-day chains.

Signals and fills use the same end-of-day snapshot. Exits are checked once per day, so
a stop can fill beyond its level. A trade is opened only if the account's equity covers the estimated margin of
everything open. Falling short later is counted but forces no sale. Assignment and interest on cash are not modelled.
"""
from collections import Counter

import numpy as np

from . import events, margin
from .analytics import MULTIPLIER, vol_history
from .market import Market, MarketError, days_between, fill_price
from .portfolio import fill_legs, merge, option_contracts
from .strategies import resolve

DEFAULTS = {
    "dte": 45, "contracts": 1, "every": 5, "max_open": 3, "profit_target": 50, "stop_loss": 200, "exit_dte": 21,
    "slippage": 0.5, "commission": 0.65, "capital": 100_000, "min_iv_rank": None, "max_iv_rank": None, "gex": "any",
    "margin": "regt", "margin_rate": None, "avoid": "none", "avoid_days": 3,
}


def _entry_block(cfg, day):
    """Reason an entry is filtered out today, or None."""
    lo, hi = cfg["min_iv_rank"], cfg["max_iv_rank"]
    if lo is not None or hi is not None:
        rank = day["iv_rank"]
        if np.isnan(rank):
            return "IV rank not available yet"
        if (lo is not None and rank < lo) or (hi is not None and rank > hi):
            return "IV rank filter"
    if cfg["gex"] != "any":
        if np.isnan(day["net_gex"]):
            return "No gamma exposure data"
        if (day["net_gex"] > 0) != (cfg["gex"] == "positive"):
            return "Gamma regime filter"
    return None


def _exit_reason(cfg, pnl, basis, dte):
    if dte <= 0:
        return "expiry"
    if cfg["profit_target"] and pnl >= basis * cfg["profit_target"] / 100:
        return "profit target"
    if cfg["stop_loss"] and pnl <= -basis * cfg["stop_loss"] / 100:
        return "stop loss"
    if cfg["exit_dte"] and dte <= cfg["exit_dte"]:
        return "time exit"
    return None


def run(con, symbol, specs, start=None, end=None, **options):
    cfg = {**DEFAULTS, **options}
    market = Market(con, symbol)
    dates = [d for d in market.dates if (start or "") <= d <= (end or "9999")]
    if len(dates) < 2:
        raise MarketError("Not enough days of data in that range.")
    hist = vol_history(con, symbol).set_index("date")
    realized, open_trades, trades, equity, skipped = 0.0, [], [], [], Counter()
    last_entry, required = None, []
    event_ahead = events.blocker(con, symbol, dates[0], cfg["avoid"], cfg["avoid_days"])

    def requirement(legs, date):
        found = margin.position(market, date, merge(legs), cfg["margin_rate"])[cfg["margin"]]
        if found is None:
            raise MarketError(f"Portfolio margin is not available for {symbol}. Use strategy margin.")
        return found

    for i, date in enumerate(dates):
        final, still_open, unrealized = i == len(dates) - 1, [], 0.0
        for tr in open_trades:
            marks = [market.mark(l, date) for l in tr["legs"]]
            gross = sum(l["qty"] * MULTIPLIER * (m["price"] - l["price"]) for l, m in zip(tr["legs"], marks))
            reason = _exit_reason(cfg, gross, tr["basis"], days_between(date, tr["front"]))
            reason = reason or ("end of test" if final else None)
            if not reason:
                unrealized += gross - tr["fees"]
                still_open.append(tr)
                continue
            fills = [fill_price(m, -1 if l["qty"] > 0 else 1, cfg["slippage"]) for l, m in zip(tr["legs"], marks)]
            live = [l for l, m in zip(tr["legs"], marks) if m["source"] != "settled"]
            pnl = sum(l["qty"] * MULTIPLIER * (p - l["price"]) for l, p in zip(tr["legs"], fills))
            pnl -= tr["fees"] + cfg["commission"] * option_contracts(live)
            realized += pnl
            trades.append({"entry": tr["entry"], "exit": date, "days": days_between(tr["entry"], date),
                           "legs": tr["legs"], "cost": tr["cost"], "margin": tr["margin"], "pnl": pnl, "reason": reason})
        open_trades = still_open
        held = [l for tr in open_trades for l in tr["legs"]]
        used = requirement(held, date)

        due = last_entry is None or i - last_entry >= cfg["every"]
        if due and not final and len(open_trades) < cfg["max_open"]:
            block = _entry_block(cfg, hist.loc[date]) or event_ahead(date)
            if block is None:
                try:
                    legs = fill_legs(market, date, resolve(market, date, specs, cfg["dte"], cfg["contracts"]),
                                     cfg["slippage"])
                except MarketError as e:
                    block = str(e)
            if not block:
                expiries = [l["expiry"] for l in legs if l["type"] != "S"]
                if not expiries:
                    raise MarketError("A strategy needs at least one option leg.")
                cost = sum(l["qty"] * MULTIPLIER * l["price"] for l in legs)
                fees = cfg["commission"] * option_contracts(legs)
                mids = [market.mark(l, date)["price"] for l in legs]
                slip = sum(l["qty"] * MULTIPLIER * (m - l["price"]) for l, m in zip(legs, mids)) - fees
                after = requirement([*held, *legs], date)
                if after > cfg["capital"] + realized + unrealized + slip:
                    block = "Not enough capital for the margin"
            if block:
                skipped[block] += 1
            else:
                open_trades.append({"entry": date, "legs": legs, "front": min(expiries), "cost": cost,
                                    "basis": abs(cost), "fees": fees, "margin": requirement(legs, date) if held else after})
                unrealized += slip
                used, last_entry = after, i
        equity.append(cfg["capital"] + realized + unrealized)
        required.append(used)

    return {"dates": dates, "equity": equity, "margin": required, "trades": trades,
            "stats": {**stats(np.array(equity), trades, cfg["capital"]),
                      **margin_stats(np.array(equity), np.array(required), cfg["capital"])},
            "skipped": dict(skipped)}


def margin_stats(equity, required, capital):
    """How much of the account the strategy tied up, and what it earned on that."""
    busy = required[required > 0]
    average = float(busy.mean()) if len(busy) else None
    return {"avg_margin": average, "peak_margin": float(required.max()),
            "return_on_margin": float((equity[-1] - capital) / average * 100) if average else None,
            "short_days": int((required > equity).sum())}


def stats(equity, trades, capital):
    pnl = np.array([t["pnl"] for t in trades])
    wins, losses = pnl[pnl > 0], pnl[pnl <= 0]
    curve = np.concatenate([[capital], equity])
    drawdown = curve - np.maximum.accumulate(curve)
    daily = np.diff(curve) / capital
    sd = daily.std(ddof=1)
    return {
        "total_pnl": float(equity[-1] - capital), "return_pct": float((equity[-1] / capital - 1) * 100),
        "trades": len(trades), "win_rate": float(len(wins) / len(pnl) * 100) if len(pnl) else None,
        "avg_win": float(wins.mean()) if len(wins) else None, "avg_loss": float(losses.mean()) if len(losses) else None,
        "worst_trade": float(pnl.min()) if len(pnl) else None,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else None,
        "max_drawdown": float(drawdown.min()),
        "sharpe": float(daily.mean() / sd * np.sqrt(252)) if sd > 0 else None,
    }
