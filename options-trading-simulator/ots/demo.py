"""Synthetic option chains so the app can be explored without provider data."""
import io

import numpy as np
import pandas as pd

from . import pricing

SYMBOL = "DEMO"


def generate(days=380, end="2026-06-30", seed=7):
    """Random-walk underlying with mean-reverting volatility and a skewed smile. Not market data."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(end=end, periods=days)
    spot, vol, r, q = 500.0, 0.17, 0.04, 0.012
    frames = []
    for d in dates:
        z, w = rng.standard_normal(2)
        shock = -0.7 * z + np.sqrt(1 - 0.49) * w
        spot *= np.exp(0.0003 - 0.5 * vol**2 / 252 + vol / np.sqrt(252) * z)
        vol = float(np.clip(vol + 0.05 * (0.17 - vol) + 0.011 * shock, 0.09, 0.5))
        fridays = pd.date_range(d + pd.Timedelta(days=1), periods=10, freq="W-FRI")
        monthly = [m for m in pd.date_range(d, periods=6, freq="WOM-3FRI") if m > d]
        expiries = pd.DatetimeIndex(sorted(set(fridays[:7]) | set(monthly)))
        strikes = np.arange(np.ceil(spot * 0.82 / 5) * 5, spot * 1.18, 5.0)
        e, k, c = (a.ravel() for a in np.meshgrid(np.arange(len(expiries)), strikes, [True, False], indexing="ij"))
        t = (expiries[e] - d).days.to_numpy() / 365.0
        m = np.log(k / spot) / np.sqrt(t + 0.05)
        term = 0.18 + (vol + 0.015 - 0.18) * np.exp(-1.5 * t)
        iv = np.clip(term * (1 - 0.55 * m + 1.1 * m * m), 0.05, 2.0)
        fair = pricing.price(spot, k, t, r, q, iv, c)
        half = np.maximum(0.01, 0.01 * fair + 0.01)
        bid, ask = np.maximum(np.round(fair - half, 2), 0), np.round(fair + half, 2)
        # Open interest: puts cluster below spot, calls above, with extra at round strikes.
        centre = np.where(c, spot * 1.03, spot * 0.96)
        oi = 9000 * np.exp(-0.5 * ((k - centre) / (0.05 * spot)) ** 2) * np.exp(-2.5 * t)
        oi *= np.where(k % 25 == 0, 2.5, 1.0) * rng.lognormal(0, 0.25, len(k))
        frames.append(pd.DataFrame({
            "underlying_symbol": SYMBOL, "quote_date": d.strftime("%Y-%m-%d"), "underlying_price": round(spot, 2),
            "expiration": expiries[e].strftime("%Y-%m-%d"), "strike": k, "option_type": np.where(c, "C", "P"),
            "bid": bid, "ask": ask, "volume": (oi * rng.uniform(0.02, 0.4, len(k))).round(),
            "open_interest": oi.round()}))
    return pd.concat(frames, ignore_index=True)


def load(con):
    from .importer import import_file
    buf = io.StringIO()
    generate().to_csv(buf, index=False)
    buf.seek(0)
    return import_file(con, buf)
