"""Prices for individual legs at a given date or intraday moment, shared by positions and backtests.

A leg is a dict: type ("C", "P" or "S" for 100 shares), qty (signed), and for options
expiry and strike.
"""
from datetime import date as Date, datetime as DateTime

import numpy as np

from . import intraday, pricing
from .analytics import load_day, order

GREEKS = ("delta", "gamma", "theta", "vega")


class MarketError(ValueError):
    """A request the data cannot satisfy; the message is meant for the user."""


def days_between(a, b):
    return (Date.fromisoformat(b[:10]) - Date.fromisoformat(a[:10])).days


def years_between(a, b):
    """Year fraction between two moments; never negative."""
    span = DateTime.fromisoformat(order(b)) - DateTime.fromisoformat(order(a))
    return max(span.total_seconds(), 0) / (365 * 86400)


def expired(leg, moment):
    return leg["type"] != "S" and order(leg["expiry"]) <= order(moment)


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
        moments = con.execute("SELECT moment, spot FROM intraday WHERE symbol=? ORDER BY moment", (symbol,)).fetchall()
        self.spots.update((r["moment"], r["spot"]) for r in moments)
        self.moments = sorted(self.spots, key=order)  # intraday snapshots and closes together
        self._order = [order(m) for m in self.moments]
        self._chains = {}

    def chain(self, date):
        if date not in self._chains:
            self._chains = {date: (load_day if len(date) == 10 else intraday.load)(self.con, self.symbol, date)}
        return self._chains[date]

    def require_date(self, date):
        if date not in self.spots:
            raise MarketError(f"No {self.symbol} data for {date}.")

    def spot_asof(self, date):
        i = int(np.searchsorted(self._order, order(date), side="right")) - 1
        if i < 0:
            raise MarketError(f"No {self.symbol} price on or before {date}.")
        return self.spots[self.moments[i]]

    def iv30(self, date):
        table, column = ("daily", "date") if len(date) == 10 else ("intraday", "moment")
        row = self.con.execute(f"SELECT iv30 FROM {table} WHERE symbol=? AND {column}=?", (self.symbol, date)).fetchone()
        return row["iv30"] if row else None

    def _quote(self, leg, date):
        if len(date) == 10:
            return self.con.execute("SELECT * FROM quotes WHERE symbol=? AND expiry=? AND strike=? AND type=? AND date=?",
                                    (self.symbol, leg["expiry"], leg["strike"], leg["type"], date)).fetchone()
        df = self.chain(date)
        at = np.flatnonzero((df["strike"].to_numpy() == leg["strike"]) & (df["type"].to_numpy() == leg["type"])
                            & (df["expiry"].to_numpy() == leg["expiry"]))
        if not len(at):
            return None
        return {k: None if isinstance(v, float) and np.isnan(v) else v for k, v in df.iloc[at[0]].items()}

    def mark(self, leg, date):
        """Mark one leg: price, bid, ask, iv, Greeks and where the price came from."""
        spot = self.spot_asof(date)
        flat = {"bid": None, "ask": None, "iv": None, "gamma": 0.0, "theta": 0.0, "vega": 0.0, "delta": 0.0,
                "r": 0.0, "q": 0.0}
        if leg["type"] == "S":
            return {**flat, "price": spot, "delta": 1.0, "source": "spot"}
        is_call = leg["type"] == "C"
        if expired(leg, date):
            settle = float(pricing.intrinsic(self.spot_asof(leg["expiry"]), leg["strike"], is_call))
            return {**flat, "price": settle, "source": "settled"}
        row = self._quote(leg, date)
        if row:
            return {**{g: row[g] or 0.0 for g in (*GREEKS, "r", "q")}, "price": row["mid"], "bid": row["bid"],
                    "ask": row["ask"], "iv": row["iv"], "source": "quote"}
        # The contract was not quoted then: reprice with its IV at the last close that has one.
        last = self.con.execute(
            "SELECT iv, r, q FROM quotes WHERE symbol=? AND expiry=? AND strike=? AND type=? AND date<? "
            "AND iv IS NOT NULL ORDER BY date DESC LIMIT 1",
            (self.symbol, leg["expiry"], leg["strike"], leg["type"], date[:10])).fetchone()
        if not last:
            return {**flat, "price": float(pricing.intrinsic(spot, leg["strike"], is_call)), "source": "intrinsic"}
        args = (spot, leg["strike"], years_between(date, leg["expiry"]), last["r"], last["q"], last["iv"], is_call)
        return {**flat, "price": float(pricing.price(*args)), "iv": last["iv"], "r": last["r"], "q": last["q"],
                **{g: float(v) for g, v in pricing.greeks(*args).items()}, "source": "model"}
