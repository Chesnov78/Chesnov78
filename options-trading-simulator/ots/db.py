"""SQLite storage."""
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
CREATE TABLE IF NOT EXISTS positions (
  id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, name TEXT NOT NULL, open_date TEXT NOT NULL,
  legs TEXT NOT NULL, open_fee REAL NOT NULL,
  close_date TEXT, close_prices TEXT, close_fee REAL NOT NULL DEFAULT 0
);
"""


def db_path():
    default = Path(__file__).resolve().parent.parent / "data" / "simulator.db"
    return Path(os.environ.get("OTS_DB", default))


def connect(path=None):
    path = Path(path or db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(SCHEMA)
    return con
