"""Average true range: how far the price really moves, as a yardstick for strikes and implied volatility."""
import datetime as dt

import numpy as np
import pandas as pd
from scipy.special import ndtr

from .market import MarketError, years_between

DAYS = 45
# A price that wanders at random covers a high-low range of about 1.6 daily standard deviations.
RANGE_PER_SD = np.sqrt(8 / np.pi)


def load(con, symbol, date=None):
    """Daily bars known at `date`. During a day, that means up to the day before."""
    sql, params = "SELECT date, open, high, low, close FROM bars WHERE symbol=?", [symbol]
    if date:
        sql += " AND date<=?" if len(date) == 10 else " AND date<?"
        params.append(date[:10])
    df = pd.read_sql_query(sql + " ORDER BY date", con, params=params)
    before = df["close"].shift()
    df["tr"] = np.maximum(df["high"], before.fillna(df["high"])) - np.minimum(df["low"], before.fillna(df["low"]))
    return df


def atr(con, symbol, date, days=DAYS):
    """Simple average of the last `days` true ranges, or None without enough history."""
    tr = load(con, symbol, date)["tr"].tail(days)
    return float(tr.mean()) if len(tr) == days else None


def save(con, symbol, bars):
    """Store (date, open, high, low, close) rows, skipping any that are not usable."""
    good = [(symbol, *b) for b in bars if all(v and v > 0 for v in b[2:]) and b[2] >= b[3]]
    con.executemany("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?)", good)
    con.commit()
    return len(good)


def beyond(df, days, horizon, multiples):
    """How often the price ended, or traded, at least k ATRs away `horizon` sessions later.

    Every start is measured with the ATR known on that day. Returns {k: (ended, touched)}, negative k for
    falls, and the number of starts. The starts overlap, so they are far from independent.
    """
    a, c = df["tr"].rolling(days).mean().to_numpy(), df["close"].to_numpy(float)
    n = len(df) - horizon
    start = np.arange(max(n, 0))
    start = start[~np.isnan(a[:max(n, 0)])]
    if not len(start) or horizon < 1:
        return {}, 0
    end = (c[start + horizon] - c[start]) / a[start]
    ahead = start[:, None] + np.arange(1, horizon + 1)
    up = (df["high"].to_numpy(float)[ahead].max(axis=1) - c[start]) / a[start]
    down = (df["low"].to_numpy(float)[ahead].min(axis=1) - c[start]) / a[start]
    return {k: (float(np.mean(end >= k if k > 0 else end <= k)), float(np.mean(up >= k if k > 0 else down <= k)))
            for k in multiples}, len(start)


def sessions(start, expiry):
    """Weekdays after `start` up to and including `expiry`."""
    a, b = (dt.date.fromisoformat(d[:10]) + dt.timedelta(days=1) for d in (start, expiry))
    return int(np.busday_count(a, b))


def analyze(market, date, days=DAYS, expiry=None):
    market.require_date(date)
    con, symbol, spot = market.con, market.symbol, market.spots[date]
    df = load(con, symbol, date)
    if len(df) < days:
        return {"bars": len(df), "atr": None}
    value = float(df["tr"].tail(days).mean())
    mean_tr, middle = df["tr"].rolling(days).mean(), df["close"].rolling(days).mean()
    share = (mean_tr / df["close"]).dropna().tail(252)
    # The range already covers a whole session, gaps included, so it converts straight to a volatility.
    vol = value / spot / RANGE_PER_SD * np.sqrt(252)
    chain = market.chain(date)
    chain = chain[(chain["t"] > 0) & chain["mid"].notna()]
    expiries = chain[["expiry", "dte"]].drop_duplicates().to_dict("records")
    if expiries and expiry not in [e["expiry"] for e in expiries]:
        expiry = min(expiries, key=lambda e: abs(e["dte"] - days))["expiry"]
    out = {
        "bars": len(df), "spot": spot, "atr": value, "days": days, "atr_pct": value / spot,
        "atr14": float(df["tr"].tail(14).mean()) if len(df) >= 14 else None,
        "rank": float((share.iloc[:-1] < share.iloc[-1]).mean() * 100) if len(share) >= 60 else None,
        "last_range": float(df["tr"].iloc[-1]), "last_date": df["date"].iloc[-1],
        "vol": float(vol), "iv30": market.iv30(date), "expiries": expiries, "expiry": expiry if expiries else None,
        "channel": [[d, c, *(None if np.isnan(m) else m + k * a for k in (0, 2, -2))] for d, c, m, a in zip(
            df["date"], df["close"], middle, mean_tr)][-252:],
        "levels": [], "horizon": None, "samples": 0}
    if not expiries:
        return out
    horizon = max(sessions(date, expiry), 0)
    # Levels worth looking at reach about two and a half standard deviations at this expiry.
    top = int(np.clip(np.ceil(2.5 * np.sqrt(max(horizon, 1)) / RANGE_PER_SD), 3, 12))
    multiples = [k for k in range(-top, top + 1) if k]
    past, samples = beyond(df, days, horizon, multiples)
    side = chain[chain["expiry"] == expiry]
    t = years_between(date, expiry)
    for k in multiples:
        price = spot + k * value
        if price <= 0:
            continue
        s = side[side["type"] == ("C" if k > 0 else "P")]
        level = {"k": k, "price": price, "pct": price / spot - 1, "type": "C" if k > 0 else "P", "strike": None,
                 "ended": past[k][0] if past else None, "touched": past[k][1] if past else None}
        near = s.loc[(s["strike"] - price).abs().idxmin()] if len(s) else None
        if near is not None and abs(near["strike"] - price) <= value / 2:
            level.update(strike=float(near["strike"]), bid=near["bid"], ask=near["ask"], mid=near["mid"],
                         delta=near["delta"], iv=near["iv"])
            if near["iv"] > 0:
                sd = near["iv"] * np.sqrt(t)
                d2 = (np.log(spot / price) + (near["r"] - near["q"]) * t) / sd - sd / 2
                level["implied"] = float(ndtr(d2 if k > 0 else -d2))
        out["levels"].append(level)
    return {**out, "horizon": horizon, "samples": samples}


def require_atr(con, symbol, date, days=DAYS):
    value = atr(con, symbol, date, days)
    if value is None:
        raise MarketError(f"ATR needs {days} days of price history. Load it on the ATR tab.")
    return value
