"""SQLite storage."""
import json
import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
  symbol TEXT NOT NULL, expiry TEXT NOT NULL, strike REAL NOT NULL, type TEXT NOT NULL,
  date TEXT NOT NULL,
  bid REAL, ask REAL, mid REAL, volume REAL, oi REAL, provider_iv REAL,
  iv REAL, iv_source TEXT, r REAL, q REAL, delta REAL, gamma REAL, theta REAL, vega REAL,
  PRIMARY KEY (symbol, expiry, strike, type, date)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS quotes_by_date ON quotes (symbol, date, expiry);
CREATE TABLE IF NOT EXISTS underlying (
  symbol TEXT NOT NULL, date TEXT NOT NULL, spot REAL NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (symbol, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS daily (
  symbol TEXT NOT NULL, date TEXT NOT NULL, spot REAL NOT NULL, iv30 REAL, skew25 REAL,
  net_gex REAL, flip REAL, call_wall REAL, put_wall REAL,
  PRIMARY KEY (symbol, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS bars (
  symbol TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL,
  PRIMARY KEY (symbol, date)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS intraday (
  symbol TEXT NOT NULL, moment TEXT NOT NULL, spot REAL NOT NULL, iv30 REAL, skew25 REAL,
  net_gex REAL, flip REAL, call_wall REAL, put_wall REAL,
  rate REAL NOT NULL, max_dte INTEGER NOT NULL, contracts INTEGER NOT NULL, data BLOB NOT NULL,
  PRIMARY KEY (symbol, moment)
);
CREATE TABLE IF NOT EXISTS intraday_days (
  symbol TEXT NOT NULL, date TEXT NOT NULL, interval TEXT NOT NULL, max_dte INTEGER NOT NULL,
  PRIMARY KEY (symbol, date, interval)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, date TEXT NOT NULL, time TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
  symbol TEXT, source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY, trade_id INTEGER NOT NULL, batch INTEGER NOT NULL, date TEXT NOT NULL,
  type TEXT NOT NULL, expiry TEXT, strike REAL, qty INTEGER NOT NULL, price REAL NOT NULL, fee REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS transactions_by_trade ON transactions (trade_id, id);
"""


def db_path():
    default = Path(__file__).resolve().parent.parent / "data" / "simulator.db"
    return Path(os.environ.get("OTS_DB", default))


def _migrate_positions(con):
    """Turn the first version's fixed positions into trades. The old table is kept under another name."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='positions'").fetchone():
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        for p in con.execute("SELECT * FROM positions ORDER BY id").fetchall():
            legs = json.loads(p["legs"])
            tid = con.execute("INSERT INTO trades (symbol, name) VALUES (?,?)", (p["symbol"], p["name"])).lastrowid
            rows = [(tid, 1, p["open_date"], l, l["qty"], l["price"], p["open_fee"]) for l in legs]
            if p["close_date"]:
                live = [(l, px) for l, px in zip(legs, json.loads(p["close_prices"]))
                        if l["type"] == "S" or l["expiry"] > p["close_date"]]
                rows += [(tid, 2, p["close_date"], l, -l["qty"], px, p["close_fee"]) for l, px in live]
            seen = set()  # the fee was stored per position; put it on the first row of each batch
            for tid_, batch, date, l, qty, px, fee in rows:
                con.execute("INSERT INTO transactions (trade_id,batch,date,type,expiry,strike,qty,price,fee) "
                            "VALUES (?,?,?,?,?,?,?,?,?)", (tid_, batch, date, l["type"], l["expiry"], l["strike"],
                                                           qty, px, 0.0 if batch in seen else fee))
                seen.add(batch)
        # Copy rather than rename: an old version still running can create the table again.
        con.execute("CREATE TABLE IF NOT EXISTS positions_v1 AS SELECT * FROM positions WHERE 0")
        con.execute("INSERT INTO positions_v1 SELECT * FROM positions")
        con.execute("DROP TABLE positions")
        con.commit()
    except BaseException:
        con.rollback()
        raise


def connect(path=None):
    path = Path(path or db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    _migrate_positions(con)
    return con
