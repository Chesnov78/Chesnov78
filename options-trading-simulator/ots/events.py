"""Event calendar: scheduled dates that can move volatility.

Fed, CPI and jobs dates are listed here because their publishers announce them a year ahead. Dividends, splits and
market holidays come from Massive. Anything else can be added by hand or imported. Past dates are those on which the
event really happened, so releases delayed by the 2025 and 2026 shutdowns were not all known in advance.
"""
import csv
import datetime as dt
import io
import re
from zoneinfo import ZoneInfo

from .analytics import order
from .market import MarketError, days_between
from .ranges import DAYS, load

START, END = "2025-01-01", "2027-12-31"
NAMES = {"fomc": "Fed decision", "cpi": "Inflation (CPI)", "jobs": "Jobs report", "dividend": "Ex-dividend",
         "split": "Split", "holiday": "Market closed", "early": "Early close", "opex": "Monthly expiration",
         "earnings": "Earnings", "other": "Other"}
TIMES = {"fomc": "14:00", "cpi": "08:30", "jobs": "08:30", "early": "13:00", "opex": "16:00"}
MAJOR = ("fomc", "cpi", "jobs")


def _dates(year, text):
    return [f"{year}-{d}" for d in text.split()]


# federalreserve.gov/monetarypolicy/fomccalendars.htm, read on 2026-12-23: the last day of each meeting.
FOMC = [*_dates(2025, "01-29 03-19 05-07 06-18 07-30 09-17 10-29 12-10"),
        *_dates(2026, "01-28 03-18 04-29 06-17 07-29 09-16 10-28 12-09"),
        *_dates(2027, "01-27 03-17 04-28 06-09 07-28 09-15 10-27 11-17")]
STRATEGY_MEETING = "2027-10-27"  # listed as a strategy meeting; the page does not say whether rates are decided
# bls.gov release schedules, seen through a search engine in December 2026 because the site refuses programs.
CPI = [*_dates(2025, "01-15 02-12 03-12 04-10 05-13 06-11 07-15 08-12 09-11 10-24 12-18"),
       *_dates(2026, "01-13 02-13 03-11 04-10 05-12 06-10 07-14 08-12 09-11 10-14 11-10 12-10"),
       *_dates(2027, "01-13 02-11 03-10 04-13 05-12 06-10 07-14 08-11 09-14 10-14 11-10 12-10")]
JOBS = [*_dates(2025, "01-10 02-07 03-07 04-04 05-02 06-06 07-03 08-01 09-05 11-20 12-16"),
        *_dates(2026, "01-09 02-11 03-06 04-03 05-08 06-05 07-02 08-07 09-04 10-02 11-06 12-04"),
        *_dates(2027, "01-08 02-05 03-05 04-02 05-07 06-04 07-02 08-06 09-03 10-08 11-05 12-03")]
UNCONFIRMED = {*_dates(2027, "02-05 03-05 06-04 10-08")}  # found only in third-party lists
CLOSED_FRIDAYS = {"2025-04-18", "2026-06-19", "2027-06-18"}  # third Fridays on which the market is closed


def _expirations():
    for year in range(int(START[:4]), int(END[:4]) + 1):
        for month in range(1, 13):
            first = dt.date(year, month, 1)
            day = first + dt.timedelta(days=(4 - first.weekday()) % 7 + 14)
            if day.isoformat() in CLOSED_FRIDAYS:
                day -= dt.timedelta(days=1)
            yield day.isoformat(), "Quarterly expiration" if month % 3 == 0 else NAMES["opex"]


def _event(date, kind, name=None, symbol=None, source="", time=None, id=None):
    return {"date": date, "time": time or TIMES.get(kind, "09:30"), "kind": kind, "name": name or NAMES[kind],
            "symbol": symbol, "source": source, "id": id}


BUILT_IN = [*(_event(d, "fomc", "Fed strategy meeting" if d == STRATEGY_MEETING else None, source="Federal Reserve")
              for d in FOMC),
            *(_event(d, "cpi", source="BLS") for d in CPI),
            *(_event(d, "jobs", source="BLS date, unconfirmed" if d in UNCONFIRMED else "BLS") for d in JOBS),
            *(_event(d, "opex", name, source="Third Friday") for d, name in _expirations())]


def between(con, symbol, start, end):
    """Events after the moment `start`, up to the end of day `end`, that concern `symbol`."""
    stored = [_event(r["date"], r["kind"], r["name"], r["symbol"], r["source"], r["time"],
                     r["id"] if r["source"] == "Yours" else None)
              for r in con.execute("SELECT * FROM events WHERE symbol IS NULL OR symbol=?", (symbol,))]
    # An imported BLS file replaces the listed dates over the period it covers.
    spans = {k: (min(d), max(d)) for k in ("cpi", "jobs")
             if (d := [e["date"] for e in stored if e["kind"] == k and e["source"] == "BLS file"])}
    listed = [e for e in BUILT_IN if e["kind"] not in spans or not spans[e["kind"]][0] <= e["date"] <= spans[e["kind"]][1]]
    found = [e for e in listed + stored if order(f"{e['date']} {e['time']}") > order(start) and e["date"] <= end[:10]]
    return sorted(found, key=lambda e: (e["date"], e["time"], e["name"]))


def warnings(events, legs, date):
    """Short calls that will still be open on an ex-dividend date may be exercised the day before it."""
    calls = [l for l in legs if l["type"] == "C" and l["qty"] < 0]
    return [f"Ex-dividend on {e['date']}: the short call at {l['strike']:g} can be assigned early the day before, "
            "above all if it is in the money with little time value."
            for e in events if e["kind"] == "dividend" and e["date"] > date[:10]
            for l in calls if l["expiry"] >= e["date"]]


def moves(con, symbol, date):
    """The day's true range against the ATR known the day before, on event days and on all other days."""
    df = load(con, symbol, date)
    df["ratio"] = df["tr"] / df["tr"].rolling(DAYS).mean().shift()
    df = df[df["ratio"].notna() & (df["date"] >= START)]
    known = between(con, symbol, START, date)
    days = {k: {e["date"] for e in known if e["kind"] == k} for k in (*MAJOR, "opex", "earnings")}
    major = set().union(*(days[k] for k in MAJOR))
    groups = [(NAMES[k], df["date"].isin(d)) for k, d in days.items()] + [("Days without Fed, CPI or jobs", ~df["date"].isin(major))]
    return [{"name": n, "days": int(m.sum()), "ratio": float(df.loc[m, "ratio"].mean()),
             "calmer": float((df.loc[m, "ratio"] < 1).mean())} for n, m in groups if m.any()]


def blocker(con, symbol, start, avoid, days):
    """For backtests: a function telling which event, if any, falls within `days` after a date."""
    if avoid == "none":
        return lambda date: None
    if start < START:
        raise MarketError(f"Event dates are known from {START}. Start the test there or switch off the event filter.")
    kinds = MAJOR if avoid == "major" else (avoid,)
    ahead = [e for e in between(con, symbol, start, "9999-12-31") if e["kind"] in kinds]

    def check(date):
        near = next((e for e in ahead if order(f"{e['date']} {e['time']}") > order(date)), None)
        return f"{near['name']} coming up" if near and days_between(date, near["date"]) <= days else None
    return check


def save(con, rows):
    con.executemany("INSERT INTO events (date,time,kind,name,symbol,source) VALUES (:date,:time,:kind,:name,:symbol,:source)",
                    rows)
    con.commit()
    return len(rows)


def add(con, date, kind, name=None, symbol=None):
    return save(con, [_event(date, kind, name, symbol, "Yours")])


def replace_market(con, symbol, dividends, splits, holidays, today):
    """Swap in a fresh set of Massive's events. Holidays cover the future only, so past ones are kept."""
    con.execute("DELETE FROM events WHERE source='Massive' AND symbol=?", (symbol,))
    con.execute("DELETE FROM events WHERE source='Massive' AND symbol IS NULL AND date>=?", (today,))
    rows = [_event(d["ex_dividend_date"], "dividend", f"Ex-dividend, {d['cash_amount']:.2f} a share", symbol, "Massive")
            for d in dividends if d.get("ex_dividend_date") and d.get("cash_amount")]
    rows += [_event(s["execution_date"], "split", f"Split {s['split_to']:g} for {s['split_from']:g}", symbol, "Massive")
             for s in splits]
    seen = set()
    for h in holidays:
        if h.get("exchange") == "NYSE" and h["date"] >= today and h["date"] not in seen:
            seen.add(h["date"])
            kind = "early" if h.get("status") == "early-close" else "holiday"
            rows.append(_event(h["date"], kind, f"{NAMES[kind]}: {h['name']}", None, "Massive"))
    return save(con, rows)


BLS = {"consumer price index": "cpi", "employment situation": "jobs"}


def import_file(con, text, symbol=None):
    """Read a calendar (.ics) or a CSV with date, name and optionally kind and symbol. Returns how many were saved.

    From a BLS calendar only the CPI and jobs dates are taken; they replace those of an earlier BLS file.
    """
    rows = _ics(text) if "BEGIN:VCALENDAR" in text[:2000].upper() else _csv(text, symbol)
    if any(r["source"] == "BLS file" for r in rows):
        rows = [r for r in rows if r["source"] == "BLS file"]
        con.execute("DELETE FROM events WHERE source='BLS file'")
    if not rows:
        raise MarketError("No dated events found in that file.")
    have = {(r["date"], r["name"], r["symbol"]) for r in con.execute("SELECT date, name, symbol FROM events WHERE source='Yours'")}
    return save(con, [r for r in rows if (r["date"], r["name"], r["symbol"]) not in have])


def _ics(text):
    rows = []
    for block in re.sub(r"\r?\n[ \t]", "", text).split("BEGIN:VEVENT")[1:]:
        start = re.search(r"^DTSTART[^:\n]*:(\d{8})(?:T(\d{4})\d\d(Z?))?", block, re.M)
        name = re.search(r"^SUMMARY[^:\n]*:(.+)$", block, re.M)
        if not start or not name:
            continue
        when = dt.datetime.strptime(start[1] + (start[2] or "0930"), "%Y%m%d%H%M")
        if start[3]:
            when = when.replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo("America/New_York"))
        name = re.sub(r"\\([,;\\])", r"\1", name[1].strip())
        kind = BLS.get(re.sub(r" for .*", "", name.lower()))
        rows.append(_event(when.date().isoformat(), kind or "other", None if kind else name[:80], None,
                           "BLS file" if kind else "Yours", when.strftime("%H:%M")))
    return rows


def _csv(text, symbol):
    rows = []
    for n, r in enumerate(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))), 2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if isinstance(v, str)}
        if not r.get("date"):
            continue
        try:
            date = dt.date.fromisoformat(r["date"]).isoformat()
        except ValueError:
            raise MarketError(f"Line {n}: write the date as YYYY-MM-DD.") from None
        kind = r.get("kind", "").lower()
        kind = kind if kind in NAMES else "other"
        rows.append(_event(date, kind, r.get("name", "")[:80] or None, r.get("symbol", "").upper() or symbol or None, "Yours"))
    return rows
