"""Risk of every open trade together, on one axis: the percentage move of the S&P 500.

Each symbol is assumed to move by its beta times the market's move. P&L is the change from now, so what has already
been won or lost is left out. Implied volatilities stay with their strikes, plus the shift asked for.
"""
from datetime import date as Date, timedelta

import numpy as np

from . import margin, pricing
from .analytics import MULTIPLIER, order
from .market import Market, days_between, years_between
from .portfolio import list_trades, merge
from .ranges import load
from .risk import _inputs

BENCHMARKS = ("SPX", "SPY")
SAME = {"SPX", "SPXW", "XSP", "SPY"}  # these are the S&P 500, so their beta is one by definition
SLICES = (-20, -15, -10, -7, -5, -3, -1, 0, 1, 3, 5, 7, 10, 15, 20)
GRID_MOVES, GRID_SHIFTS = (-15, -10, -5, -3, 0, 3, 5, 10), (-5, 0, 5, 10, 20)


def beta(con, symbol, date):
    """Slope of daily returns on the S&P 500's over the past year, or None without 60 shared days."""
    if symbol in SAME:
        return 1.0
    own = load(con, symbol, date).set_index("date")["close"]
    for name in BENCHMARKS:
        both = own.to_frame("a").join(load(con, name, date).set_index("date")["close"].rename("b"), how="inner")
        moves = np.log(both).diff().dropna().tail(252)
        if len(moves) >= 60 and moves["b"].var() > 0:
            return float(moves.cov().loc["a", "b"] / moves["b"].var())
    return None


def _value(legs, inputs, prices, on, shift=0.0):
    total = np.zeros_like(prices)
    for l, i in zip(legs, inputs):
        n = l["qty"] * MULTIPLIER
        if i is None:
            total += n * prices
        else:
            total += n * pricing.price(prices, l["strike"], years_between(on, l["expiry"]), i[1], i[2],
                                       max(i[0] + shift, 0.01) if i[0] else 0.0, l["type"] == "C")
    return total


def analyze(con, date, days=None, iv_shift=0.0, width=0.15, exclude=(), betas=None, margin_rate=None):
    """`days` is how far ahead the scenario lies; by default, the first expiry."""
    found, symbols = [], []
    for (symbol,) in con.execute("SELECT DISTINCT symbol FROM trades ORDER BY symbol").fetchall():
        market = Market(con, symbol)
        seen = [m for m in market.moments if order(m) <= order(date)]
        if not seen:
            continue
        at = seen[-1]
        trades = [t for t in list_trades(con, symbol, at) if t["legs"]]
        if not trades:
            continue
        measured = beta(con, symbol, at)
        used = (betas or {}).get(symbol, 1.0 if measured is None else measured)
        kept = [t for t in trades if t["id"] not in exclude]
        need = margin.position(market, at, merge([l for t in kept for l in t["legs"]]), margin_rate)
        symbols.append({"symbol": symbol, "spot": market.spots[at], "as_of": at, "old": at[:10] < date[:10],
                        "beta": used, "measured": measured, **need})
        for t in trades:
            found.append((t, symbols[-1], [None if l["type"] == "S" else _inputs(market, l, at) for l in t["legs"]]))
    options = [l["expiry"] for t, _, _ in found if t["id"] not in exclude for l in t["legs"] if l["type"] != "S"]
    span = max((days_between(date, e) for e in options), default=0)
    first = min((days_between(date, e) for e in options), default=0)
    days = max(0, min(first if days is None else int(days), span))
    # Counted to the close, except that zero days ahead keeps the time of day.
    when = date if not days else (Date.fromisoformat(date[:10]) + timedelta(days=days)).isoformat()

    x = np.unique(np.concatenate([np.linspace(-width, width, 121), [0.0]]))
    at, grid = np.array(SLICES) / 100, np.array(GRID_MOVES) / 100
    total = {k: np.zeros_like(x) for k in ("today", "scenario")}
    slices, table = {k: np.zeros_like(at) for k in total}, np.zeros((len(GRID_SHIFTS), len(grid)))
    sums, trades = dict.fromkeys(("one_pct", "theta", "vega", "pnl"), 0.0), []
    for t, s, inputs in found:
        legs, moved = t["legs"], lambda move: np.maximum(s["spot"] * (1 + s["beta"] * move), 1e-6)
        now = _value(legs, inputs, np.array([s["spot"]]), date)[0]
        change = lambda move, on, shift: _value(legs, inputs, moved(move), on, shift) - now
        row = {"id": t["id"], "symbol": t["symbol"], "name": t["name"], "included": t["id"] not in exclude,
               "expiry": min((l["expiry"] for l in legs if l["type"] != "S"), default=None),
               "pnl": t["pnl"], "one_pct": t["greeks"]["delta"] * s["spot"] * s["beta"] * 0.01,
               "theta": t["greeks"]["theta"], "vega": t["greeks"]["vega"],
               "scenario": change(x, when, iv_shift).tolist(),
               "slices": change(at, when, iv_shift).tolist()}
        trades.append(row)
        if not row["included"]:
            continue
        total["today"] += change(x, date, 0.0)
        total["scenario"] += row["scenario"]
        slices["today"] += change(at, date, 0.0)
        slices["scenario"] += row["slices"]
        table += np.array([change(grid, when, v / 100) for v in GRID_SHIFTS])
        for k in sums:
            sums[k] += row[k]
    kept = [s for s in symbols if any(r["included"] and r["symbol"] == s["symbol"] for r in trades)]
    low = int(np.argmin(total["scenario"]))
    return {"date": date, "when": when, "days": days, "span": span, "x": x.tolist(), "symbols": symbols, "trades": trades,
            **{k: v.tolist() for k, v in total.items()}, "sums": sums,
            "worst": {"move": float(x[low]), "pnl": float(total["scenario"][low])},
            "regt": sum(s["regt"] for s in kept),
            "portfolio": None if any(s["portfolio"] is None for s in kept) else sum(s["portfolio"] for s in kept),
            "slices": [{"pct": p, "today": float(a), "scenario": float(b)}
                       for p, a, b in zip(SLICES, slices["today"], slices["scenario"])],
            "grid": {"moves": GRID_MOVES, "shifts": GRID_SHIFTS, "values": table.tolist()}}
