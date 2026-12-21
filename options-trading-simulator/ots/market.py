"""Prices for individual legs on a given date, shared by positions and backtests.

A leg is a dict: type ("C", "P" or "S" for 100 shares), qty (signed), and for options
expiry and strike.
"""
from datetime import date as Date

import numpy as np

from . import pricing
from .analytics import MULTIPLIER, load_day

GREEKS = ("delta", "gamma", "theta", "vega")


class MarketError(ValueError):
    """A request the data cannot satisfy; the message is meant for the user."""


def days_between(a, b):
    return (Date.fromisoformat(b) - Date.fromisoformat(a)).days


def fill_price(mark, side, slippage):
    """Fill between mid (slippage 0) and the far side of the market (1). side is +1 buy, -1 sell."""
    if mark["bid"] is None or mark["ask"] is None:
        return mark["price"]
    return mark["price"] + side * slippage * (mark["ask"] - mark["bid"]) / 2


class Market:
    def __init__(self, con, symbol):
        self.con, self.symbol = con, symbol
        rows = con.execute("SELECT date, spot FROM daily WHERE symbol=? ORDER BY date", (symbol,)).fetchall()
        self.dates = [r["date"] for r in rows]
        self.spots = {r["date"]: r["spot"] for r in rows}
        self._chains = {}

    def chain(self, date):
        if date not in self._chains:
            self._chains = {date: load_day(self.con, self.symbol, date)}  # keep one day in memory
        return self._chains[date]

    def require_date(self, date):
        if date not in self.spots:
            raise MarketError(f"No {self.symbol} data for {date}.")

    def spot_asof(self, date):
        i = int(np.searchsorted(self.dates, date, side="right")) - 1
        if i < 0:
            raise MarketError(f"No {self.symbol} price on or before {date}.")
        return self.spots[self.dates[i]]

    def mark(self, leg, date):
        """Mark one leg: price, bid, ask, iv, Greeks and where the price came from."""
        spot = self.spot_asof(date)
        flat = {"bid": None, "ask": None, "iv": None, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "delta": 0.0}
        if leg["type"] == "S":
            return {**flat, "price": spot, "delta": 1.0, "source": "spot"}
        is_call = leg["type"] == "C"
        if date >= leg["expiry"]:
            settle = float(pricing.intrinsic(self.spot_asof(leg["expiry"]), leg["strike"], is_call))
            return {**flat, "price": settle, "source": "settled"}
        key = (self.symbol, leg["expiry"], leg["strike"], leg["type"], date)
        where = "FROM quotes WHERE symbol=? AND expiry=? AND strike=? AND type=? AND "
        row = self.con.execute(f"SELECT * {where} date=?", key).fetchone()
        if row:
            return {**{g: row[g] or 0.0 for g in GREEKS}, "price": row["mid"], "bid": row["bid"],
                    "ask": row["ask"], "iv": row["iv"], "source": "quote"}
        # The contract was not quoted that day: reprice with its last known IV.
        last = self.con.execute(f"SELECT iv, r, q {where} date<? AND iv IS NOT NULL ORDER BY date DESC LIMIT 1",
                                key).fetchone()
        if not last:
            return {**flat, "price": float(pricing.intrinsic(spot, leg["strike"], is_call)), "source": "intrinsic"}
        args = (spot, leg["strike"], days_between(date, leg["expiry"]) / 365, last["r"], last["q"], last["iv"], is_call)
        return {**flat, "price": float(pricing.price(*args)), "iv": last["iv"],
                **{g: float(v) for g, v in pricing.greeks(*args).items()}, "source": "model"}


def payoff(market, date, legs):
    """P&L of a set of legs today and at the first expiry, with max profit/loss and breakevens.

    Each leg needs an entry `price`. Later-dated legs are valued with their current IV.
    """
    market.require_date(date)
    spot = market.spots[date]
    expiries = [l["expiry"] for l in legs if l["type"] != "S"]
    front = min(expiries) if expiries else date
    marks = [market.mark(l, date) for l in legs]
    carry = {}
    for l in legs:
        if l["type"] != "S":
            row = market.con.execute("SELECT r, q FROM quotes WHERE symbol=? AND expiry=? AND strike=? AND type=? "
                                     "AND date=?", (market.symbol, l["expiry"], l["strike"], l["type"], date)).fetchone()
            carry[id(l)] = (row["r"], row["q"]) if row else (0.0, 0.0)

    def value(s, when):
        total = np.zeros_like(s)
        for l, m in zip(legs, marks):
            if l["type"] == "S":
                v = s
            else:
                r, q = carry[id(l)]
                v = pricing.price(s, l["strike"], days_between(when, l["expiry"]) / 365, r, q, m["iv"] or 0.0,
                                  l["type"] == "C")
            total = total + l["qty"] * MULTIPLIER * (v - l["price"])
        return total

    strikes = [l["strike"] for l in legs if l["type"] != "S"]
    lo, hi = min([spot * 0.85, *(k * 0.95 for k in strikes)]), max([spot * 1.15, *(k * 1.05 for k in strikes)])
    grid = np.unique(np.concatenate([np.linspace(lo, hi, 161), strikes, [spot]]))
    # Extremes: beyond every strike the expiry P&L is linear, with slope = net calls + shares.
    top = max([spot, *strikes]) * 5
    wide = np.unique(np.concatenate([[1e-6], np.linspace(top / 2000, top, 2000), strikes, [spot]]))
    pnl = value(wide, front)
    slope = sum(l["qty"] for l in legs if l["type"] != "P")
    cross = np.nonzero(np.sign(pnl[:-1]) * np.sign(pnl[1:]) < 0)[0]
    breakevens = [float(wide[i] - pnl[i] * (wide[i + 1] - wide[i]) / (pnl[i + 1] - pnl[i])) for i in cross]
    return {
        "spot": spot, "front_expiry": front, "approximate": len(set(expiries)) > 1,
        "x": grid.tolist(), "expiry": value(grid, front).tolist(), "today": value(grid, date).tolist(),
        "max_profit": None if slope > 0 else float(pnl.max()),
        "max_loss": None if slope < 0 else float(pnl.min()),
        "breakevens": breakevens,
        "cost": float(sum(l["qty"] * l["price"] * MULTIPLIER for l in legs)),
        "greeks": {g: float(sum(l["qty"] * MULTIPLIER * m[g] for l, m in zip(legs, marks))) for g in GREEKS},
    }
