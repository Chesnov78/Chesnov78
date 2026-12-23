"""Download chains from Theta Data (history) and Massive (current snapshot).

Credentials come from the environment or the project's .env file and are never logged.
"""
import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from dotenv import load_dotenv

from .importer import import_file

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
MASSIVE = "https://api.massive.com"
NEW_YORK = ZoneInfo("America/New_York")
# Option roots whose underlying is an index, and that index's symbol.
INDEX = {"SPX": "SPX", "SPXW": "SPX", "XSP": "XSP", "NDX": "NDX", "NDXP": "NDX", "RUT": "RUT", "RUTW": "RUT",
         "VIX": "VIX", "VIXW": "VIX", "DJX": "DJX"}


class ProviderError(ValueError):
    """A download problem; the message is meant for the user."""


def configured():
    load_dotenv(ENV_FILE)
    creds = os.environ.get("THETADATA_CREDENTIALS_FILE")
    return {"theta": bool(os.environ.get("THETADATA_API_KEY") or (creds and Path(creds).is_file())),
            "massive": bool(os.environ.get("MASSIVE_API_KEY"))}


# ---- Massive

def massive_get(url):
    """GET a Massive URL. The key goes in a header, and only ever to Massive's own host."""
    configured()
    key = os.environ.get("MASSIVE_API_KEY")
    if not key:
        raise ProviderError("Massive key not found. Add MASSIVE_API_KEY to the .env file.")
    if not url.startswith(MASSIVE + "/"):
        raise ProviderError("Massive returned a link to an unexpected site.")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"}),
                                    timeout=60) as res:
            return json.load(res)
    except urllib.error.HTTPError as e:
        why = {401: "the key was not accepted", 403: "your plan does not include this data",
               429: "too many requests; wait a minute and try again"}.get(e.code, f"error {e.code}")
        raise ProviderError(f"Massive: {why}.") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise ProviderError(f"Could not reach Massive: {getattr(e, 'reason', e)}") from e


def massive_closes(symbol, start, end):
    """Daily closes, not split-adjusted, as {ISO date: close}."""
    ticker = urllib.parse.quote("I:" + INDEX[symbol] if symbol in INDEX else symbol)
    data = massive_get(f"{MASSIVE}/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}?adjusted=false&limit=50000")
    # Daily bars are stamped at the start of the day, seen at midnight UTC. The UTC date is right for that
    # and for midnight New York too; converting to New York time would give the day before.
    return {dt.datetime.fromtimestamp(r["t"] / 1000, dt.timezone.utc).date().isoformat(): r["c"]
            for r in data.get("results") or []}


def massive_chain(symbol):
    """The current chain with quotes and open interest."""
    ticker = urllib.parse.quote("I:" + INDEX[symbol] if symbol in INDEX else symbol)
    url, rows, latest = f"{MASSIVE}/v3/snapshot/options/{ticker}?limit=250", [], 0
    while url:
        page = massive_get(url)
        for c in page.get("results") or []:
            info, quote, day, under = (c.get(k) or {} for k in ("details", "last_quote", "day", "underlying_asset"))
            root = info.get("ticker", "").removeprefix("O:")[:-15]
            if symbol in INDEX and root != symbol:
                continue  # an index snapshot mixes roots such as SPX and SPXW
            if info.get("shares_per_contract") not in (None, 100):
                continue  # adjusted contracts
            latest = max(latest, quote.get("last_updated") or 0, day.get("last_updated") or 0)
            rows.append({"expiration": info.get("expiration_date"), "strike": info.get("strike_price"),
                         "right": info.get("contract_type"), "bid": quote.get("bid"), "ask": quote.get("ask"),
                         "close": day.get("close"), "volume": day.get("volume"),
                         "open_interest": c.get("open_interest"), "iv": c.get("implied_volatility"),
                         "underlying_price": under.get("price") or under.get("value")})
        url = page.get("next_url")
    if not rows or not latest:
        raise ProviderError(f"Massive has no option chain for {symbol}.")
    df = pd.DataFrame(rows)
    df["symbol"] = symbol
    df["date"] = dt.datetime.fromtimestamp(latest / 1e9, NEW_YORK).date().isoformat()
    return df


# ---- Theta Data

def theta_client():
    if not configured()["theta"]:
        raise ProviderError("Theta Data key not found. Add THETADATA_API_KEY to the .env file.")
    try:
        from thetadata import ThetaClient
    except ImportError as e:
        raise ProviderError("The Theta Data library is missing. It needs Python 3.12 or newer: "
                            "pip install -r requirements-theta.txt") from e
    try:
        return ThetaClient(dataframe_type="pandas", dotenv_path=ENV_FILE, timeout=180)
    except Exception as e:  # the library raises several types here
        raise ProviderError(f"Theta Data sign-in failed ({type(e).__name__}). Check the key and subscription.") from e


def _theta(call, **kw):
    """Run one Theta request. None means there is no data for it."""
    try:
        return call(**kw)
    except Exception as e:
        if type(e).__name__ == "NoDataFoundError":
            return None
        code = getattr(e, "code", None)
        name = code().name if callable(code) else type(e).__name__
        detail = e.details() if callable(getattr(e, "details", None)) else ""
        raise ProviderError(f"Theta Data: {detail or name} ({name})") from e


def theta_closes(client, symbol, start, end):
    """Daily closes of the underlying as {ISO date: close}, requested a month at a time."""
    call = client.index_history_eod if symbol in INDEX else client.stock_history_eod
    out, a = {}, start
    while a <= end:
        b = min(a + dt.timedelta(days=27), end)
        df = _theta(call, symbol=INDEX.get(symbol, symbol), start_date=a, end_date=b)
        if df is not None and len(df):
            stamp = next((c for c in ("created", "timestamp", "date", "last_trade") if c in df), None)
            if stamp is None or "close" not in df:
                raise ProviderError("Theta Data returned underlying prices in an unknown format: " + ", ".join(df))
            dates = [str(v)[:10] for v in df[stamp]]
            out.update((d, float(c)) for d, c in zip(dates, df["close"]) if c > 0)
        a = b + dt.timedelta(days=1)
    return out


def theta_day(client, symbol, day, max_dte=None):
    """One day's chain (closing quotes joined with open interest), or None on a market holiday."""
    kw = {"symbol": symbol, "expiration": "*", "start_date": day, "end_date": day, "max_dte": max_dte}
    eod = _theta(client.option_history_eod, **kw)  # expiration=* must be requested day by day
    if eod is None or eod.empty:
        return None
    keys = ["expiration", "strike", "right"]
    missing = {*keys, "bid", "ask"} - set(eod)
    if missing:
        raise ProviderError(f"Theta Data response lacks {', '.join(sorted(missing))}. Received: {', '.join(eod)}")
    eod = eod[[c for c in (*keys, "bid", "ask", "close", "volume") if c in eod]]
    # Published about 06:30 ET for the previous close, so it was already known on this day.
    oi = _theta(client.option_history_open_interest, **kw)
    if oi is not None and "open_interest" in oi:
        eod = eod.merge(oi[[*keys, "open_interest"]].drop_duplicates(keys, keep="last"), on=keys, how="left")
    return eod.assign(symbol=symbol, date=day.isoformat())


def last_complete_day(now=None):
    """Theta's end-of-day report is generated at 17:15 ET; allow some margin."""
    now = now or dt.datetime.now(NEW_YORK)
    return now.date() if now.hour >= 18 else now.date() - dt.timedelta(days=1)


# ---- downloads into the database

def download_theta(con, symbol, start, end, max_dte=90, rate=0.04, progress=lambda *_: None, cancelled=lambda: False,
                   client=None):
    """Import each missing day. Days are saved one by one, so a stopped download can be resumed."""
    symbol = symbol.strip().upper().lstrip("^$")
    end = min(end, last_complete_day())
    if not symbol or start > end:
        raise ProviderError("Enter a symbol and a start date before the end date.")
    client = client or theta_client()
    have = {r["date"] for r in con.execute("SELECT date FROM daily WHERE symbol=?", (symbol,))}
    days = [d.date() for d in pd.bdate_range(start, end) if d.date().isoformat() not in have]
    result = {"symbol": symbol, "days": 0, "quotes": 0, "already": len(pd.bdate_range(start, end)) - len(days),
              "warnings": []}
    closes = {}
    if days:
        try:
            closes = theta_closes(client, symbol, days[0], days[-1])
        except ProviderError as e:
            if configured()["massive"]:
                try:
                    closes = massive_closes(symbol, days[0], days[-1])
                except ProviderError as e2:
                    result["warnings"].append(str(e2))
            if not closes:
                result["warnings"].append(f"No underlying prices ({e}). They are estimated from put-call parity.")
    for i, day in enumerate(days):
        if cancelled():
            result["warnings"].append("Stopped. Start again to continue from here.")
            break
        progress(i, len(days), day.isoformat())
        df = theta_day(client, symbol, day, max_dte)
        if df is None:
            continue
        df["underlying_price"] = closes.get(day.isoformat())
        r = import_file(con, df, rate=rate)
        result["days"] += r["days"]
        result["quotes"] += r["quotes"]
        for w in r["warnings"]:
            if "open interest" in w and w not in result["warnings"]:
                result["warnings"].append(w)
    return result


def download_massive(con, symbol, rate=0.04):
    symbol = symbol.strip().upper().lstrip("^$")
    if not symbol:
        raise ProviderError("Enter a symbol.")
    r = import_file(con, massive_chain(symbol), rate=rate)
    return {"symbol": symbol, "days": r["days"], "quotes": r["quotes"], "already": 0, "warnings": r["warnings"]}
