"""Per-day analytics: implied forwards, IV, Greeks, term structure and gamma exposure."""
import numpy as np
import pandas as pd

from . import pricing

MULTIPLIER = 100


def order(moment):
    """Sort key for moments: a plain date is that day's 16:00 close."""
    return moment if len(moment) > 10 else moment + " 16:00"


def with_time(df, moment):
    """Add t (years to 16:00 on the expiry date), dte (calendar days) and is_call."""
    expiry = pd.to_datetime(df["expiry"])
    df["t"] = (expiry + pd.Timedelta(hours=16) - pd.Timestamp(order(moment))) / pd.Timedelta(days=365)
    df["dte"] = (expiry - pd.Timestamp(moment[:10])).dt.days.astype(int)
    df["is_call"] = df["type"] == "C"
    return df


def load_day(con, symbol, date):
    df = pd.read_sql_query("SELECT * FROM quotes INDEXED BY quotes_by_date WHERE symbol=? AND date=? "
                           "ORDER BY expiry, strike, type", con, params=(symbol, date))
    numeric = ["bid", "ask", "mid", "volume", "oi", "provider_iv", "iv", "r", "q",
               "delta", "gamma", "theta", "vega"]
    df[numeric] = df[numeric].astype(float)
    if len(df):
        df = with_time(df, date)
    return df


def by_expiry(df):
    """Yield (expiry, {column: array}) for each unexpired expiry. Plain arrays: this runs for every day imported."""
    live = df[df["t"] > 0].sort_values(["expiry", "strike"], kind="stable")
    cols = {c: live[c].to_numpy() for c in ("strike", "is_call", "bid", "mid", "t", "dte", "iv", "r", "q") if c in live}
    names, starts = np.unique(live["expiry"].to_numpy(dtype=str), return_index=True)
    for name, a, b in zip(names, starts, [*starts[1:], len(live)]):
        yield str(name), {c: v[a:b] for c, v in cols.items()}


def implied_forward(g, r, spot=None):
    """Forward from put-call parity on the strikes nearest the money, or None."""
    call = g["is_call"].astype(bool)
    strikes, i, j = np.intersect1d(g["strike"][call], g["strike"][~call], return_indices=True)
    diff = g["mid"][call][i] - g["mid"][~call][j]
    ok = ~np.isnan(diff)
    strikes, diff = strikes[ok], diff[ok]
    if not len(strikes):
        return None
    near = np.argsort(np.abs(strikes - spot) if spot else np.abs(diff), kind="stable")[:5]
    return float(np.median(strikes[near] + np.exp(r * g["t"][0]) * diff[near]))


def infer_spot(df, r):
    """Approximate spot from the nearest unexpired expiry's parity forward (no dividend adjustment)."""
    for _, g in by_expiry(df):
        fwd = implied_forward(g, r)
        if fwd and fwd > 0:
            return fwd * float(np.exp(-r * g["t"][0]))
    return None


def solve(df, spot, rate):
    """Add r, q, IV and Greeks to a chain, solved from mid prices."""
    # Implied carry per expiry makes call and put IVs agree without a dividend forecast.
    carry = {}
    for expiry, g in by_expiry(df):
        fwd, t = implied_forward(g, rate, spot), float(g["t"][0])
        usable = fwd is not None and fwd > 0 and abs(np.log(fwd / spot)) < 0.03 + 0.15 * t
        carry[expiry] = rate - np.log(fwd / spot) / t if usable else 0.0
    df["r"] = rate
    df["q"] = df["expiry"].map(carry).fillna(0.0).astype(float)
    solved = pricing.implied_vol(df["mid"], spot, df["strike"], df["t"], df["r"], df["q"], df["is_call"])
    df["iv"] = np.where(np.isnan(solved) & (df["t"] > 0), df["provider_iv"], solved)
    df["iv_source"] = np.where(~np.isnan(solved), "solved", np.where(df["iv"].notna(), "provider", None))
    for name, values in pricing.greeks(spot, df["strike"].to_numpy(), df["t"].to_numpy(), rate,
                                       df["q"].to_numpy(), df["iv"].to_numpy(), df["is_call"].to_numpy()).items():
        df[name] = values
    return df


def compute_day(con, symbol, date, rate):
    """Recompute analytics for one symbol/date. Returns None if there is no usable spot."""
    df = load_day(con, symbol, date)
    if df.empty:
        return None
    row = con.execute("SELECT spot FROM underlying WHERE symbol=? AND date=?", (symbol, date)).fetchone()
    if row:
        spot = row["spot"]
    else:
        spot = infer_spot(df, rate)
        if spot is None:
            return None
        con.execute("INSERT INTO underlying VALUES (?,?,?,'parity')", (symbol, date, spot))

    df = solve(df, spot, rate)
    cols = ["iv", "iv_source", "r", "q", "delta", "gamma", "theta", "vega"]
    clean = df[cols + ["expiry", "strike", "type"]].astype(object).where(lambda d: d.notna(), None)
    con.executemany(
        f"UPDATE quotes SET {','.join(c + '=?' for c in cols)} "
        "WHERE symbol=? AND expiry=? AND strike=? AND type=? AND date=?",
        [(*v[:8], symbol, *v[8:], date) for v in clean.itertuples(index=False, name=None)])

    gex = gamma_exposure(df, spot)
    con.execute("INSERT OR REPLACE INTO daily VALUES (?,?,?,?,?,?,?,?,?)",
                (symbol, date, spot, constant_maturity_iv(df, spot), skew25(df),
                 gex["net_gex"], gex["flip"], gex["call_wall"], gex["put_wall"]))
    return spot


# ---- implied volatility -------------------------------------------------

def smiles(df, spot):
    """Per expiry: IV of out-of-the-money options (puts below the forward, calls above).

    Options with a zero bid are left out; their mid is mostly the minimum tick, not a price.
    """
    out = []
    for expiry, g in by_expiry(df):
        fwd = float(spot * np.exp((g["r"][0] - g["q"][0]) * g["t"][0]))
        keep = ~np.isnan(g["iv"]) & (g["bid"] != 0) & (g["is_call"].astype(bool) == (g["strike"] >= fwd))
        k, iv = g["strike"][keep], g["iv"][keep]
        if len(k) < 2:
            continue
        atm = float(np.interp(fwd, k, iv)) if k[0] <= fwd <= k[-1] else None
        out.append({"expiry": expiry, "dte": int(g["dte"][0]), "forward": fwd, "atm_iv": atm,
                    "strikes": k.tolist(), "ivs": iv.tolist()})
    return out


def constant_maturity_iv(df, spot, days=30):
    """ATM IV at a fixed maturity, interpolated in total variance and held flat outside the range."""
    pts = [(s["dte"], s["atm_iv"]) for s in smiles(df, spot) if s["atm_iv"] is not None]
    pts = [p for p in pts if p[0] >= 3] or pts
    if not pts:
        return None
    dte, iv = np.array(pts, dtype=float).T
    if days <= dte[0] or days >= dte[-1]:
        return float(iv[0] if days <= dte[0] else iv[-1])
    return float(np.sqrt(np.interp(days, dte, iv * iv * dte) / days))


def skew25(df):
    """25-delta put IV minus 25-delta call IV at the expiry nearest 30 days."""
    live = df[(df["t"] > 0) & df["iv"].notna()]
    if live.empty:
        return None
    dte = live["dte"].to_numpy()
    group = live[live["dte"] == dte[np.argmin(np.abs(dte - 30))]]
    ivs = []
    for is_call in (False, True):
        side = group[group["is_call"] == is_call].assign(d=lambda x: x["delta"].abs()).sort_values("d")
        if side.empty or not side["d"].iloc[0] <= 0.25 <= side["d"].iloc[-1]:
            return None
        ivs.append(np.interp(0.25, side["d"], side["iv"]))
    return float(ivs[0] - ivs[1])


def daily_until(con, symbol, end=None):
    """Daily closes up to `end`. For an intraday moment: earlier closes, then the moment itself as the last row."""
    fields = "spot, iv30, skew25, net_gex, flip, call_wall, put_wall"
    sql, params = f"SELECT symbol, date, {fields} FROM daily WHERE symbol=? AND date<=?", [symbol, end or "9999"]
    if end and len(end) > 10:
        sql = (f"SELECT symbol, date, {fields} FROM daily WHERE symbol=? AND date<? UNION ALL "
               f"SELECT symbol, moment, {fields} FROM intraday WHERE symbol=? AND moment=?")
        params = [symbol, end[:10], symbol, end]
    return pd.read_sql_query(sql + " ORDER BY date", con, params=params)


def vol_history(con, symbol, end=None, window=252, min_obs=60):
    """Daily IV30 with realised vol, IV rank and IV percentile. Uses only trailing data."""
    df = daily_until(con, symbol, end)
    num = [c for c in df.columns if c not in ("symbol", "date")]
    df[num] = df[num].astype(float)
    df["rv20"] = np.log(df["spot"]).diff().rolling(20).std() * np.sqrt(252)
    roll = df["iv30"].rolling(window, min_periods=min_obs)
    lo, hi = roll.min(), roll.max()
    df["iv_rank"] = ((df["iv30"] - lo) / (hi - lo).where(hi > lo)) * 100
    df["iv_pct"] = roll.apply(lambda x: (x[:-1] < x[-1]).mean() * 100, raw=True)
    return df


# ---- exposure by strike and expiry ---------------------------------------

def _delta(spot, k, t, r, q, iv, is_call):
    return np.nan_to_num(pricing.greeks(spot, k, np.maximum(t, 1e-9), r, q, iv, is_call)["delta"])


def exposure_map(df, spot, metric="gamma", max_dte=None, columns=36, rows=14):
    """Dealer exposure by expiry and strike band, with the same sign convention as gamma_exposure.

    gamma: delta dollars gained per 1% rise. vanna: per one-point rise in IV. charm: by this time tomorrow.
    oi: open contracts, calls minus puts.
    """
    live = df[(df["t"] > 0) & (df["iv"] > 0) & (df["oi"] > 0)]
    if max_dte is not None:
        live = live[live["dte"] <= max_dte]
    if live.empty:
        return {"strikes": [], "expiries": [], "values": [], "shown": None}
    k, t, r, q, iv, oi = (live[c].to_numpy(float) for c in ("strike", "t", "r", "q", "iv", "oi"))
    call = live["is_call"].to_numpy(bool)
    signed = oi * np.where(call, 1.0, -1.0)
    if metric == "gamma":
        value = pricing.gamma(spot, k, t, r, q, iv) * signed * MULTIPLIER * spot * spot * 0.01
    elif metric == "vanna":
        change = (_delta(spot, k, t, r, q, iv + .005, call) - _delta(spot, k, t, r, q, np.maximum(iv - .005, 1e-4), call))
        value = change / (.01 - np.maximum(.005 - iv + 1e-4, 0)) * .01 * signed * MULTIPLIER * spot
    elif metric == "charm":
        value = (_delta(spot, k, t - 1 / 365, r, q, iv, call) - _delta(spot, k, t, r, q, iv, call)) * signed * MULTIPLIER * spot
    else:
        value = signed
    size = np.abs(value)
    total = size.sum()
    # Keep the strikes that hold nearly all of the exposure, in even bands.
    order = np.argsort(k)
    cum = np.cumsum(size[order]) / (total or 1)
    lo = max(k[order][np.searchsorted(cum, .01)], spot * .8)
    hi = min(k[order][min(np.searchsorted(cum, .99), len(k) - 1)], spot * 1.2)
    lo, hi = min(lo, spot * .98), max(hi, spot * 1.02)
    raw = (hi - lo) / columns
    p = 10 ** np.floor(np.log10(raw))
    step = next(m * p for m in (1, 2, 2.5, 5, 10) if m * p >= raw)
    gaps = np.diff(np.unique(k))
    step = max(step, float(np.median(gaps))) if len(gaps) else step
    first, last = int(np.round(lo / step)), int(np.round(hi / step))
    band = np.floor(k / step + .5).astype(int) - first
    names = np.sort(live["expiry"].unique())[:rows]
    row = np.searchsorted(names, live["expiry"].to_numpy(dtype=str))
    keep = (row < len(names)) & (band >= 0) & (band <= last - first)
    grid = np.zeros((len(names), last - first + 1))
    np.add.at(grid, (row[keep], band[keep]), value[keep])
    dte = live.drop_duplicates("expiry").set_index("expiry")["dte"]
    return {"strikes": [float(step * i) for i in range(first, last + 1)], "step": float(step),
            "expiries": [{"expiry": str(e), "dte": int(dte[e])} for e in names], "values": grid.tolist(),
            "net": float(value.sum()), "shown": float(size[keep].sum() / total) if total else None}


# ---- gamma exposure -----------------------------------------------------

def gamma_exposure(df, spot, max_dte=None, levels=61, width=0.15):
    """Dealer gamma in dollars per 1% move, assuming dealers are long calls and short puts.

    The profile reprices gamma across spot levels with each contract's IV held fixed; the
    flip is the zero crossing nearest to spot.
    """
    empty = {"net_gex": None, "flip": None, "call_wall": None, "put_wall": None, "strikes": [], "profile": []}
    if df.empty:
        return empty
    live = df[(df["t"] > 0) & (df["iv"] > 0) & (df["oi"] > 0)]
    if max_dte is not None:
        live = live[live["dte"] <= max_dte]
    if live.empty:
        return empty
    k, t, r, q, iv = (live[c].to_numpy(float) for c in ("strike", "t", "r", "q", "iv"))
    signed_oi = live["oi"].to_numpy(float) * np.where(live["is_call"], 1.0, -1.0) * MULTIPLIER
    gex = pricing.gamma(spot, k, t, r, q, iv) * signed_oi * spot * spot * 0.01

    grid = np.linspace(spot * (1 - width), spot * (1 + width), levels)
    s = grid[:, None]
    totals = (pricing.gamma(s, k, t, r, q, iv) * signed_oi * s * s * 0.01).sum(axis=1)
    cross = np.nonzero(np.sign(totals[:-1]) * np.sign(totals[1:]) < 0)[0]
    flips = [grid[i] - totals[i] * (grid[i + 1] - grid[i]) / (totals[i + 1] - totals[i]) for i in cross]

    table = pd.DataFrame({"strike": k, "call": np.where(signed_oi > 0, gex, 0.0),
                          "put": np.where(signed_oi < 0, gex, 0.0)}).groupby("strike").sum()
    return {
        "net_gex": float(gex.sum()),
        "flip": float(min(flips, key=lambda f: abs(f - spot))) if flips else None,
        "call_wall": float(table["call"].idxmax()) if table["call"].max() > 0 else None,
        "put_wall": float(table["put"].idxmin()) if table["put"].min() < 0 else None,
        "strikes": [{"strike": float(i), "call": float(c), "put": float(p), "net": float(c + p)}
                    for i, c, p in table.itertuples()],
        "profile": [[float(a), float(b)] for a, b in zip(grid, totals)],
    }
