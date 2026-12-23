"""Paper trades as a log of transactions, so they can be adjusted, rolled and replayed on any date."""
from .analytics import MULTIPLIER, order
from .market import GREEKS, Market, MarketError, expired, fill_price

MAX_POINTS = 150


def option_contracts(legs):
    return sum(abs(l["qty"]) for l in legs if l["type"] != "S")


def key(leg):
    return leg["type"], leg["expiry"], leg["strike"]


def fill_legs(market, date, legs, slippage, held=()):
    """Attach a fill price to each leg.

    Options must be quoted on `date`, except contracts already `held`, which may be traded at their
    model price so that a position can always be closed.
    """
    out = []
    for leg in legs:
        if not leg["qty"]:
            raise MarketError("Quantity cannot be zero.")
        if expired(leg, date):
            raise MarketError("That option has already expired.")
        m = market.mark(leg, date)
        if m["source"] not in ("quote", "spot") and key(leg) not in held:
            raise MarketError(f"No quote for {leg['expiry']} {leg['strike']:g}{leg['type']} on {date}.")
        out.append({**leg, "price": fill_price(m, 1 if leg["qty"] > 0 else -1, slippage)})
    return out


def merge(legs):
    """Combine legs on the same contract and drop those that cancel out."""
    out = {}
    for leg in legs:
        out.setdefault(key(leg), {**leg, "qty": 0})["qty"] += leg["qty"]
    return [l for l in out.values() if l["qty"]]


def _trade(con, tid):
    row = con.execute("SELECT * FROM trades WHERE id=?", (tid,)).fetchone()
    if not row:
        raise MarketError("Trade not found.")
    return row


def transactions(con, tid, date=None):
    rows = con.execute("SELECT * FROM transactions WHERE trade_id=? ORDER BY id", (tid,))
    return [dict(r) for r in rows if date is None or order(r["date"]) <= order(date)]


def holdings(txs):
    """Net quantity, average price and realised P&L per contract."""
    out = {}
    for tx in txs:
        h = out.setdefault(key(tx), {"type": tx["type"], "expiry": tx["expiry"], "strike": tx["strike"],
                                     "qty": 0, "price": 0.0, "realized": 0.0})
        qty, new = h["qty"], tx["qty"]
        if qty * new >= 0:
            h["price"] = (h["price"] * abs(qty) + tx["price"] * abs(new)) / (abs(qty) + abs(new))
        else:
            closed = min(abs(qty), abs(new)) * (1 if qty > 0 else -1)
            h["realized"] += closed * MULTIPLIER * (tx["price"] - h["price"])
            if abs(new) > abs(qty):
                h["price"] = tx["price"]
        h["qty"] = qty + new
    return out


def value(market, trade, txs, date):
    """A trade as of `date`: open legs with marks, realised and open P&L, and Greeks."""
    legs, realized, unrealized = [], 0.0, 0.0
    greeks = dict.fromkeys(GREEKS, 0.0)
    for h in holdings(txs).values():
        realized += h.pop("realized")
        if not h["qty"]:
            continue
        m = market.mark(h, date)
        pnl = h["qty"] * MULTIPLIER * (m["price"] - h["price"])
        if m["source"] == "settled":
            realized += pnl
            continue
        unrealized += pnl
        for g in GREEKS:
            greeks[g] += h["qty"] * MULTIPLIER * m[g]
        legs.append({**h, "mark": m["price"], "iv": m["iv"], "delta": m["delta"], "source": m["source"], "pnl": pnl})
    fees = sum(t["fee"] for t in txs)
    legs.sort(key=lambda l: (l["expiry"] or "", l["strike"] or 0, l["type"]))
    return {"id": trade["id"], "symbol": trade["symbol"], "name": trade["name"], "open_date": txs[0]["date"],
            "last_date": txs[-1]["date"], "status": "open" if legs else "closed", "legs": legs, "fees": fees,
            "realized": realized, "unrealized": unrealized, "pnl": realized + unrealized - fees, "greeks": greeks}


def list_trades(con, symbol, date):
    market, out = Market(con, symbol), []
    market.require_date(date)
    for trade in con.execute("SELECT * FROM trades WHERE symbol=? ORDER BY id DESC", (symbol,)).fetchall():
        txs = transactions(con, trade["id"], date)
        if txs:
            out.append({**value(market, trade, txs, date), "transactions": txs})
    return out


def execute(con, symbol, date, legs, trade_id=None, name="Custom", slippage=0.5, commission=0.65):
    """Trade `legs` on `date`: an adjustment to an existing trade, or a new trade. Returns its id."""
    held, batch = set(), 1
    if trade_id is not None:
        symbol = _trade(con, trade_id)["symbol"]
        txs = transactions(con, trade_id)
        if order(date) < order(txs[-1]["date"]):
            raise MarketError(f"This trade was already changed on {txs[-1]['date']}. Move to that time or later, "
                              "or undo the later change first.")
        held = {k for k, h in holdings(txs).items() if h["qty"]}
        batch = txs[-1]["batch"] + 1
    market = Market(con, symbol)
    market.require_date(date)
    legs = merge(legs)
    if not legs:
        raise MarketError("Add at least one leg.")
    filled = fill_legs(market, date, legs, slippage, held)
    if trade_id is None:
        trade_id = con.execute("INSERT INTO trades (symbol, name) VALUES (?,?)", (symbol, name)).lastrowid
    con.executemany(
        "INSERT INTO transactions (trade_id,batch,date,type,expiry,strike,qty,price,fee) VALUES (?,?,?,?,?,?,?,?,?)",
        [(trade_id, batch, date, l["type"], l["expiry"], l["strike"], l["qty"], l["price"],
          commission * option_contracts([l])) for l in filled])
    con.commit()
    return trade_id


def undo(con, tid):
    """Remove the trade's most recent batch of transactions, and the trade itself if nothing is left."""
    _trade(con, tid)
    con.execute("DELETE FROM transactions WHERE trade_id=? AND batch="
                "(SELECT MAX(batch) FROM transactions WHERE trade_id=?)", (tid, tid))
    if not transactions(con, tid):
        con.execute("DELETE FROM trades WHERE id=?", (tid,))
    con.commit()


def delete(con, tid):
    con.execute("DELETE FROM transactions WHERE trade_id=?", (tid,))
    con.execute("DELETE FROM trades WHERE id=?", (tid,))
    con.commit()


def history(con, tid, date):
    """P&L from the first transaction to `date`, or until the trade was finished.

    Uses every snapshot of a short trade. A long one gets daily closes, so that points stay evenly spaced.
    """
    trade = _trade(con, tid)
    market, txs, out = Market(con, trade["symbol"]), transactions(con, tid, date), []
    if not txs:
        return out
    first, last = order(txs[0]["date"]), order(date)
    points = [m for m in market.moments if first <= order(m) <= last]
    if len(points) > MAX_POINTS:
        points = [m for m in points if len(m) == 10 or m == date]
    for d in points:
        v = value(market, trade, [t for t in txs if order(t["date"]) <= order(d)], d)
        out.append([d, v["pnl"]])
        if v["status"] == "closed" and order(d) >= order(txs[-1]["date"]):
            break
    return out
