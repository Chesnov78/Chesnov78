"""Paper positions: open, value as of any date, and close."""
import json

from .analytics import MULTIPLIER
from .market import GREEKS, Market, MarketError, fill_price


def option_contracts(legs):
    return sum(abs(l["qty"]) for l in legs if l["type"] != "S")


def fill_legs(market, date, legs, slippage):
    """Attach a fill price to each leg; every option must be quoted on `date`."""
    out = []
    for leg in legs:
        if not leg["qty"]:
            raise MarketError("Quantity cannot be zero.")
        if leg["type"] != "S" and leg["expiry"] <= date:
            raise MarketError("That option has already expired.")
        m = market.mark(leg, date)
        if m["source"] not in ("quote", "spot"):
            raise MarketError(f"No quote for {leg['expiry']} {leg['strike']:g}{leg['type']} on {date}.")
        out.append({**leg, "price": fill_price(m, 1 if leg["qty"] > 0 else -1, slippage)})
    return out


def open_position(con, symbol, name, date, legs, slippage=0.5, commission=0.65):
    market = Market(con, symbol)
    market.require_date(date)
    if not legs:
        raise MarketError("Add at least one leg.")
    filled = fill_legs(market, date, legs, slippage)
    cur = con.execute("INSERT INTO positions (symbol,name,open_date,legs,open_fee) VALUES (?,?,?,?,?)",
                      (symbol, name, date, json.dumps(filled), commission * option_contracts(filled)))
    con.commit()
    return cur.lastrowid


def _get(con, pid):
    row = con.execute("SELECT * FROM positions WHERE id=?", (pid,)).fetchone()
    if not row:
        raise MarketError("Position not found.")
    return row


def close_position(con, pid, date, slippage=0.5, commission=0.65):
    pos = _get(con, pid)
    market = Market(con, pos["symbol"])
    market.require_date(date)
    if pos["close_date"]:
        raise MarketError(f"Position was already closed on {pos['close_date']}.")
    if date < pos["open_date"]:
        raise MarketError("Cannot close a position before it was opened.")
    legs = json.loads(pos["legs"])
    marks = [market.mark(l, date) for l in legs]
    prices = [fill_price(m, -1 if l["qty"] > 0 else 1, slippage) for l, m in zip(legs, marks)]
    live = [l for l, m in zip(legs, marks) if m["source"] != "settled"]
    con.execute("UPDATE positions SET close_date=?, close_prices=?, close_fee=? WHERE id=?",
                (date, json.dumps(prices), commission * option_contracts(live), pid))
    con.commit()


def value(market, pos, date):
    """Position state as of `date`: status, P&L, Greeks and per-leg marks."""
    legs = json.loads(pos["legs"])
    closed = bool(pos["close_date"]) and date >= pos["close_date"]
    marks = [market.mark(l, date) for l in legs]
    if closed:
        zero = dict.fromkeys(GREEKS, 0.0)
        marks = [{**m, **zero, "price": p, "source": "closed"} for m, p in zip(marks, json.loads(pos["close_prices"]))]
    rows = [{**l, "entry": l["price"], "mark": m["price"], "iv": m["iv"], "source": m["source"],
             "pnl": l["qty"] * MULTIPLIER * (m["price"] - l["price"])} for l, m in zip(legs, marks)]
    fees = pos["open_fee"] + (pos["close_fee"] if closed else 0.0)
    status = "closed" if closed else "expired" if all(m["source"] == "settled" for m in marks) else "open"
    return {"id": pos["id"], "symbol": pos["symbol"], "name": pos["name"], "open_date": pos["open_date"],
            "close_date": pos["close_date"] if closed else None, "status": status, "legs": rows, "fees": fees,
            "cost": sum(l["qty"] * MULTIPLIER * l["price"] for l in legs),
            "pnl": sum(r["pnl"] for r in rows) - fees,
            "greeks": {g: sum(l["qty"] * MULTIPLIER * m[g] for l, m in zip(legs, marks)) for g in GREEKS}}


def list_positions(con, symbol, date):
    market = Market(con, symbol)
    market.require_date(date)
    rows = con.execute("SELECT * FROM positions WHERE symbol=? AND open_date<=? ORDER BY open_date DESC, id DESC",
                       (symbol, date))
    return [value(market, p, date) for p in rows]


def history(con, pid, date):
    """Daily P&L from open to `date` (or to the close/last expiry if earlier)."""
    pos = _get(con, pid)
    market, out = Market(con, pos["symbol"]), []
    for d in market.dates:
        if pos["open_date"] <= d <= date:
            v = value(market, pos, d)
            out.append([d, v["pnl"]])
            if v["status"] != "open":
                break
    return out
