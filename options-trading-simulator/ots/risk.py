"""Risk graph of a trade plus any legs being tried out, under date and volatility scenarios."""
from datetime import date as Date, timedelta

import numpy as np
from scipy.special import ndtr

from . import margin, pricing
from .analytics import MULTIPLIER
from .market import GREEKS, days_between, expired, years_between
from .portfolio import merge, option_contracts

SLICES = (-10, -5, -3, -2, -1, 0, 1, 2, 3, 5, 10)


def _inputs(market, leg, date):
    """(iv, r, q) used to reprice a leg. A contract without its own IV borrows the nearest strike's."""
    df, mark = market.chain(date), market.mark(leg, date)
    df = df[(df["expiry"] == leg["expiry"]) & df["iv"].notna()]
    if df.empty:
        return mark["iv"] or 0.0, 0.0, 0.0
    gap = (df["strike"] - leg["strike"]).abs() + 1e-6 * (df["type"] != leg["type"])  # same type wins a tie
    row = df.loc[gap.idxmin()]
    return mark["iv"] or row["iv"], row["r"], row["q"]


def analyze(market, date, held, pending, realized=0.0, fees=0.0, commission=0.0, days=0, iv_shift=0.0, width=0.12,
            margin_rate=None):
    """P&L curves today, in the scenario (`days` later, IV moved by `iv_shift`) and at the first expiry.

    held and pending are legs with an entry `price`. IVs stay with their strikes as the price moves.
    """
    market.require_date(date)
    spot = market.spots[date]
    both = [*held, *pending]
    # Everything already paid or received; what is left is the value of the net position.
    base = realized - fees - commission * option_contracts(pending)
    base -= sum(l["qty"] * MULTIPLIER * l["price"] for l in both)
    legs = merge(both)
    options = [l for l in legs if l["type"] != "S"]
    front = min((l["expiry"] for l in options), default=date[:10])
    span = days_between(date, front)
    days = max(0, min(int(days), span))
    # Keep the time of day, except that the last day is the front expiry's close.
    when = date if not days else front if days == span else (
        (Date.fromisoformat(date[:10]) + timedelta(days=days)).isoformat() + date[10:])
    inputs = [None if l["type"] == "S" else _inputs(market, l, date) for l in legs]

    def curve(s, on, shift, greeks=False):
        total = np.full_like(s, base)
        sums = {g: np.zeros_like(s) for g in GREEKS}
        for l, i in zip(legs, inputs):
            n = l["qty"] * MULTIPLIER
            if i is None:
                total += n * s
                sums["delta"] += n
                continue
            args = (s, l["strike"], years_between(on, l["expiry"]), i[1], i[2],
                    max(i[0] + shift, 0.01) if i[0] else 0.0, l["type"] == "C")
            total += n * pricing.price(*args)
            if greeks:
                for g, v in pricing.greeks(*args).items():
                    sums[g] += n * np.nan_to_num(v)
        return (total, sums) if greeks else total

    strikes = [l["strike"] for l in options]
    lo = min([spot * (1 - width), *(k * 0.98 for k in strikes)])
    hi = max([spot * (1 + width), *(k * 1.02 for k in strikes)])
    x = np.unique(np.concatenate([np.linspace(lo, hi, 181), strikes, [spot]]))
    scenario, along = curve(x, when, iv_shift, greeks=True)
    now, greeks_now = curve(np.array([spot]), date, 0.0, greeks=True)

    # Beyond every strike the expiry P&L is linear, with slope = net calls + shares.
    top = max([spot, *strikes]) * 3
    wide = np.unique(np.concatenate([[1e-6], np.linspace(top / 3000, top, 3000), strikes, [spot]]))
    end = curve(wide, front, iv_shift)
    slope = sum(l["qty"] for l in legs if l["type"] != "P")
    cross = np.nonzero(np.sign(end[:-1]) * np.sign(end[1:]) < 0)[0]
    sd = (market.iv30(date) or 0) * np.sqrt(years_between(date, front) if options else 0)
    prob = None
    if sd > 0 and legs:
        cdf = ndtr((np.log(wide / spot) + sd * sd / 2) / sd)
        prob = float((np.diff(cdf) * ((end[:-1] + end[1:]) / 2 > 0)).sum())

    def needed(price):
        """Strategy margin if the scenario date arrives with the underlying at `price`."""
        live, prices = [l for l in legs if not expired(l, when)], []
        for l, i in zip(legs, inputs):
            if not expired(l, when):
                prices.append(price if i is None else float(pricing.price(
                    price, l["strike"], years_between(when, l["expiry"]), i[1], i[2],
                    max(i[0] + iv_shift, 0.01) if i[0] else 0.0, l["type"] == "C")))
        return margin.regt(live, price, prices, margin_rate or margin.default_rate(market.symbol))

    at = np.array([spot * (1 + p / 100) for p in SLICES])
    slice_pnl, slice_greeks = curve(at, when, iv_shift, greeks=True)
    slice_now, slice_end = curve(at, date, 0.0), curve(at, front, iv_shift)
    return {
        "spot": spot, "front": front, "span": span, "when": when, "x": x.tolist(),
        "today": curve(x, date, 0.0).tolist(), "scenario": scenario.tolist(), "expiry": curve(x, front, iv_shift).tolist(),
        "along": {g: v.tolist() for g, v in along.items()},
        "pnl": float(now[0]), "greeks": {g: float(v[0]) for g, v in greeks_now.items()},
        "max_profit": None if slope > 0 else float(end.max()), "max_loss": None if slope < 0 else float(end.min()),
        "approximate": len({l["expiry"] for l in options}) > 1,
        "breakevens": [float(wide[i] - end[i] * (wide[i + 1] - wide[i]) / (end[i + 1] - end[i])) for i in cross],
        "move": float(spot * sd) or None, "prob": prob,
        "slices": [{"pct": p, "price": float(at[i]), "today": float(slice_now[i]), "scenario": float(slice_pnl[i]),
                    "expiry": float(slice_end[i]), "margin": needed(float(at[i])),
                    **{g: float(slice_greeks[g][i]) for g in GREEKS}}
                   for i, p in enumerate(SLICES)],
    }
