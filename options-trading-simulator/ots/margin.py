"""Estimated margin: the account equity a position ties up under two common US rule sets.

regt      - strategy-based (Regulation T style): uncovered shorts by formula, spreads by their largest loss.
portfolio - risk-based: the largest loss if the price moves across a set range today with IV unchanged.
Both are opening requirements in dollars of account equity, so a long option costs its full value and a credit
spread its width less the credit. Brokers may ask for more.
"""
import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from . import pricing
from .analytics import MULTIPLIER
from .market import MarketError, expired, years_between

BROAD = {"SPX", "SPXW", "XSP", "NDX", "NDXP", "DJX", "RUT", "RUTW"}
SMALL_CAP = {"RUT", "RUTW", "IWM"}
LARGE_CAP = (BROAD - SMALL_CAP) | {"SPY", "QQQ", "DIA"}
STOCK = 0.5             # opening requirement on shares, long or short
FLOOR = 0.10            # least requirement on an uncovered short
PER_CONTRACT = 37.5     # least portfolio margin per option contract


def default_rate(symbol):
    """Share of the underlying's value required for an uncovered short option."""
    return 0.15 if symbol in BROAD else 0.20


def stress_range(symbol):
    """Price moves tested for portfolio margin. VIX follows its futures, so its spot price cannot be stressed."""
    if symbol in ("VIX", "VIXW"):
        return None
    return (-0.08, 0.06) if symbol in LARGE_CAP else (-0.10, 0.10) if symbol in SMALL_CAP else (-0.15, 0.15)


def _intrinsic(leg, price):
    return max(price - leg["strike"], 0.0) if leg["type"] == "C" else max(leg["strike"] - price, 0.0)


def regt(legs, spot, prices, rate):
    """Strategy-based requirement for merged `legs` worth `prices` each.

    Finds the cheapest permitted way to split the shorts into uncovered ones, ones covered by shares, and ones in
    spreads. A spread's long options must expire with or after its shorts; it costs its largest loss at expiry.
    Of uncovered calls and puts only the side with the larger requirement counts, as only one can go wrong.
    """
    shares = sum(l["qty"] for l in legs if l["type"] == "S")
    value = sum(l["qty"] * p for l, p in zip(legs, prices) if l["type"] != "S")
    base = value + STOCK * abs(shares) * spot
    shorts = [(l, p) for l, p in zip(legs, prices) if l["type"] != "S" and l["qty"] < 0]
    longs = [l for l in legs if l["type"] != "S" and l["qty"] > 0]
    if not shorts:
        return max(base, 0.0) * MULTIPLIER
    groups = sorted({l["expiry"] for l, _ in shorts})
    pairs = [(j, g) for j, l in enumerate(longs) for g in groups if l["expiry"] >= g]
    n, m = len(shorts), len(pairs)
    # Variables: uncovered and share-covered count of each short, longs given to each expiry, loss per expiry, uncovered.
    size = 2 * n + m + len(groups) + 1
    cost, upper = np.zeros(size), np.full(size, np.inf)
    rows, least = [], []

    def need(row, amount):
        rows.append(row)
        least.append(amount)

    sides = {"C": np.zeros(size), "P": np.zeros(size)}
    cover = np.zeros(size)
    for i, (l, p) in enumerate(shorts):
        k, call, count = l["strike"], l["type"] == "C", -l["qty"]
        away = max(k - spot if call else spot - k, 0.0)
        sides[l["type"]][i] = -max(rate * spot - away, FLOOR * (spot if call else k))
        cost[i], upper[i] = p, count
        cost[n + i] = STOCK * max(spot - k, 0.0) if call else max(k - spot, 0.0)
        covered = shares > 0 if call else shares < 0
        upper[n + i], cover[n + i] = count if covered else 0, -1
        both = np.zeros(size)
        both[[i, n + i]] = -1
        need(both, -count)
    need(cover, -abs(shares))
    for side in sides.values():
        side[-1] = 1
        need(side, 0)
    cost[2 * n + m:] = 1
    for j, l in enumerate(longs):
        row = np.zeros(size)
        row[[2 * n + v for v, (a, _) in enumerate(pairs) if a == j]] = -1
        need(row, -l["qty"])
    for at, g in enumerate(groups):
        mine = [(i, l) for i, (l, _) in enumerate(shorts) if l["expiry"] == g]
        given = [(2 * n + v, longs[j]) for v, (j, e) in enumerate(pairs) if e == g]
        for price in {0.0, *(l["strike"] for _, l in mine + given)}:
            row, total = np.zeros(size), 0.0
            row[2 * n + m + at] = 1
            for v, l in given:
                row[v] = _intrinsic(l, price)
            for i, l in mine:
                row[[i, n + i]] = _intrinsic(l, price)
                total -= l["qty"] * _intrinsic(l, price)
            need(row, total)
        # Above every strike a short call still needs a long call beside it.
        row = np.zeros(size)
        row[[v for v, l in given if l["type"] == "C"]] = 1
        calls = [(i, l) for i, l in mine if l["type"] == "C"]
        for i, _ in calls:
            row[[i, n + i]] = 1
        need(row, -sum(l["qty"] for _, l in calls))
    whole = np.r_[np.ones(2 * n + m), np.zeros(len(groups) + 1)]
    limits = {"constraints": LinearConstraint(np.array(rows), np.array(least, float), np.inf), "bounds": Bounds(0, upper)}
    found = milp(cost, **limits)
    # Whole contracts almost always come out by themselves; only insist on them when they do not.
    if found.success and np.abs(found.x - found.x.round())[whole > 0].max() > 1e-6:
        found = milp(cost, integrality=whole, **limits)
    if not found.success:
        raise MarketError("The margin of this position could not be worked out.")
    return max(base + found.fun, 0.0) * MULTIPLIER


def portfolio(legs, spot, marks, date, span):
    """Risk-based requirement, or None where no price range applies."""
    if span is None:
        return None
    prices = spot * (1 + np.array([0.0, *np.linspace(*span, 10)]))
    total, contracts = np.zeros_like(prices), 0
    for l, m in zip(legs, marks):
        if l["type"] == "S":
            total += l["qty"] * MULTIPLIER * prices
            continue
        contracts += abs(l["qty"])
        total += l["qty"] * MULTIPLIER * pricing.price(prices, l["strike"], years_between(date, l["expiry"]), m["r"],
                                                       m["q"], m["iv"] or 0.0, l["type"] == "C")
    return max(float(total[0] - total.min()), PER_CONTRACT * contracts)


def position(market, date, legs, rate=None, marks=None):
    """Both requirements for merged `legs` at `date`."""
    marks = marks or [market.mark(l, date) for l in legs]
    live = [(l, m) for l, m in zip(legs, marks) if not expired(l, date)]
    legs, marks = [l for l, _ in live], [m for _, m in live]
    spot = market.spot_asof(date)
    if not legs:
        return {"regt": 0.0, "portfolio": 0.0}
    return {"regt": regt(legs, spot, [m["price"] for m in marks], rate or default_rate(market.symbol)),
            "portfolio": portfolio(legs, spot, marks, date, stress_range(market.symbol))}
