"""Import option-chain files from data providers.

Column names are matched case-insensitively with punctuation removed, so "[C_BID]",
"cBid" and "c bid" are the same. Accepted layouts:
  * long  - one row per contract
  * wide  - one row per strike with call and put columns side by side
  * price - date + close only: underlying prices for one symbol
Files are read in chunks; analytics are then computed per day from the database.
"""
import gzip
import re
import zipfile

import numpy as np
import pandas as pd

from .analytics import compute_day

ALIASES = {
    "symbol": ["underlyingsymbol", "actsymbol", "underlyingticker", "root", "ticker", "symbol", "underlying"],
    "contract": ["contractsymbol", "optionsymbol", "occsymbol", "contractid", "contract", "optionid",
                 "ticker", "symbol"],
    "date": ["quotedate", "datadate", "tradedate", "quotedatetime", "quotereadtime", "date", "timestamp",
             "datetime", "asof", "windowstart", "quoteunixtime"],
    "expiry": ["expiration", "expirationdate", "expiredate", "expirdate", "expiry", "expirydate", "exdate"],
    "strike": ["strike", "strikeprice"],
    "type": ["optiontype", "callput", "cpflag", "putcall", "right", "type", "contracttype", "cp"],
    "spot": ["underlyinglast", "underlyingprice", "underlyingclose", "stkpx", "spot", "spotprice",
             "stockprice", "underlyingbideod", "activeunderlyingprice1545"],
}
QUOTE_FIELDS = {
    "bid": ["bid", "bidpx", "bidprice", "bideod", "bestbid", "bid1545"],
    "ask": ["ask", "askpx", "askprice", "askeod", "bestask", "bestoffer", "offer", "ask1545"],
    "mid": ["mid", "mark", "midprice", "markprice"],
    "last": ["last", "lastprice", "close", "price"],
    "volume": ["volume", "tradevolume", "volu", "vol"],
    "oi": ["openinterest", "oi"],
    "iv": ["impliedvolatility", "iv", "midiv", "impliedvol", "impliedvolatility1545"],
}
PRICE_COLUMNS = ["close", "spot", "price", "last", "underlyinglast", "underlyingprice"]
OCC = re.compile(r"^(?:O:)?([A-Z.]+?)\d?\s*(\d{6})([CP])(\d{8})$")


# ValueError covers pandas parser errors, bad encodings and zips holding several files.
UNREADABLE = (ValueError, gzip.BadGzipFile, zipfile.BadZipFile, EOFError)


class ImportError_(ValueError):
    """The file cannot be interpreted; the message is meant for the user."""


def _norm(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _find(columns, names):
    return next((columns[n] for n in names if n in columns), None)


def parse_dates(series):
    """Timestamps from ISO/US strings, YYYYMMDD integers or Unix epochs (s, ms, us, ns)."""
    num = pd.to_numeric(series, errors="coerce")
    if num.notna().all() and len(num):
        top = num.iloc[0]
        if 19000101 <= top <= 21001231:
            return pd.to_datetime(num.astype("int64").astype(str), format="%Y%m%d", errors="coerce")
        unit = "s" if top < 1e11 else "ms" if top < 1e14 else "us" if top < 1e17 else "ns"
        stamps = pd.to_datetime(num.astype("int64"), unit=unit, utc=True)
        return stamps.dt.tz_convert("America/New_York").dt.tz_localize(None)
    text = series.astype("string").str.strip().str.replace(r"(Z|[+-]\d\d:?\d\d)$", "", regex=True)
    return pd.to_datetime(text, errors="coerce", format="mixed")


def _num(df, col):
    if col is None:
        return pd.Series(np.nan, index=df.index)
    return pd.to_numeric(df[col], errors="coerce").astype(float)


def _quote_frame(df, columns, prefixes=("",)):
    found = {f: _find(columns, [p + n for p in prefixes for n in names]) for f, names in QUOTE_FIELDS.items()}
    return pd.DataFrame({f: _num(df, c) for f, c in found.items()}), found


def normalize(df, symbol=None):
    """Return ("options", frame) or ("prices", frame) in the standard column set."""
    columns = {}
    for c in df.columns:
        columns.setdefault(_norm(c), c)
    col = {k: _find(columns, v) for k, v in ALIASES.items()}
    if col["date"] is None:
        raise ImportError_("No quote-date column found. Columns seen: " + ", ".join(map(str, df.columns)))

    occ = None
    if col["contract"] is not None:
        parts = df[col["contract"]].astype("string").str.strip().str.extract(OCC)
        if len(parts) and parts[0].notna().mean() > 0.5:
            # Contract symbols name their own underlying, so a given symbol selects rows (whole-market files).
            if symbol:
                keep = parts[0] == symbol
                df, parts = df[keep.fillna(False)], parts[keep.fillna(False)]
            occ = parts
    wide = _find(columns, ["cbid", "cbidpx", "callbid", "callbidprice"]) is not None
    is_options = occ is not None or (col["strike"] is not None and col["expiry"] is not None
                                     and (wide or col["type"] is not None))

    stamp = parse_dates(df[col["date"]])
    if occ is not None and col["symbol"] in (None, col["contract"]):
        sym = occ[0]
    elif col["symbol"] is not None:
        sym = df[col["symbol"]].astype("string")
    else:
        sym = pd.Series(symbol, index=df.index, dtype="string")
    if symbol:
        sym = pd.Series(symbol, index=df.index, dtype="string")
    sym = sym.str.upper().str.strip().str.lstrip("^$")
    if len(sym) and sym.isna().all():
        raise ImportError_("The file has no underlying symbol column. Enter the symbol and import again.")
    base = pd.DataFrame({"symbol": sym, "stamp": stamp, "date": stamp.dt.strftime("%Y-%m-%d")})

    if not is_options:
        px = _find(columns, PRICE_COLUMNS)
        if px is None or col["strike"] is not None:
            raise ImportError_("Could not find strike, expiration and call/put columns (or an OCC contract "
                               "symbol). Columns seen: " + ", ".join(map(str, df.columns)))
        base["spot"] = _num(df, px)
        for c in ("open", "high", "low"):
            base[c] = _num(df, columns.get(c))
        return "prices", base

    base["spot"] = _num(df, col["spot"])
    if wide:
        base["expiry"], base["strike"] = parse_dates(df[col["expiry"]]), _num(df, col["strike"])
        sides = []
        for flag, prefixes in (("C", ("c", "call")), ("P", ("p", "put"))):
            quotes, _ = _quote_frame(df, columns, prefixes)
            sides.append(pd.concat([base, quotes], axis=1).assign(type=flag))
        out = pd.concat(sides, ignore_index=True)
    else:
        if occ is not None:
            base["expiry"] = pd.to_datetime(occ[1], format="%y%m%d", errors="coerce")
            base["strike"] = pd.to_numeric(occ[3], errors="coerce") / 1000.0
            base["type"] = occ[2]
        else:
            base["expiry"], base["strike"] = parse_dates(df[col["expiry"]]), _num(df, col["strike"])
            base["type"] = df[col["type"]].astype("string").str.strip().str.upper().str[:1]
        quotes, found = _quote_frame(df, columns)
        if not any(found[f] for f in ("bid", "ask", "mid", "last")):
            raise ImportError_("No bid/ask, mark or last price column found.")
        out = pd.concat([base, quotes], axis=1)
    out["expiry"] = out["expiry"].dt.strftime("%Y-%m-%d")
    return "options", out


def _clean(df):
    """Drop unusable rows and pick the marking price. Returns (frame, dropped count)."""
    total = len(df)
    df = df[df["type"].isin(["C", "P"]) & (df["strike"] > 0) & df["symbol"].notna()
            & df["date"].notna() & df["expiry"].notna()]
    df = df[df["expiry"] >= df["date"]].copy()
    good = (df["ask"] > 0) & (df["bid"] >= 0) & (df["ask"] >= df["bid"])
    df.loc[~good, ["bid", "ask"]] = np.nan
    mid = ((df["bid"] + df["ask"]) / 2).fillna(df["mid"]).fillna(df["last"])
    df["mid"] = mid.where(mid > 0)
    df = df[df["mid"].notna()]
    return df, total - len(df)


def _rows(df):
    return df.astype(object).where(df.notna(), None).itertuples(index=False, name=None)


def import_file(con, source, symbol=None, rate=0.04, chunksize=200_000, compression="infer"):
    """Import one file (or a DataFrame) and recompute analytics for every affected day. All or nothing."""
    symbol = (symbol or "").strip().upper().lstrip("^$") or None
    stats = {"rows_read": 0, "quotes": 0, "dropped": 0, "prices": 0, "days": 0}
    touched, warnings, iv_scale, seen_oi = set(), [], None, False
    try:
        chunks = [source] if isinstance(source, pd.DataFrame) else pd.read_csv(
            source, chunksize=chunksize, compression=compression, skipinitialspace=True, low_memory=False)
        for chunk in chunks:
            stats["rows_read"] += len(chunk)
            kind, df = normalize(chunk, symbol)
            if kind == "prices":
                px = df[(df["spot"] > 0) & df["date"].notna() & df["symbol"].notna()]
                con.executemany("INSERT OR REPLACE INTO underlying VALUES (?,?,?,'file')",
                                _rows(px[["symbol", "date", "spot"]]))
                full = px[(px["high"] >= px["low"]) & (px["low"] > 0)]  # daily highs and lows allow ATR
                con.executemany("INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?)",
                                _rows(full[["symbol", "date", "open", "high", "low", "spot"]]))
                stats["prices"] += len(px)
                touched |= set(map(tuple, px[["symbol", "date"]].drop_duplicates().to_numpy()))
                continue
            df, dropped = _clean(df)
            stats["dropped"] += dropped
            if df["iv"].gt(0).any():
                if iv_scale is None:  # percent vs decimal, decided once per file
                    iv_scale = 100.0 if df.loc[df["iv"] > 0, "iv"].median() > 3 else 1.0
                df["iv"] = (df["iv"] / iv_scale).where(lambda v: v > 0)
            else:
                df["iv"] = np.nan
            seen_oi |= bool(df["oi"].gt(0).any())
            # Intraday files: the last snapshot of each day wins.
            df = df.sort_values("stamp", kind="stable").drop_duplicates(
                ["symbol", "expiry", "strike", "type", "date"], keep="last")
            con.executemany(
                "INSERT OR REPLACE INTO quotes (symbol,expiry,strike,type,date,bid,ask,mid,volume,oi,provider_iv) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                _rows(df[["symbol", "expiry", "strike", "type", "date", "bid", "ask", "mid", "volume", "oi", "iv"]]))
            stats["quotes"] += len(df)
            spots = df[df["spot"] > 0].drop_duplicates(["symbol", "date"], keep="last")
            con.executemany("INSERT OR REPLACE INTO underlying VALUES (?,?,?,'chain')",
                            _rows(spots[["symbol", "date", "spot"]]))
            touched |= set(map(tuple, df[["symbol", "date"]].drop_duplicates().to_numpy()))
        if not touched:
            raise ImportError_("No usable rows found in the file.")
        no_spot = 0
        for sym, date in sorted(touched):
            if not stats["prices"]:
                # A spot inferred from older quotes must not outlive them.
                con.execute("DELETE FROM underlying WHERE symbol=? AND date=? AND source='parity'", (sym, date))
            if compute_day(con, sym, date, rate) is not None:
                stats["days"] += 1
            elif not stats["prices"]:
                no_spot += 1
        if no_spot:
            warnings.append(f"{no_spot} day(s) have no underlying price and it could not be inferred; they are "
                            "hidden until you import a price file (date, close).")
        inferred = sum(con.execute("SELECT 1 FROM underlying WHERE symbol=? AND date=? AND source='parity'",
                                   key).fetchone() is not None for key in touched)
        if inferred:
            warnings.append(f"Underlying price was inferred from put-call parity on {inferred} day(s). "
                            "Import a price file (date, close) for exact values.")
        if stats["quotes"] and not seen_oi:
            warnings.append("No open interest in this file, so gamma exposure is unavailable for it.")
        con.commit()
    except BaseException as e:
        con.rollback()
        if isinstance(e, UNREADABLE) and not isinstance(e, ImportError_):
            raise ImportError_(f"Could not read the file as CSV: {e}") from e
        raise
    return {**stats, "symbols": sorted({s for s, _ in touched}), "warnings": warnings}
