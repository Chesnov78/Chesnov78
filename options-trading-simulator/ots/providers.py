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

from . import events, intraday, ranges
from .importer import import_file

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
MASSIVE = "https://api.massive.com"
NEW_YORK = ZoneInfo("America/New_York")
# Option roots whose underlying is an index, and that index's symbol.
INDEX = {"SPX": "SPX", "SPXW": "SPX", "XSP": "XSP", "NDX": "NDX", "NDXP": "NDX", "RUT": "RUT", "RUTW": "RUT",
         "VIX": "VIX", "VIXW": "VIX", "DJX": "DJX"}


MOMENT = "%Y-%m-%d %H:%M"
INTERVALS = {"5m": 5, "15m": 15, "30m": 30, "1h": 60}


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


def massive_bars(symbol, start, end):
    """Daily (date, open, high, low, close), not split-adjusted."""
    ticker = urllib.parse.quote("I:" + INDEX[symbol] if symbol in INDEX else symbol)
    data = massive_get(f"{MASSIVE}/v2/aggs/ticker/{ticker}/range/1/day/{start}/{end}?adjusted=false&limit=50000")
    return [(dt.datetime.fromtimestamp(r["t"] / 1000, dt.timezone.utc).date().isoformat(),
             *(r.get(x) for x in "ohlc")) for r in data.get("results") or []]


def download_events(con, symbol):
    """Fetch dividends and splits for a stock or fund, and upcoming market holidays. Returns how many were saved."""
    today = dt.datetime.now(NEW_YORK).date()
    dividends, splits = [], []
    if symbol not in INDEX:
        ticker, since = urllib.parse.quote(symbol), today - dt.timedelta(days=3 * 365)
        dividends = massive_get(f"{MASSIVE}/v3/reference/dividends?ticker={ticker}&ex_dividend_date.gte={since}&limit=1000")
        splits = massive_get(f"{MASSIVE}/v3/reference/splits?ticker={ticker}&execution_date.gte={since}&limit=1000")
        dividends, splits = dividends.get("results") or [], splits.get("results") or []
    return events.replace_market(con, symbol, dividends, splits, massive_get(f"{MASSIVE}/v1/marketstatus/upcoming"),
                                 today.isoformat())


def massive_intraday(symbol, start, end, minutes):
    """Prices at the start of each bar, not split-adjusted, as {moment: price}, requested a month at a time."""
    ticker, out, a = urllib.parse.quote("I:" + INDEX[symbol] if symbol in INDEX else symbol), {}, start
    while a <= end:
        b = min(a + dt.timedelta(days=27), end)
        data = massive_get(f"{MASSIVE}/v2/aggs/ticker/{ticker}/range/{minutes}/minute/{a}/{b}?adjusted=false&limit=50000")
        out.update((dt.datetime.fromtimestamp(r["t"] / 1000, NEW_YORK).strftime(MOMENT), r["o"])
                   for r in data.get("results") or [])
        a = b + dt.timedelta(days=1)
    return out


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


def _theta_prices(client, symbol, start, end):
    """Daily price tables of the underlying, by calendar month and newest first.

    Plans reach back only so far, so an older month that the plan refuses ends the search and keeps the rest.
    """
    call = client.index_history_eod if symbol in INDEX else client.stock_history_eod
    b, got = end, False
    while b >= start:
        a = max(b.replace(day=1), start)
        try:
            df = _theta(call, symbol=INDEX.get(symbol, symbol), start_date=a, end_date=b)
        except ProviderError as e:
            if got and "subscription" in str(e).lower():
                return
            raise
        if df is not None and len(df):
            got = True
            yield df
        b = a - dt.timedelta(days=1)


def theta_closes(client, symbol, start, end):
    """Daily closes of the underlying as {ISO date: close}."""
    out = {}
    for df in _theta_prices(client, symbol, start, end):
        stamp = next((c for c in ("created", "timestamp", "date", "last_trade") if c in df), None)
        if stamp is None or "close" not in df:
            raise ProviderError("Theta Data returned underlying prices in an unknown format: " + ", ".join(df))
        out.update((str(d)[:10], float(c)) for d, c in zip(df[stamp], df["close"]) if c > 0)
    return out


def theta_bars(client, symbol, start, end):
    """Daily (date, open, high, low, close), oldest first."""
    out = []
    for df in _theta_prices(client, symbol, start, end):
        missing = {"created", "open", "high", "low", "close"} - set(df)
        if missing:
            raise ProviderError(f"Theta Data response lacks {', '.join(sorted(missing))}.")
        out += [(str(r.created)[:10], *(float(v) for v in (r.open, r.high, r.low, r.close))) for r in df.itertuples()]
    return sorted(out)


def _bars(symbol, start, end, client):
    """Bars from the first provider that has them."""
    problems = []
    for source in ("theta", "massive"):
        if client is None and not configured()[source] or source == "massive" and not configured()["massive"]:
            continue
        try:
            rows = theta_bars(client or theta_client(), symbol, start, end) if source == "theta" else massive_bars(
                symbol, start, end)
            if rows:
                return rows
        except ProviderError as e:
            problems.append(str(e))
    if problems:
        raise ProviderError("No daily price history. " + " ".join(problems))
    return []


def download_bars(con, symbol, client=None, years=2):
    """Fill in daily highs and lows, from Theta Data or else Massive. Returns the number of days saved."""
    end, day = last_complete_day(), dt.timedelta(days=1)
    have = con.execute("SELECT MIN(date), MAX(date) FROM bars WHERE symbol=?", (symbol,)).fetchone()
    first = con.execute("SELECT MIN(date) FROM daily WHERE symbol=?", (symbol,)).fetchone()[0] or end.isoformat()
    first, recent = dt.date.fromisoformat(first), end - dt.timedelta(days=365 * years - 2)
    # A year before the first option day where possible, so that ATR works from the start.
    start = min(first - dt.timedelta(days=365), recent)
    if not have[0]:
        try:
            rows = _bars(symbol, start, end, client)
        except ProviderError:
            if start == recent:
                raise
            rows = _bars(symbol, recent, end, client)  # Massive refuses a range that starts before its plan does
        if not rows:
            raise ProviderError("No daily price history. Add a Theta Data or Massive key to .env.")
        return ranges.save(con, symbol, rows)
    oldest, newest = map(dt.date.fromisoformat, have)
    saved = ranges.save(con, symbol, _bars(symbol, newest + day, end, client)) if newest < end else 0
    if oldest > first - dt.timedelta(days=200):
        try:
            saved += ranges.save(con, symbol, _bars(symbol, start, oldest - day, client))
        except ProviderError:
            pass  # older than the plan allows; what is stored stays usable
    return saved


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


def market_close(client, day):
    """Closing time as HH:MM; earlier than 16:00 on short days."""
    df = _theta(client.calendar_on_date, date=day)
    if df is None or "close" not in df or not len(df) or pd.isna(df["close"].iloc[0]):
        return "16:00"
    return str(df["close"].iloc[0])[-8:][:5]


def _moments(series):
    """Theta's timestamps as New York moments."""
    stamps = pd.to_datetime(series)
    return (stamps.dt.tz_convert(NEW_YORK) if stamps.dt.tz is not None else stamps).dt.strftime(MOMENT)


def snapshot_times(interval, close="16:00"):
    """Times to fetch: after the open, when quotes have settled, and before the close, which is stored already."""
    step = INTERVALS[interval]
    first, last = 9 * 60 + 30 + min(step, 30), int(close[:2]) * 60 + int(close[3:])
    return [f"{m // 60:02d}:{m % 60:02d}" for m in range(first, last, step)]


def theta_intraday(client, symbol, day, interval, max_dte, times, cancelled=lambda: False):
    """Quotes of the whole chain at each of `times`, or None if there are none or the download was stopped."""
    frames, size = [], 14
    for i in range(0, len(times), size):  # long responses are split so that they do not time out
        if cancelled():
            return None
        part = times[i:i + size]
        df = _theta(client.option_history_quote, symbol=symbol, expiration="*", interval=interval, date=day,
                    max_dte=max_dte, start_time=part[0] + ":00", end_time=part[-1] + ":00")
        if df is not None and len(df):
            missing = {"expiration", "strike", "right", "timestamp", "bid", "ask"} - set(df)
            if missing:
                raise ProviderError(f"Theta Data response lacks {', '.join(sorted(missing))}. Received: {', '.join(df)}")
            frames.append(pd.DataFrame({
                "moment": _moments(df["timestamp"]), "expiry": df["expiration"].astype(str).str[:10],
                "strike": df["strike"].astype(float), "type": df["right"].astype(str).str.upper().str[:1],
                "bid": df["bid"].astype(float), "ask": df["ask"].astype(float)}))
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    return df[df["moment"].isin([f"{day} {t}" for t in times])]


def theta_index_intraday(client, symbol, day, interval, times):
    df = _theta(client.index_history_price, symbol=INDEX[symbol], interval=interval, date=day,
                start_time=times[0] + ":00", end_time=times[-1] + ":00")
    if df is None:
        return {}
    return {m: float(p) for m, p in zip(_moments(df["timestamp"]), df["price"]) if p > 0}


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
    try:
        download_bars(con, symbol, client)
    except ProviderError as e:
        result["warnings"].append(f"ATR is unavailable: {e}")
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
        # Index options also trade overnight, holidays included. A day without a close of its own was not a session.
        if closes and min(closes) < day.isoformat() < max(closes) and day.isoformat() not in closes:
            continue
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


def download_intraday(con, symbol, start, end, interval="30m", max_dte=30, rate=0.04, progress=lambda *_: None,
                      cancelled=lambda: False, client=None):
    """Import intraday chains for each trading day, after filling in any missing daily closes."""
    symbol = symbol.strip().upper().lstrip("^$")
    client = client or theta_client()
    result = download_theta(con, symbol, start, end, max_dte, rate, progress, cancelled, client)
    result.update(snapshots=0, intraday_days=0, intraday_already=0)
    stored = {r["date"] for r in con.execute(
        "SELECT date FROM intraday_days WHERE symbol=? AND interval=? AND max_dte>=?", (symbol, interval, max_dte))}
    trading = [r["date"] for r in con.execute(
        "SELECT date FROM daily WHERE symbol=? AND date BETWEEN ? AND ? ORDER BY date",
        (symbol, start.isoformat(), end.isoformat()))]
    days = [dt.date.fromisoformat(d) for d in trading if d not in stored]
    result["intraday_already"] = len(trading) - len(days)
    if not days or cancelled():
        return result
    spots, inferred, empty = {}, 0, []
    if symbol not in INDEX:  # Theta sells stock prices separately, so these come from Massive
        try:
            spots = massive_intraday(symbol, days[0], days[-1], min(INTERVALS[interval], 30))
        except ProviderError as e:
            result["warnings"].append(str(e))
    for i, day in enumerate(days):
        progress(i, len(days), f"{day} intraday")
        times = snapshot_times(interval, market_close(client, day))
        df = None if cancelled() else theta_intraday(client, symbol, day, interval, max_dte, times, cancelled)
        if cancelled():
            result["warnings"].append("Stopped. Start again to continue from here.")
            break
        if df is None or df.empty:
            empty.append(day.isoformat())
            continue
        if symbol in INDEX:
            try:
                spots = theta_index_intraday(client, symbol, day, interval, times)
            except ProviderError as e:
                spots = {}
                if str(e) not in result["warnings"]:
                    result["warnings"].append(str(e))
        try:
            for moment, chain in df.groupby("moment"):
                saved = intraday.save(con, symbol, moment, chain, spots.get(moment), rate, max_dte)
                if saved:
                    result["snapshots"] += 1
                    result["quotes"] += saved[0]
                    inferred += saved[1]
            con.execute("INSERT OR REPLACE INTO intraday_days VALUES (?,?,?,?)", (symbol, day.isoformat(), interval, max_dte))
            con.commit()
        except BaseException:
            con.rollback()
            raise
        result["intraday_days"] += 1
    if inferred:
        result["warnings"].append(f"The underlying price was estimated from put-call parity in {inferred} snapshot(s).")
    if empty:
        result["warnings"].append(f"Theta Data has no intraday quotes for {len(empty)} day(s), from {empty[0]}.")
    return result


def download_massive(con, symbol, rate=0.04):
    symbol = symbol.strip().upper().lstrip("^$")
    if not symbol:
        raise ProviderError("Enter a symbol.")
    r = import_file(con, massive_chain(symbol), rate=rate)
    return {"symbol": symbol, "days": r["days"], "quotes": r["quotes"], "already": 0, "warnings": r["warnings"]}
