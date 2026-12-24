"""Intraday snapshots: whole chains at fixed times of day, kept beside the end-of-day history.

A moment is "YYYY-MM-DD HH:MM" in New York time; a plain "YYYY-MM-DD" is that day's close. Each snapshot
is one compressed row, because separate rows per contract would take dozens of times more space.
"""
import io

import numpy as np
import pandas as pd

from . import analytics, pricing

GREEKS = ["delta", "gamma", "theta", "vega"]


def save(con, symbol, moment, quotes, spot=None, rate=0.04, max_dte=0):
    """Store one chain (expiry, strike, type, bid, ask). Returns (contracts, spot was inferred), or None if unusable.

    A stored snapshot is only replaced by one that reaches at least as far out.
    """
    q = quotes[(quotes["ask"] > 0) & (quotes["bid"] >= 0) & (quotes["ask"] >= quotes["bid"]) & (quotes["strike"] > 0)]
    q = q[q["type"].isin(["C", "P"])].drop_duplicates(["expiry", "strike", "type"], keep="last")
    df = analytics.with_time(q.sort_values(["expiry", "strike", "type"]).reset_index(drop=True), moment)
    df = df[df["t"] > 0].reset_index(drop=True)
    if df.empty:
        return None
    df["mid"], df["provider_iv"] = (df["bid"] + df["ask"]) / 2, np.nan
    inferred = not (spot and spot > 0)
    if inferred:
        spot = analytics.infer_spot(df, rate)
        if spot is None:
            return None
    df = analytics.solve(df, spot, rate)
    df["oi"] = _open_interest(con, symbol, moment, df)
    gex = analytics.gamma_exposure(df, spot)
    names, index = np.unique(df["expiry"].to_numpy(dtype=str), return_inverse=True)
    buf = io.BytesIO()
    np.savez_compressed(buf, names=names, expiry=index.astype(np.uint16), strike=df["strike"].to_numpy(float),
                        is_call=df["is_call"].to_numpy(bool), bid=df["bid"].to_numpy(float),
                        ask=df["ask"].to_numpy(float), iv=df["iv"].to_numpy(np.float32),
                        q=df.groupby("expiry", sort=True)["q"].first().to_numpy(float))
    con.execute(
        "INSERT INTO intraday VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (symbol, moment) DO UPDATE SET "
        "spot=excluded.spot, iv30=excluded.iv30, skew25=excluded.skew25, net_gex=excluded.net_gex, flip=excluded.flip, "
        "call_wall=excluded.call_wall, put_wall=excluded.put_wall, rate=excluded.rate, max_dte=excluded.max_dte, "
        "contracts=excluded.contracts, data=excluded.data WHERE excluded.max_dte >= intraday.max_dte",
        (symbol, moment, float(spot), analytics.constant_maturity_iv(df, spot), analytics.skew25(df), gex["net_gex"],
         gex["flip"], gex["call_wall"], gex["put_wall"], rate, max_dte, len(df), buf.getvalue()))
    return len(df), inferred


def _open_interest(con, symbol, moment, df):
    """That day's open interest, which is published before the market opens."""
    rows = con.execute("SELECT expiry, strike, type, oi FROM quotes INDEXED BY quotes_by_date "
                       "WHERE symbol=? AND date=?", (symbol, moment[:10]))
    oi = {(r["expiry"], r["strike"], r["type"]): r["oi"] for r in rows}
    return np.array([oi.get(k) for k in zip(df["expiry"], df["strike"], df["type"])], dtype=float)


def load(con, symbol, moment):
    """The chain at a moment, with the same columns as analytics.load_day."""
    row = con.execute("SELECT spot, rate, data FROM intraday WHERE symbol=? AND moment=?", (symbol, moment)).fetchone()
    if row is None:
        return analytics.load_day(con, symbol, moment)  # empty, with the right columns
    with np.load(io.BytesIO(row["data"]), allow_pickle=False) as z:
        a = {k: z[k] for k in z.files}
    df = pd.DataFrame({
        "symbol": symbol, "expiry": a["names"][a["expiry"]].astype(object), "strike": a["strike"],
        "type": np.where(a["is_call"], "C", "P"), "date": moment, "bid": a["bid"], "ask": a["ask"],
        "mid": (a["bid"] + a["ask"]) / 2, "volume": np.nan, "provider_iv": np.nan, "iv": a["iv"].astype(float),
        "iv_source": np.where(np.isnan(a["iv"]), None, "solved"), "r": row["rate"], "q": a["q"][a["expiry"]]})
    df["oi"] = _open_interest(con, symbol, moment, df)
    df = analytics.with_time(df, moment)
    values = pricing.greeks(row["spot"], *(df[c].to_numpy() for c in ("strike", "t", "r", "q", "iv", "is_call")))
    return df.assign(**{g: values[g] for g in GREEKS})
