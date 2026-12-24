"""HTTP API and static UI."""
import datetime as dt
import math
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Literal

import numpy as np
from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import analytics, backtest, combined, demo, events, margin, portfolio, providers, ranges, risk
from .db import connect
from .importer import ImportError_, import_file
from .market import Market, MarketError
from .strategies import TEMPLATES, resolve


def clean(x):
    """Make a value JSON-safe: NaN/inf become null, numpy scalars become Python ones."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, np.generic):
        x = x.item()
    return None if isinstance(x, float) and not math.isfinite(x) else x


class SafeJSON(JSONResponse):
    def render(self, content):
        return super().render(clean(content))


app = FastAPI(title="Options Trading Simulator", default_response_class=SafeJSON)


@app.exception_handler(MarketError)
@app.exception_handler(providers.ProviderError)
@app.exception_handler(ImportError_)
def user_error(_: Request, exc: Exception):
    return JSONResponse({"detail": str(exc)}, status_code=400)


def db():
    con = connect()
    try:
        yield con
    finally:
        con.close()


class Leg(BaseModel):
    type: Literal["C", "P", "S"]
    qty: int = Field(ge=-10_000, le=10_000)
    expiry: str | None = None
    strike: float | None = None


class Spec(BaseModel):
    type: Literal["C", "P", "S"]
    qty: int = Field(ge=-100, le=100)
    by: Literal["delta", "atm", "atr", "leg"] = "atm"
    value: float = 0
    dte: float | None = Field(None, gt=0, le=20)


class Ticket(BaseModel):
    symbol: str
    date: str
    trade_id: int | None = None
    legs: list[Leg] = Field([], max_length=40)
    slippage: float = Field(0.5, ge=0, le=1)
    commission: float = Field(0.65, ge=0)
    name: str = Field("Custom", max_length=80)


class Scenario(Ticket):
    days: int = Field(0, ge=0)
    iv_shift: float = Field(0, ge=-1, le=2)
    width: float = Field(0.12, gt=0, le=0.9)
    margin_rate: float | None = Field(None, ge=0.1, le=1)


class Resolve(BaseModel):
    symbol: str
    date: str
    strategy: str
    dte: int = Field(45, ge=1, le=1500)


class Backtest(BaseModel):
    symbol: str
    legs: list[Spec] = Field(min_length=1, max_length=8)
    start: str | None = None
    end: str | None = None
    dte: int = Field(45, ge=1, le=1500)
    contracts: int = Field(1, ge=1, le=1000)
    every: int = Field(5, ge=1)
    max_open: int = Field(3, ge=1, le=100)
    profit_target: float | None = Field(50, ge=0)
    stop_loss: float | None = Field(200, ge=0)
    exit_dte: int | None = Field(21, ge=0)
    slippage: float = Field(0.5, ge=0, le=1)
    commission: float = Field(0.65, ge=0)
    capital: float = Field(100_000, gt=0)
    min_iv_rank: float | None = Field(None, ge=0, le=100)
    max_iv_rank: float | None = Field(None, ge=0, le=100)
    gex: Literal["any", "positive", "negative"] = "any"
    margin: Literal["regt", "portfolio"] = "regt"
    margin_rate: float | None = Field(None, ge=0.1, le=1)
    avoid: Literal["none", "major", "fomc", "cpi", "jobs"] = "none"
    avoid_days: int = Field(3, ge=1, le=30)


class Portfolio(BaseModel):
    date: str
    days: int | None = Field(None, ge=0)
    iv_shift: float = Field(0, ge=-1, le=2)
    width: float = Field(0.15, gt=0, le=0.5)
    exclude: list[int] = []
    betas: dict[str, float] = {}
    margin_rate: float | None = Field(None, ge=0.1, le=1)


class NewEvent(BaseModel):
    date: dt.date
    kind: Literal["earnings", "other"] = "other"
    name: str = Field("", max_length=80)
    symbol: str | None = None


class Download(BaseModel):
    provider: Literal["theta", "massive"]
    symbol: str = Field(min_length=1, max_length=12)
    start: dt.date | None = None
    end: dt.date | None = None
    interval: Literal["day", "1h", "30m", "15m", "5m"] = "day"
    max_dte: int = Field(90, ge=1, le=1500)
    rate: float = Field(0.04, ge=0, le=0.2)


JOB = {"running": False, "done": 0, "total": 0, "date": None, "result": None, "error": None}
JOB_LOCK, JOB_CANCEL = threading.Lock(), threading.Event()


def _download(req):
    con = connect()
    try:
        if req.provider == "massive":
            JOB["result"] = providers.download_massive(con, req.symbol, req.rate)
        else:
            run, extra = providers.download_theta, {}
            if req.interval != "day":
                run, extra = providers.download_intraday, {"interval": req.interval}
            JOB["result"] = run(
                con, req.symbol, req.start, req.end or dt.date.today(), max_dte=req.max_dte, rate=req.rate,
                progress=lambda i, n, d: JOB.update(done=i, total=n, date=d), cancelled=JOB_CANCEL.is_set, **extra)
        if providers.configured()["massive"]:
            try:
                providers.download_events(con, JOB["result"]["symbol"])
            except providers.ProviderError as e:
                JOB["result"]["warnings"].append(f"Dividends and holidays were not updated: {e}")
    except ValueError as e:  # ProviderError and ImportError_ carry user-facing messages
        JOB["error"] = str(e)
    except Exception as e:
        JOB["error"] = f"Download failed ({type(e).__name__}). Days already saved are kept."
        raise
    finally:
        con.close()
        JOB["running"] = False


@app.get("/api/download")
def download_status():
    return {**JOB, "configured": providers.configured()}


@app.post("/api/download")
def start_download(req: Download):
    if req.provider == "theta" and not req.start:
        raise MarketError("Choose a start date.")
    with JOB_LOCK:
        if JOB["running"]:
            raise MarketError("A download is already running.")
        JOB.update(running=True, done=0, total=0, date=None, result=None, error=None)
        JOB_CANCEL.clear()
        threading.Thread(target=_download, args=(req,), daemon=True).start()
    return {"ok": True}


@app.post("/api/download/stop")
def stop_download():
    JOB_CANCEL.set()
    return {"ok": True}


@app.get("/api/symbols")
def symbols(con=Depends(db)):
    out = []
    for r in con.execute("SELECT symbol, date FROM daily ORDER BY symbol, date"):
        if not out or out[-1]["symbol"] != r["symbol"]:
            out.append({"symbol": r["symbol"], "dates": []})
        out[-1]["dates"].append(r["date"])
    for s in out:
        s["quotes"] = con.execute("SELECT COUNT(*) FROM quotes WHERE symbol=?", (s["symbol"],)).fetchone()[0]
        s["times"] = {}
        for r in con.execute("SELECT moment FROM intraday WHERE symbol=? ORDER BY moment", (s["symbol"],)):
            s["times"].setdefault(r["moment"][:10], []).append(r["moment"][11:])
    return out


@app.post("/api/import")
def upload(file: UploadFile = File(...), symbol: str = Form(""), rate: float = Form(0.04), con=Depends(db)):
    suffix = "".join(Path(file.filename or "data.csv").suffixes[-1:])
    with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp.flush()
        return import_file(con, tmp.name, symbol, rate)


@app.post("/api/demo")
def load_demo(con=Depends(db)):
    return demo.load(con)


@app.delete("/api/symbols/{symbol}")
def delete_symbol(symbol: str, con=Depends(db)):
    con.execute("DELETE FROM transactions WHERE trade_id IN (SELECT id FROM trades WHERE symbol=?)", (symbol,))
    for table in ("quotes", "underlying", "daily", "bars", "intraday", "intraday_days", "events", "trades"):
        con.execute(f"DELETE FROM {table} WHERE symbol=?", (symbol,))
    con.commit()
    return {"ok": True}


@app.get("/api/chain")
def chain(symbol: str, date: str, expiry: str | None = None, con=Depends(db)):
    market = Market(con, symbol)
    market.require_date(date)
    df = market.chain(date)
    df = df[df["t"] > 0]
    expiries = df[["expiry", "dte"]].drop_duplicates().to_dict("records")
    if expiries and expiry not in [e["expiry"] for e in expiries]:
        expiry = min(expiries, key=lambda e: abs(e["dte"] - 30))["expiry"]
    cols = ["strike", "type", "bid", "ask", "mid", "volume", "oi", "iv", "iv_source", "delta", "gamma", "theta", "vega"]
    rows = df.loc[df["expiry"] == expiry, cols].to_dict("records")
    return {"spot": market.spots[date], "expiry": expiry, "expiries": expiries, "rows": rows,
            "atr": ranges.atr(con, symbol, date)}


@app.get("/api/strategies")
def strategies():
    return [{"id": k, "name": name, "legs": legs} for k, (name, legs) in TEMPLATES.items()]


@app.post("/api/resolve")
def resolve_strategy(req: Resolve, con=Depends(db)):
    if req.strategy not in TEMPLATES:
        raise MarketError("Unknown strategy.")
    return resolve(Market(con, req.symbol), req.date, TEMPLATES[req.strategy][1], req.dte)


def _legs(ticket):
    for l in ticket.legs:
        if l.type != "S" and (l.expiry is None or l.strike is None):
            raise MarketError("Option legs need an expiry and a strike.")
    return [l.model_dump() for l in ticket.legs]


@app.post("/api/analyze")
def analyze(s: Scenario, con=Depends(db)):
    """Risk graph of a trade (if given) combined with legs being tried out."""
    market, held, extra = Market(con, s.symbol), [], {}
    market.require_date(s.date)
    trades = portfolio.list_trades(con, s.symbol, s.date)
    others = [l for t in trades if t["id"] != s.trade_id for l in t["legs"]]
    if s.trade_id is not None:
        trade = next((t for t in trades if t["id"] == s.trade_id), None)
        if trade:
            held, extra = trade["legs"], {"realized": trade["realized"], "fees": trade["fees"]}
    pending = portfolio.fill_legs(market, s.date, _legs(s), s.slippage, {portfolio.key(l) for l in held})
    legs = portfolio.merge([*held, *pending])
    last = max((l["expiry"] for l in legs if l["type"] != "S"), default=None)
    ahead = events.between(con, s.symbol, s.date, last) if last else []
    return {"last_expiry": last, "events": ahead, "event_warnings": events.warnings(ahead, legs, s.date), "events_until": events.END,
            **risk.analyze(market, s.date, held, pending, commission=s.commission, days=s.days,
                           iv_shift=s.iv_shift, width=s.width, margin_rate=s.margin_rate, **extra), "pending": pending,
            "margin": margin.position(market, s.date, legs, s.margin_rate),
            "account": margin.position(market, s.date, portfolio.merge([*held, *pending, *others]), s.margin_rate)
            if others else None,
            "margin_rate": s.margin_rate or margin.default_rate(s.symbol), "stress": margin.stress_range(s.symbol)}


@app.post("/api/portfolio")
def whole_portfolio(p: Portfolio, con=Depends(db)):
    """Risk of all open trades, whatever their symbol."""
    return combined.analyze(con, **p.model_dump())


@app.get("/api/trades")
def trades(symbol: str, date: str, con=Depends(db)):
    return portfolio.list_trades(con, symbol, date)


@app.post("/api/trades")
def execute(t: Ticket, con=Depends(db)):
    return {"id": portfolio.execute(con, t.symbol, t.date, _legs(t), t.trade_id, t.name, t.slippage, t.commission)}


@app.post("/api/trades/{tid}/undo")
def undo(tid: int, con=Depends(db)):
    portfolio.undo(con, tid)
    return {"ok": True}


@app.delete("/api/trades/{tid}")
def delete_trade(tid: int, con=Depends(db)):
    portfolio.delete(con, tid)
    return {"ok": True}


@app.get("/api/trades/{tid}/history")
def trade_history(tid: int, date: str, con=Depends(db)):
    return portfolio.history(con, tid, date)


@app.get("/api/vol")
def vol(symbol: str, date: str, con=Depends(db)):
    market = Market(con, symbol)
    market.require_date(date)
    spot = market.spots[date]
    hist = analytics.vol_history(con, symbol, date)
    now = hist.iloc[-1]
    return {"spot": spot, "smiles": analytics.smiles(market.chain(date), spot),
            "now": {k: now[k] for k in ("iv30", "rv20", "iv_rank", "iv_pct", "skew25")},
            "history": hist[["date", "iv30", "rv20"]].to_numpy().tolist()}


@app.get("/api/gex")
def gex(symbol: str, date: str, max_dte: int | None = None, con=Depends(db)):
    market = Market(con, symbol)
    market.require_date(date)
    hist = analytics.daily_until(con, symbol, date)
    return {"spot": market.spots[date], "history": hist[["date", "net_gex"]].to_numpy().tolist(),
            "today": [list(r) for r in con.execute(
                "SELECT moment, net_gex FROM intraday WHERE symbol=? AND moment>? AND moment<=? ORDER BY moment",
                (symbol, date[:10], analytics.order(date)))],
            **analytics.gamma_exposure(market.chain(date), market.spots[date], max_dte)}


@app.get("/api/exposure")
def exposure(symbol: str, date: str, metric: Literal["gamma", "vanna", "charm", "oi"] = "gamma",
             max_dte: int | None = None, con=Depends(db)):
    market = Market(con, symbol)
    market.require_date(date)
    return {"spot": market.spots[date],
            **analytics.exposure_map(market.chain(date), market.spots[date], metric, max_dte)}


@app.get("/api/range")
def price_range(symbol: str, date: str, days: int = Query(ranges.DAYS, ge=2, le=252), expiry: str | None = None,
                con=Depends(db)):
    return ranges.analyze(Market(con, symbol), date, days, expiry)


@app.get("/api/bars/{symbol}")
def price_bars(symbol: str, date: str, days: int = Query(63, ge=2, le=1000), con=Depends(db)):
    """Daily candles known at `date`: [date, open, high, low, close]."""
    df = ranges.load(con, symbol, date).tail(days)
    df["open"] = df["open"].fillna(df["close"])
    return df[["date", "open", "high", "low", "close"]].values.tolist()


@app.post("/api/bars/{symbol}")
def load_bars(symbol: str, con=Depends(db)):
    """Fetch the daily highs and lows that ATR needs."""
    return {"days": providers.download_bars(con, symbol)}


@app.get("/api/events")
def list_events(symbol: str, date: str, start: str | None = None, con=Depends(db)):
    """Events after `date` for the next year, or those from `start` to `date`."""
    end = (dt.date.fromisoformat(date[:10]) + dt.timedelta(days=366)).isoformat()
    return {"events": events.between(con, symbol, start or date, date if start else end),
            "moves": [] if start else events.moves(con, symbol, date), "until": events.END,
            "own": [dict(r) for r in con.execute("SELECT id, date, name, symbol FROM events WHERE source='Yours' ORDER BY date")],
            "massive": providers.configured()["massive"], "index": symbol in providers.INDEX,
            "updated": bool(con.execute("SELECT 1 FROM events WHERE source='Massive' AND (symbol=? OR ?)",
                                        (symbol, symbol in providers.INDEX)).fetchone())}


@app.post("/api/events")
def add_event(e: NewEvent, con=Depends(db)):
    return {"added": events.add(con, e.date.isoformat(), e.kind, e.name.strip() or None, e.symbol)}


@app.post("/api/events/import")
def import_events(file: UploadFile = File(...), con=Depends(db)):
    return {"added": events.import_file(con, file.file.read(5_000_000).decode("utf-8", "replace"))}


@app.post("/api/events/update/{symbol}")
def update_events(symbol: str, con=Depends(db)):
    return {"added": providers.download_events(con, symbol)}


@app.delete("/api/events/{eid}")
def delete_event(eid: int, con=Depends(db)):
    con.execute("DELETE FROM events WHERE id=? AND source='Yours'", (eid,))
    con.commit()
    return {"ok": True}


@app.post("/api/backtest")
def run_backtest(b: Backtest, con=Depends(db)):
    opts = b.model_dump(exclude={"symbol", "legs", "start", "end"})
    return backtest.run(con, b.symbol, [l.model_dump() for l in b.legs], b.start, b.end, **opts)


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
