import datetime as dt
import io
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from ots import analytics, backtest, combined, demo, desktop, events, intraday, margin, portfolio, pricing, providers, ranges, risk
from ots.db import connect
from ots.importer import ImportError_, import_file, normalize
from ots.market import Market, MarketError
from ots.strategies import TEMPLATES, resolve


@pytest.fixture(scope="module")
def raw():
    return demo.generate(days=130)


@pytest.fixture(scope="module")
def dbfile(raw, tmp_path_factory):
    path = tmp_path_factory.mktemp("db") / "t.db"
    con = connect(path)
    import_file(con, io.StringIO(raw.to_csv(index=False)))
    con.close()
    return path


@pytest.fixture()
def con(dbfile):
    c = connect(dbfile)
    yield c
    c.execute("DELETE FROM trades")
    c.execute("DELETE FROM transactions")
    c.commit()
    c.close()


def csv(text):
    return io.StringIO(text)


# ---- pricing

def test_price_matches_textbook():
    # Hull: S=42 K=40 r=10% vol=20% T=0.5 -> call 4.76, put 0.81
    assert pricing.price(42, 40, .5, .1, 0, .2, True) == pytest.approx(4.7594, abs=1e-4)
    assert pricing.price(42, 40, .5, .1, 0, .2, False) == pytest.approx(0.8086, abs=1e-4)


def test_iv_round_trip_and_no_solution():
    k = np.array([80., 100., 130.])
    for call in (True, False):
        px = pricing.price(100, k, .25, .04, .01, .35, call)
        assert pricing.implied_vol(px, 100, k, .25, .04, .01, call) == pytest.approx(.35, abs=1e-5)
    assert np.isnan(pricing.implied_vol(5.0, 100, 80, .25, 0, 0, True))  # below intrinsic
    assert np.isnan(pricing.implied_vol(5.0, 100, 100, 0, 0, 0, True))   # expired


@pytest.mark.parametrize("call", [True, False])
def test_greeks_match_finite_differences(call):
    a = dict(s=100., k=105., t=.3, r=.04, q=.02, vol=.25, is_call=call)
    f = lambda **kw: float(pricing.price(**{**a, **kw}))
    g = pricing.greeks(**a)
    assert g["delta"] == pytest.approx((f(s=100.01) - f(s=99.99)) / .02, abs=1e-5)
    assert g["gamma"] == pytest.approx((f(s=100.1) - 2 * f() + f(s=99.9)) / .01, abs=1e-5)
    assert g["vega"] == pytest.approx((f(vol=.2501) - f(vol=.2499)) / .0002 / 100, abs=1e-5)
    assert g["theta"] == pytest.approx((f(t=.2999) - f(t=.3001)) / .0002 / 365, abs=1e-5)


# ---- import

def test_wide_layout():
    kind, df = normalize(pd.read_csv(csv(
        "[QUOTE_DATE], [UNDERLYING_LAST], [EXPIRE_DATE], [STRIKE], [C_BID], [C_ASK], [C_IV], [P_BID], [P_ASK], [P_IV]\n"
        "2024-01-02, 470, 2024-02-16, 470, 8, 8.2, .12, 7, 7.2, .13\n")), "SPY")
    assert kind == "options" and set(df["type"]) == {"C", "P"}
    assert df.set_index("type").loc["P", ["bid", "ask", "iv", "spot"]].tolist() == [7, 7.2, .13, 470]


def test_occ_symbols_and_epoch_dates():
    kind, df = normalize(pd.read_csv(csv(
        "ticker,volume,close,window_start\nO:SPY240216C00470500,10,8.1,1704171600000000000\n")))
    r = df.iloc[0]
    assert (r.symbol, r.expiry, r.strike, r.type, r.date) == ("SPY", "2024-02-16", 470.5, "C", "2024-01-02")


def test_symbol_column_holding_contracts():
    _, df = normalize(pd.read_csv(csv("symbol,date,bid,ask\nAAPL  240119P00150000,20240102,1,1.1\n")))
    assert df.iloc[0][["symbol", "strike", "type", "date"]].tolist() == ["AAPL", 150.0, "P", "2024-01-02"]


def test_unreadable_files_are_explained(tmp_path):
    c = connect(tmp_path / "x.db")
    with pytest.raises(ImportError_, match="quote-date"):
        import_file(c, csv("a,b\n1,2\n"))
    with pytest.raises(ImportError_, match="symbol"):
        import_file(c, csv("date,expiration,strike,type,bid,ask\n2024-01-02,2024-02-16,100,C,1,2\n"))


def test_corrupt_archives_are_explained(tmp_path):
    c = connect(tmp_path / "x.db")
    for name in ("a.gz", "a.zip"):
        (tmp_path / name).write_bytes(b"not an archive")
        with pytest.raises(ImportError_, match="Could not read"):
            import_file(c, tmp_path / name)


def test_spot_inferred_then_replaced_by_price_file(tmp_path, raw):
    c = connect(tmp_path / "x.db")
    day = raw[raw["quote_date"] == raw["quote_date"].iloc[0]]
    true = day["underlying_price"].iloc[0]
    res = import_file(c, csv(day.drop(columns="underlying_price").to_csv(index=False)))
    assert "parity" in res["warnings"][0]
    spot = lambda: c.execute("SELECT spot FROM daily").fetchone()[0]
    assert spot() == pytest.approx(true, rel=2e-3)
    import_file(c, csv(f"date,close\n{day['quote_date'].iloc[0]},{true}\n"), symbol="DEMO")
    assert spot() == true


def test_intraday_keeps_last_snapshot_and_percent_iv(tmp_path):
    c = connect(tmp_path / "x.db")
    import_file(c, csv("symbol,quote_datetime,underlying_price,expiration,strike,type,bid,ask,iv\n"
                       "X,2024-01-02 15:45,100,2024-02-16,100,call,3,3.2,20\n"
                       "X,2024-01-02 10:00,100,2024-02-16,100,call,1,1.2,20\n"))
    row = c.execute("SELECT mid, provider_iv FROM quotes").fetchall()
    assert [tuple(r) for r in row] == [(pytest.approx(3.1), .2)]


# ---- analytics

def test_call_and_put_iv_agree_at_the_money(con):
    m = Market(con, "DEMO")
    df = m.chain(m.dates[-1])
    atm = df[(df["dte"] > 20) & ((df["strike"] / m.spots[m.dates[-1]] - 1).abs() < .02)]
    wide = atm.pivot(index=["expiry", "strike"], columns="type", values="iv")
    assert (wide["C"] - wide["P"]).abs().max() < .005


def test_gex_sign_units_and_flip():
    def one(kind, oi, k):
        return {"strike": k, "type": kind, "is_call": kind == "C", "t": 30 / 365, "dte": 30, "r": 0., "q": 0.,
                "iv": .2, "oi": oi}
    g = analytics.gamma_exposure(pd.DataFrame([one("C", 1000, 100.)]), 100.)
    # shares dealers trade per 1% move = gamma * OI * 100 * $1; dollars = that * spot
    assert g["net_gex"] == pytest.approx(float(pricing.gamma(100., 100., 30 / 365, 0, 0, .2)) * 1000 * 100 * 1 * 100)
    both = analytics.gamma_exposure(pd.DataFrame([one("C", 1000, 105.), one("P", 1000, 95.)]), 100.)
    assert both["flip"] == pytest.approx(100, abs=.5)
    assert (both["call_wall"], both["put_wall"]) == (105, 95)


def test_iv_rank_has_no_lookahead(con):
    full = analytics.vol_history(con, "DEMO")
    cut = full["date"].iloc[90]
    part = analytics.vol_history(con, "DEMO", cut)
    assert part["iv_rank"].iloc[-1] == full["iv_rank"].iloc[90]


# ---- trades

def test_spread_risk_graph(con):
    m = Market(con, "DEMO")
    d = m.dates[10]
    legs = portfolio.fill_legs(m, d, resolve(m, d, TEMPLATES["bull_put_spread"][1], 30), 0)
    p = risk.analyze(m, d, [], legs)
    credit = -sum(l["qty"] * l["price"] for l in legs) * 100
    width = (legs[0]["strike"] - legs[1]["strike"]) * 100
    assert p["max_profit"] == pytest.approx(credit)
    assert p["max_loss"] == pytest.approx(credit - width)
    assert p["breakevens"] == [pytest.approx(legs[0]["strike"] - credit / 100, abs=.01)]
    assert p["pnl"] == pytest.approx(0, abs=.01)  # filled at mid, so flat right now
    assert .5 < p["prob"] < 1
    call = portfolio.fill_legs(m, d, resolve(m, d, TEMPLATES["long_call"][1], 30), 0)
    up = risk.analyze(m, d, [], call, iv_shift=.05)
    assert up["max_profit"] is None
    i = up["x"].index(up["spot"])
    assert up["scenario"][i] - up["today"][i] == pytest.approx(5 * up["greeks"]["vega"], rel=.05)
    later = risk.analyze(m, d, [], call, days=999)
    assert later["when"] == later["front"] and later["scenario"] == pytest.approx(later["expiry"])


def test_adjust_roll_close_and_replay(con):
    m = Market(con, "DEMO")
    d0, d1, d2 = m.dates[10], m.dates[15], m.dates[18]
    short = resolve(m, d0, [{"type": "P", "qty": -2, "by": "delta", "value": .3}], 45)[0]
    tid = portfolio.execute(con, "DEMO", d0, [short], slippage=0, commission=1)
    view = lambda d: next(t for t in portfolio.list_trades(con, "DEMO", d) if t["id"] == tid)
    price = lambda leg, d: m.mark(leg, d)["price"]
    assert view(d0)["pnl"] == pytest.approx(-2)

    lower = {**short, "strike": short["strike"] - 10}
    roll = [{**short, "qty": 1}, {**lower, "qty": -1}]  # roll one of the two contracts down
    before = risk.analyze(m, d1, view(d1)["legs"], portfolio.fill_legs(m, d1, roll, 0), fees=2, commission=1)
    portfolio.execute(con, "DEMO", d1, roll, tid, slippage=0, commission=1)
    v = view(d1)
    assert {(l["strike"], l["qty"]) for l in v["legs"]} == {(short["strike"], -1), (lower["strike"], -1)}
    assert v["realized"] == pytest.approx(100 * (price(short, d0) - price(short, d1)))
    assert v["pnl"] == pytest.approx(200 * (price(short, d0) - price(short, d1)) - 4)
    assert before["pnl"] == pytest.approx(v["pnl"], abs=.05)  # the preview matched the result

    with pytest.raises(MarketError, match="already changed"):
        portfolio.execute(con, "DEMO", d0, roll, tid)
    portfolio.execute(con, "DEMO", d2, [{**l, "qty": -l["qty"]} for l in v["legs"]], tid, slippage=0, commission=1)
    done = view(m.dates[-1])
    assert done["status"] == "closed" and not done["legs"]
    assert portfolio.history(con, tid, m.dates[-1])[-1] == [d2, pytest.approx(done["pnl"])]
    assert len(view(d0)["legs"]) == 1  # going back in time shows the original trade
    portfolio.undo(con, tid)
    assert view(d2)["status"] == "open"
    portfolio.undo(con, tid)
    portfolio.undo(con, tid)
    assert not portfolio.list_trades(con, "DEMO", d2)


def test_expired_trade_settles_at_intrinsic(con):
    m = Market(con, "DEMO")
    d = m.dates[10]
    legs = resolve(m, d, TEMPLATES["long_straddle"][1], 7)
    portfolio.execute(con, "DEMO", d, legs, slippage=0, commission=0)
    v = portfolio.list_trades(con, "DEMO", m.dates[-1])[0]
    paid = sum(m.mark(l, d)["price"] for l in legs)
    assert v["status"] == "closed"
    assert v["pnl"] == pytest.approx(100 * (abs(m.spot_asof(legs[0]["expiry"]) - legs[0]["strike"]) - paid))


def test_first_version_positions_are_migrated(tmp_path):
    c = connect(tmp_path / "x.db")
    c.execute("CREATE TABLE positions (id INTEGER PRIMARY KEY, symbol TEXT, name TEXT, open_date TEXT, legs TEXT, "
              "open_fee REAL, close_date TEXT, close_prices TEXT, close_fee REAL)")
    leg = '[{"type":"C","qty":1,"expiry":"2026-02-20","strike":100.0,"price":5.0}]'
    c.execute("INSERT INTO positions VALUES (1,'X','a','2026-01-02',?,0.65,NULL,NULL,0)", (leg,))
    c.execute("INSERT INTO positions VALUES (2,'X','b','2026-01-02',?,0.65,'2026-01-05','[7.0]',0.65)", (leg,))
    c.commit()
    c.close()
    for _ in range(2):  # the second connection must not migrate again
        c = connect(tmp_path / "x.db")
    assert [(t["qty"], t["price"], t["fee"]) for t in portfolio.transactions(c, 2)] == [(1, 5, .65), (-1, 7, .65)]
    assert len(portfolio.transactions(c, 1)) == 1
    # An old version running alongside creates its table again and adds a position.
    c.execute("CREATE TABLE positions AS SELECT * FROM positions_v1 WHERE id=1")
    c.commit()
    c = connect(tmp_path / "x.db")
    assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 3
    assert c.execute("SELECT COUNT(*) FROM positions_v1").fetchone()[0] == 3


@pytest.mark.skipif(not shutil.which("cc"), reason="no C compiler")
def test_launcher_runs_the_app_from_its_folder(tmp_path):
    root = tmp_path / 'odd "name"'
    (root / "data").mkdir(parents=True)
    (root / "requirements.txt").touch()
    fake = root / "python"
    fake.write_text('#!/bin/sh\necho "$PWD|$*"\nexit 7\n')
    fake.chmod(0o755)
    (tmp_path / "l.c").write_text(desktop.launcher_source(root, fake))
    subprocess.run(["cc", "-Wall", "-Werror", "-o", tmp_path / "run", tmp_path / "l.c"], check=True)
    assert subprocess.run([tmp_path / "run"]).returncode == 7
    assert (root / "data" / "app.log").read_text().strip() == f"{root.resolve()}|-m ots app"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
def test_mac_app_is_signed(tmp_path):
    app = desktop.install(tmp_path)
    subprocess.run(["codesign", "--verify", app], check=True)
    assert (app / "Contents" / "Resources" / "icon.icns").read_bytes()[:4] == b"icns"


def test_window_server_starts(monkeypatch, dbfile):
    import urllib.request
    monkeypatch.setenv("OTS_DB", str(dbfile))
    server, url = desktop.start_server()
    assert urllib.request.urlopen(url + "/api/strategies").status == 200
    server.should_exit = True


# ---- backtest

@pytest.mark.parametrize("name", TEMPLATES)
def test_every_template_runs_and_reconciles(con, name):
    r = backtest.run(con, "DEMO", TEMPLATES[name][1], dte=30, exit_dte=7)
    assert r["trades"], r["skipped"]
    assert sum(t["pnl"] for t in r["trades"]) == pytest.approx(r["stats"]["total_pnl"])


def test_costs_reduce_pnl_and_filters_block(con):
    legs = TEMPLATES["short_strangle"][1]
    opts = dict(dte=30, profit_target=None, stop_loss=None)
    free = backtest.run(con, "DEMO", legs, slippage=0, commission=0, **opts)
    paid = backtest.run(con, "DEMO", legs, slippage=1, commission=1, **opts)
    assert paid["stats"]["total_pnl"] < free["stats"]["total_pnl"]
    none = backtest.run(con, "DEMO", legs, dte=30, min_iv_rank=0, end=Market(con, "DEMO").dates[40])
    assert not none["trades"] and none["skipped"] == {"IV rank not available yet": 40}


# ---- margin

def _o(type_, qty, strike, expiry="2026-02-20"):
    return {"type": type_, "qty": qty, "strike": strike, "expiry": expiry}


SHARES = {"type": "S", "qty": 1, "strike": None, "expiry": None}


@pytest.mark.parametrize("legs, prices, want", [
    ([_o("C", 1, 100)], [3], 300),                                              # a long option costs its value
    ([_o("P", -1, 90)], [1], 1000),                                             # 20% - 10 out of the money
    ([_o("P", -1, 80)], [.2], 800),                                             # floor: 10% of the strike
    ([_o("C", -1, 130)], [.2], 1000),                                           # floor: 10% of the price
    ([_o("P", -1, 5)], [.01], 50),                                              # floor beats cash-secured 4.99
    ([_o("P", -1, 95), _o("P", 1, 90)], [2, 1], 400),                           # credit spread: width less credit
    ([_o("P", -1, 95), _o("P", 1, 40)], [2, .1], 1500 + 10),                    # naked is cheaper than the wide spread
    ([_o("C", 1, 100), _o("C", -1, 105)], [3, 1], 200),                         # debit spread: the debit
    ([_o("P", 1, 85), _o("P", -1, 90), _o("C", -1, 110), _o("C", 1, 115)], [.5, 1, 1, .5], 400),  # condor: one side
    ([_o("C", 1, 95), _o("C", -2, 100), _o("C", 1, 105)], [7, 4, 2], 100),      # butterfly: the debit
    ([_o("P", -1, 95), _o("C", -1, 110)], [2, 1], 1500),                        # strangle: the larger side
    ([_o("C", -1, 100), _o("C", 1, 100, "2026-03-20")], [3, 5], 200),           # calendar: the debit
    ([_o("C", -1, 100, "2026-03-20"), _o("C", 1, 100)], [5, 3], 2000 + 300),    # the long ends first: no cover
    ([_o("C", -2, 105), _o("C", 1, 100)], [1, 3], 1500 + 200),                  # one covered, one uncovered
    ([SHARES, _o("C", -1, 105)], [100, 1], 4900),                               # covered call: half the shares
    ([SHARES, _o("C", -1, 90)], [100, 11], 5000 + 500 - 1100),                  # shares count only up to the strike
    ([{**SHARES, "qty": -1}, _o("P", -1, 95)], [100, 1], 4900),
])
def test_strategy_margin(legs, prices, want):
    assert margin.regt(legs, 100, prices, .20) == pytest.approx(want)
    scaled = [{**l, "qty": l["qty"] * 7} for l in legs]
    assert margin.regt(scaled, 100, prices, .20) == pytest.approx(want * 7)


def test_portfolio_margin():
    m = {"iv": .2, "r": 0.0, "q": 0.0}
    day, span = "2026-01-21", (-.15, .15)
    leg = _o("P", -1, 95)
    price = lambda s: float(pricing.price(s, 95, 30 / 365, 0, 0, .2, False))
    assert margin.portfolio([leg], 100, [m], day, span) == pytest.approx(100 * (price(85) - price(100)))
    assert margin.portfolio([_o("P", -1, 20)], 100, [m], day, span) == 37.5
    assert margin.portfolio([SHARES], 100, [m], day, span) == pytest.approx(1500)
    assert margin.stress_range("SPX") == margin.stress_range("SPY") == (-.08, .06)
    assert margin.stress_range("RUT") == (-.10, .10) and margin.stress_range("VIX") is None
    assert (margin.default_rate("SPXW"), margin.default_rate("SPY")) == (.15, .20)


def test_margin_in_backtest(con):
    specs = TEMPLATES["short_put"][1]
    rich = backtest.run(con, "DEMO", specs, capital=1_000_000)
    assert len(rich["margin"]) == len(rich["dates"]) and rich["stats"]["short_days"] == 0
    assert rich["stats"]["peak_margin"] > rich["trades"][0]["margin"] > 0
    assert rich["margin"][-1] == 0  # everything is closed on the last day
    one = rich["trades"][0]["margin"]
    tight = backtest.run(con, "DEMO", specs, capital=one * 1.5)
    assert tight["skipped"]["Not enough capital for the margin"] and 0 < len(tight["trades"]) < len(rich["trades"])
    assert not backtest.run(con, "DEMO", specs, capital=one / 2)["trades"]
    low = backtest.run(con, "DEMO", specs, capital=1_000_000, margin="portfolio")
    assert [t["pnl"] for t in low["trades"]] == [t["pnl"] for t in rich["trades"]]
    assert low["stats"]["avg_margin"] != rich["stats"]["avg_margin"]


def test_margin_of_a_spread_on_the_risk_graph(con):
    m = Market(con, "DEMO")
    d = m.dates[10]
    legs = portfolio.fill_legs(m, d, resolve(m, d, TEMPLATES["bull_put_spread"][1], 30), 0)
    p = risk.analyze(m, d, [], legs)
    assert margin.position(m, d, legs)["regt"] == pytest.approx(-p["max_loss"])
    naked = risk.analyze(m, d, [], legs[:1])["slices"]
    assert naked[0]["margin"] > naked[5]["margin"] > naked[-1]["margin"]  # a fall raises a short put's margin


def test_candles_never_show_the_future(tmp_path, monkeypatch):
    monkeypatch.setenv("OTS_DB", str(tmp_path / "c.db"))
    c, api = connect(tmp_path / "c.db"), TestClient(__import__("ots.api", fromlist=["app"]).app)
    days = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=10)]
    ranges.save(c, "CNDL", [(d, 10 + i, 12 + i, 9 + i, 11 + i) for i, d in enumerate(days)])
    get = lambda date, n=63: api.get("/api/bars/CNDL", params={"date": date, "days": n}).json()
    assert get(days[4])[-1] == [days[4], 14, 16, 13, 15] and len(get(days[4])) == 5
    assert get(days[4] + " 11:00")[-1][0] == days[3]  # that day's high and low are not known yet
    assert [b[0] for b in get(days[9], 3)] == days[7:]
    assert api.get("/api/bars/NONE", params={"date": days[0]}).json() == []


# ---- whole portfolio

@pytest.fixture()
def two_symbols(tmp_path, dbfile):
    """DEMO under two names, so that one trade can sit in each."""
    path = tmp_path / "two.db"
    shutil.copy(dbfile, path)
    c = connect(path)
    c.execute("DELETE FROM transactions")
    c.execute("DELETE FROM trades")
    for table in ("quotes", "daily", "underlying"):
        names = [r["name"] for r in c.execute(f"PRAGMA table_info({table})") if r["name"] != "symbol"]
        c.execute(f"INSERT INTO {table} (symbol,{','.join(names)}) SELECT 'TWIN',{','.join(names)} FROM {table} WHERE symbol='DEMO'")
    c.commit()
    d = Market(c, "DEMO").dates[60]
    for symbol, name, dte in (("DEMO", "bull_put_spread", 30), ("TWIN", "long_call", 45)):
        portfolio.execute(c, symbol, d, resolve(Market(c, symbol), d, TEMPLATES[name][1], dte), name=name, slippage=0, commission=0)
    return c, d


def test_portfolio_adds_up_to_its_trades(two_symbols):
    c, d = two_symbols
    p = combined.analyze(c, d, iv_shift=.03)
    at = p["x"].index(0.0)
    assert p["today"][at] == pytest.approx(0, abs=1e-6)  # measured from now
    assert np.allclose(p["scenario"], np.sum([t["scenario"] for t in p["trades"]], axis=0))
    spread = next(t for t in p["trades"] if t["symbol"] == "DEMO")
    m = Market(c, "DEMO")
    held = portfolio.list_trades(c, "DEMO", d)[0]
    alone = risk.analyze(m, d, held["legs"], [], days=p["days"], iv_shift=.03)
    for pct in (-10, 5):  # the same trade on its own risk graph
        mine = spread["slices"][combined.SLICES.index(pct)]
        assert mine == pytest.approx(next(s["scenario"] for s in alone["slices"] if s["pct"] == pct) - alone["pnl"], abs=.01)
    assert p["regt"] == pytest.approx(sum(s["regt"] for s in p["symbols"]))
    row = p["grid"]["values"][combined.GRID_SHIFTS.index(0)]
    flat = combined.analyze(c, d)
    assert row[combined.GRID_MOVES.index(5)] == pytest.approx(flat["slices"][combined.SLICES.index(5)]["scenario"])
    tiny = combined.analyze(c, d, days=0, width=.001)
    assert tiny["today"][-1] == pytest.approx(tiny["sums"]["one_pct"] * .1, rel=.02)


def test_portfolio_without_a_trade_and_with_betas(two_symbols):
    c, d = two_symbols
    both = combined.analyze(c, d, days=5)
    call = next(t for t in both["trades"] if t["symbol"] == "TWIN")
    rest = combined.analyze(c, d, days=5, exclude=[call["id"]])
    assert np.allclose(np.array(both["scenario"]) - rest["scenario"], call["scenario"])
    assert rest["regt"] < both["regt"] and len(rest["trades"]) == 2
    assert next(s for s in rest["symbols"] if s["symbol"] == "TWIN")["regt"] == 0
    twice = combined.analyze(c, d, days=5, betas={"TWIN": 2.0})
    fast = next(t for t in twice["trades"] if t["symbol"] == "TWIN")["slices"]
    assert fast[combined.SLICES.index(5)] == pytest.approx(call["slices"][combined.SLICES.index(10)])
    assert combined.analyze(c, d, exclude=[t["id"] for t in both["trades"]])["regt"] == 0
    assert combined.analyze(c, Market(c, "DEMO").dates[0])["trades"] == []


def test_portfolio_uses_the_last_prices_of_a_symbol_without_data(two_symbols):
    c, d = two_symbols
    c.execute("DELETE FROM daily WHERE symbol='TWIN' AND date>?", (d,))
    later = Market(c, "DEMO").dates[63]
    seen = {s["symbol"]: s for s in combined.analyze(c, later)["symbols"]}
    assert (seen["TWIN"]["as_of"], seen["TWIN"]["old"], seen["DEMO"]["old"]) == (d, True, False)


def test_beta_is_recovered(fresh):
    rng, days = np.random.default_rng(1), [d.date().isoformat() for d in pd.bdate_range("2025-01-02", periods=300)]
    market = np.exp(np.cumsum(rng.normal(0, .01, 300)))
    own = np.exp(1.5 * np.log(market) + np.cumsum(rng.normal(0, .002, 300)))
    for symbol, closes in (("SPX", market * 6000), ("AAA", own * 50)):
        ranges.save(fresh, symbol, [(d, p, p, p, p) for d, p in zip(days, map(float, closes))])
    assert combined.beta(fresh, "AAA", days[-1]) == pytest.approx(1.5, abs=.06)
    assert combined.beta(fresh, "SPY", days[-1]) == 1 and combined.beta(fresh, "AAA", days[40]) is None


# ---- event calendar

@pytest.fixture()
def fresh(tmp_path):
    return connect(tmp_path / "events.db")


def test_built_in_dates_are_plausible():
    for name, dates in (("fomc", events.FOMC), ("cpi", events.CPI), ("jobs", events.JOBS)):
        assert dates == sorted(set(dates)), name
        assert all(dt.date.fromisoformat(d).weekday() < 5 for d in dates), name
        assert events.START <= dates[0] and dates[-1] <= events.END
    assert all(dt.date.fromisoformat(d).weekday() == 2 for d in events.FOMC)
    assert len(events.FOMC) == 24
    opex = {e["date"]: e["name"] for e in events.BUILT_IN if e["kind"] == "opex"}
    assert len(opex) == 36 and opex["2026-06-18"] == "Quarterly expiration" and "2026-06-19" not in opex


def test_events_respect_the_time_of_day(fresh):
    on = lambda moment: [e["kind"] for e in events.between(fresh, "SPX", moment, "2026-01-28")]
    assert on("2026-01-28 13:30") == ["fomc"] and on("2026-01-28 14:30") == [] and on("2026-01-28") == []
    assert events.between(fresh, "SPX", "2026-01-27", "2026-01-28 10:00")[0]["name"] == "Fed decision"


def test_dividends_belong_to_their_symbol_and_warn(fresh, monkeypatch):
    replies = {"dividends": {"results": [{"ex_dividend_date": "2099-03-19", "cash_amount": 1.888834},
                                         {"ex_dividend_date": "2026-03-20", "cash_amount": None}]},
               "splits": {"results": [{"execution_date": "2099-01-05", "split_from": 1, "split_to": 4}]},
               "marketstatus": [{"date": "2099-12-24", "exchange": x, "name": "Christmas", "status": "early-close"}
                                for x in ("NYSE", "NASDAQ")]}
    asked = []
    monkeypatch.setattr(providers, "massive_get", lambda url: asked.append(url) or next(v for k, v in replies.items() if k in url))
    for _ in range(2):  # a second update replaces the first
        assert providers.download_events(fresh, "SPY") == 3
    found = events.between(fresh, "SPY", "2099-01-01", "2099-12-31")
    assert [e["name"] for e in found] == ["Split 4 for 1", "Ex-dividend, 1.89 a share", "Early close: Christmas"]
    asked.clear()
    assert providers.download_events(fresh, "SPX") == 1 and len(asked) == 1  # an index has no dividends
    assert [e["kind"] for e in events.between(fresh, "SPX", "2099-01-01", "2099-12-31")] == ["early"]
    leg = lambda type_, qty, expiry: {"type": type_, "qty": qty, "strike": 700.0, "expiry": expiry}
    warn = lambda *l: len(events.warnings(found, l, "2099-03-01"))
    assert warn(leg("C", -1, "2099-03-19")) == 1
    assert warn(leg("C", -1, "2099-03-18"), leg("C", 1, "2099-04-17"), leg("P", -1, "2099-04-17")) == 0


def test_event_files(fresh):
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nDTSTART;TZID=US-Eastern:20270205T083000\r\nSUMMARY:Employment Situ\r\n ation\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART:20270309T133000Z\r\nSUMMARY:Employment Situation for February 2027\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nDTSTART:20270210T133000Z\r\nSUMMARY:Real Earnings\r\nEND:VEVENT\r\nEND:VCALENDAR")
    for _ in range(2):
        assert events.import_file(fresh, ics) == 2
    jobs = [(e["date"], e["time"], e["source"]) for e in events.between(fresh, "SPX", "2027-01-01", "2027-04-30") if e["kind"] == "jobs"]
    assert jobs == [("2027-01-08", "08:30", "BLS"), ("2027-02-05", "08:30", "BLS file"), ("2027-03-09", "08:30", "BLS file"),
                    ("2027-04-02", "08:30", "BLS")]  # the listed 5 March gave way to the file's 9 March
    own = "date,name,kind,symbol\n2027-01-28,Apple results,earnings,aapl\n2027-02-01,Vote,,\n"
    assert events.import_file(fresh, own) == 2 and events.import_file(fresh, own) == 0
    kinds = lambda s: [e["kind"] for e in events.between(fresh, s, "2027-01-27", "2027-02-01")]
    assert kinds("AAPL") == ["earnings", "other"] and kinds("SPX") == ["other"]
    with pytest.raises(MarketError, match="Line 2"):
        events.import_file(fresh, "date,name\n01/28/2027,x\n")


def test_own_events_over_http(dbfile, monkeypatch, con):
    monkeypatch.setenv("OTS_DB", str(dbfile))
    c = TestClient(__import__("ots.api", fromlist=["app"]).app)
    d = Market(con, "DEMO").dates[60]
    q = {"symbol": "DEMO", "date": d}
    assert c.post("/api/events", json={"date": d, "name": "Vote", "symbol": "DEMO"}).json() == {"added": 1}
    own = c.get("/api/events", params=q).json()["own"]  # listed even though it is already past
    assert [e["name"] for e in own] == ["Vote"]
    c.delete(f"/api/events/{own[0]['id']}")
    assert c.get("/api/events", params=q).json()["own"] == []


def test_event_days_are_compared_with_the_usual_range(fresh):
    days = [d.date().isoformat() for d in pd.bdate_range("2025-01-02", "2025-12-31")]
    ranges.save(fresh, "Z", [(d, 100, 103 if d in events.FOMC else 101, 99, 100) for d in days])
    got = {m["name"]: m for m in events.moves(fresh, "Z", days[-1])}
    assert got["Fed decision"]["ratio"] > 1.8 and got["Days without Fed, CPI or jobs"]["ratio"] < 1
    assert got["Fed decision"]["days"] == sum(d >= days[45] for d in events.FOMC if d < "2026")


def test_backtest_avoids_events(con):
    specs = TEMPLATES["short_put"][1]
    dates = [d for d in Market(con, "DEMO").dates if d >= events.START]
    run = lambda **kw: backtest.run(con, "DEMO", specs, start=dates[0], every=1, max_open=100, capital=1e9, **kw)
    r = run(avoid="fomc", avoid_days=5)
    entries = [t["entry"] for t in r["trades"]]
    assert entries and r["skipped"]["Fed decision coming up"]
    gap = lambda a, b: (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days
    assert not [e for e in entries for f in events.FOMC if 0 < gap(e, f) <= 5]
    assert len(run()["trades"]) > len(entries)
    with pytest.raises(MarketError, match="known from"):
        events.blocker(con, "DEMO", "2024-12-31", "major", 3)


# ---- ATR and exposure

def test_atr_counts_gaps_and_ignores_the_future(tmp_path):
    c = connect(tmp_path / "a.db")
    days = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=5)]
    assert ranges.save(c, "Z", [(days[0], 10, 11, 9, 10), (days[1], 14, 15, 13, 14), (days[2], 14, 14.5, 13.5, 14),
                                (days[3], 14, 64, 14, 20), (days[4], 1, 0, 0, 0)]) == 4  # the empty bar is dropped
    assert ranges.atr(c, "Z", days[2], 3) == pytest.approx((2 + 5 + 1) / 3)  # a gap up from 10 to 15 counts in full
    assert ranges.atr(c, "Z", days[3] + " 12:00", 3) == ranges.atr(c, "Z", days[2], 3)  # that day's high is unknown
    assert ranges.atr(c, "Z", days[1], 3) is None


def test_atr_history_counts():
    up = pd.DataFrame({"close": np.arange(100.0, 140), "high": np.arange(100.5, 140), "low": np.arange(99.5, 139),
                       "tr": 1.0})
    past, n = ranges.beyond(up, 10, 5, [-1, 4, 5, 6])  # rises exactly one ATR a day
    assert n == 40 - 5 - 9
    assert past == {-1: (0, 0), 4: (1, 1), 5: (1, 1), 6: (0, 0)}
    assert ranges.beyond(up, 10, 60, [1]) == ({}, 0)


def test_atr_as_volatility_recovers_the_true_one():
    rng, sd = np.random.default_rng(3), .16 / np.sqrt(252)
    paths = np.cumsum(rng.normal(0, sd / np.sqrt(2000), (1500, 2000)), axis=1)
    atr = (np.maximum(paths.max(axis=1), 0) - np.minimum(paths.min(axis=1), 0)).mean()
    assert atr / ranges.RANGE_PER_SD * np.sqrt(252) == pytest.approx(.16, rel=.05)


@pytest.fixture()
def with_bars(con, raw):
    ranges.save(con, "DEMO", demo.bars(raw))
    yield con
    con.execute("DELETE FROM bars")
    con.commit()


def test_atr_levels_and_strikes(with_bars):
    m = Market(with_bars, "DEMO")
    d = m.dates[100]
    r = ranges.analyze(m, d)
    assert r["days"] == 45 and r["last_date"] == d and r["channel"][-1][0] == d
    for l in r["levels"]:
        assert l["price"] == pytest.approx(r["spot"] + l["k"] * r["atr"])
        if l["strike"]:
            assert abs(l["strike"] - l["price"]) <= r["atr"] / 2 and (l["type"] == "C") == (l["k"] > 0)
    calls = [l["implied"] for l in r["levels"] if l["k"] > 0 and "implied" in l]
    assert calls == sorted(calls, reverse=True) and calls[0] < .5
    legs = resolve(m, d, [{"type": "P", "qty": -1, "by": "atr", "value": 3}, {"type": "C", "qty": -1, "by": "atr", "value": 3}], 30)
    assert [(l["strike"] - r["spot"]) / r["atr"] for l in legs] == pytest.approx([-3, 3], abs=.5)
    assert backtest.run(with_bars, "DEMO", [{"type": "P", "qty": -1, "by": "atr", "value": 3}], dte=30)["trades"]
    with pytest.raises(MarketError, match="ATR needs"):
        resolve(m, m.dates[10], [{"type": "P", "qty": -1, "by": "atr", "value": 3}], 30)


def test_exposure_map(con):
    m = Market(con, "DEMO")
    d = m.dates[60]
    df, spot = m.chain(d), m.spots[d]
    g = analytics.exposure_map(df, spot)
    assert g["net"] == pytest.approx(analytics.gamma_exposure(df, spot)["net_gex"])
    assert np.shape(g["values"]) == (len(g["expiries"]), len(g["strikes"])) and .95 < g["shown"] <= 1
    assert g["strikes"][0] < spot < g["strikes"][-1]
    one = df[(df["type"] == "C") & (df["dte"] > 20)].assign(gap=lambda x: (x["strike"] - spot * 1.05).abs()).nsmallest(1, "gap")
    k, t, r, q, iv, oi = (float(one[c].iloc[0]) for c in ("strike", "t", "r", "q", "iv", "oi"))
    delta = lambda t, iv: float(pricing.greeks(spot, k, t, r, q, iv, True)["delta"])
    net = lambda name: analytics.exposure_map(one, spot, name)["net"]
    assert net("vanna") == pytest.approx((delta(t, iv + .01) - delta(t, iv)) * oi * 100 * spot, rel=.05)
    assert net("charm") == pytest.approx((delta(t - 1 / 365, iv) - delta(t, iv)) * oi * 100 * spot)
    assert net("oi") == oi
    put = analytics.exposure_map(one.assign(type="P", is_call=False), spot)["net"]
    assert put == pytest.approx(-net("gamma"))


def test_bars_come_from_theta_then_massive(tmp_path, monkeypatch):
    c, asked = connect(tmp_path / "b.db"), []
    monkeypatch.setattr(providers, "last_complete_day", lambda: dt.date(2026, 12, 22))
    monkeypatch.setattr(providers, "configured", lambda: {"theta": True, "massive": True})

    class Client:
        def index_history_eod(self, symbol, start_date, end_date):
            asked.append((symbol, start_date))
            return pd.DataFrame({"created": [f"{start_date} 17:15:06-05:00"], "open": [1.], "high": [3.], "low": [1.], "close": [2.]})

        def stock_history_eod(self, **kw):
            raise RuntimeError("no plan")
    monkeypatch.setattr(providers, "massive_get", lambda url: {"results": [
        {"t": dt.datetime(2026, 12, 21, 5, tzinfo=dt.timezone.utc).timestamp() * 1000, "o": 5, "h": 7, "l": 4, "c": 6}]})
    assert providers.download_bars(c, "SPXW", Client()) == len(asked) > 20 and asked[0][0] == "SPX"
    assert c.execute("SELECT COUNT(*) FROM bars WHERE symbol='SPXW'").fetchone()[0] == len(asked)
    assert providers.download_bars(c, "SPY", Client()) == 1
    assert c.execute("SELECT date, high FROM bars WHERE symbol='SPY'").fetchone()[:] == ("2026-12-21", 7)


def test_prices_stop_where_the_plan_does(tmp_path, monkeypatch):
    c, floor, asked = connect(tmp_path / "f.db"), dt.date(2023, 1, 1), []
    monkeypatch.setattr(providers, "last_complete_day", lambda: dt.date(2026, 12, 22))
    monkeypatch.setattr(providers, "configured", lambda: {"theta": True, "massive": False})

    class Client:
        error = "index history requires a STANDARD subscription"

        def index_history_eod(self, symbol, start_date, end_date):
            asked.append(start_date)
            if start_date < floor:
                raise RuntimeError(self.error)
            days = [d.date() for d in pd.bdate_range(start_date, end_date)]
            return pd.DataFrame({"created": [f"{d} 17:15:06-05:00" for d in days], **{k: 2. for k in ("open", "high", "low", "close")}})
    monkeypatch.setattr(providers, "_theta", lambda call, **kw: _refusing(call, **kw))

    def _refusing(call, **kw):
        try:
            return call(**kw)
        except RuntimeError as e:
            raise providers.ProviderError(str(e))
    span = lambda: c.execute("SELECT MIN(date), MAX(date), COUNT(*) FROM bars").fetchone()[:]
    c.execute("INSERT INTO daily (symbol, date, spot) VALUES ('SPXW', '2026-09-23', 2)")
    providers.download_bars(c, "SPXW", Client())
    assert span()[0] == "2024-12-24"
    c.execute("INSERT INTO daily (symbol, date, spot) VALUES ('SPXW', '2022-12-01', 2)")  # older options arrive
    assert providers.download_bars(c, "SPXW", Client()) > 400
    low, high, n = span()
    assert low == "2023-01-02" and high == "2026-12-22" and n == len(pd.bdate_range(low, high))
    asked.clear()
    assert providers.download_bars(c, "SPXW", Client()) == 0 and len(asked) <= 2  # New Year's Day, then refused without an error
    closes = providers.theta_closes(Client(), "SPXW", dt.date(2022, 12, 1), dt.date(2023, 3, 1))
    assert "2023-02-15" in closes and min(closes) == "2023-01-02"
    Client.error = "connection lost"
    with pytest.raises(providers.ProviderError, match="connection lost"):  # a fault is not the end of the plan
        providers.theta_closes(Client(), "SPXW", dt.date(2022, 12, 1), dt.date(2023, 3, 1))


def test_price_file_with_highs_gives_bars(tmp_path):
    c = connect(tmp_path / "p.db")
    import_file(c, csv("date,open,high,low,close\n2026-01-05,1,3,1,2\n"), "Z")
    assert c.execute("SELECT high, low, close FROM bars").fetchone()[:] == (3, 1, 2)


def test_every_panel_has_help():
    import re
    static = desktop.ROOT / "ots" / "static"
    keys = set(re.findall(r'^  "([^"]+)": \["', (static / "help.js").read_text(encoding="utf-8"), re.M))
    used = set()
    for name in ("app", "explorer", "portfolio", "range", "calendar"):
        text = (static / f"{name}.js").read_text(encoding="utf-8")
        used |= set(re.findall(r'card\("([^"]+)"', text)) | set(re.findall(r'card\(\[.*?, "([^"]+)"\],', text))
    assert used - keys == {"Something went wrong"}
    assert keys - used == {"New trade", "Adjustment"}  # chosen by a condition


# ---- API

def test_api(dbfile, monkeypatch, con):
    monkeypatch.setenv("OTS_DB", str(dbfile))
    api = TestClient(__import__("ots.api", fromlist=["app"]).app)
    s = api.get("/api/symbols").json()[0]
    q = {"symbol": "DEMO", "date": s["dates"][80]}
    for path in ("chain", "vol", "gex", "trades", "exposure", "range", "events"):
        assert api.get(f"/api/{path}", params=q).status_code == 200, path
    legs = api.post("/api/resolve", json={**q, "strategy": "iron_condor", "dte": 30}).json()
    assert api.post("/api/analyze", json={**q, "legs": legs, "days": 5}).json()["max_loss"] < 0
    tid = api.post("/api/trades", json={**q, "legs": legs}).json()["id"]
    whole = api.post("/api/portfolio", json={"date": q["date"], "betas": {"DEMO": 1.2}}).json()
    assert [t["id"] for t in whole["trades"]] == [tid] and whole["worst"]["pnl"] < 0
    undo_all = [{**l, "qty": -l["qty"]} for l in legs]
    assert api.post("/api/analyze", json={**q, "legs": undo_all, "trade_id": tid}).json()["span"] == 0
    assert api.post("/api/trades", json={**q, "legs": undo_all, "trade_id": tid}).status_code == 200
    assert api.get(f"/api/trades/{tid}/history", params=q).json()
    assert api.post("/api/trades", json={**q, "legs": [{"type": "C", "qty": 1}]}).status_code == 400
    assert api.get("/api/chain", params={**q, "date": "1999-01-01"}).status_code == 400
    assert api.post("/api/backtest", json={"symbol": "DEMO", "legs": [{"type": "S", "qty": 1}]}).status_code == 400
    assert "<title>" in api.get("/").text


# ---- providers

class FakeTheta:
    """Serves demo chains in the shape of Theta's v3 responses."""
    def __init__(self, raw):
        self.raw, self.calls = raw, []

    def _day(self, symbol, start_date, end_date, expiration, max_dte):
        assert start_date == end_date and expiration == "*"
        d = self.raw[self.raw["quote_date"] == start_date.isoformat()]
        if d.empty:
            raise type("NoDataFoundError", (Exception,), {})()
        return d.assign(right=d["option_type"].map({"C": "CALL", "P": "PUT"}))

    def option_history_eod(self, **kw):
        self.calls.append(kw["start_date"])
        return self._day(**kw)[["expiration", "strike", "right", "bid", "ask", "volume"]]

    def option_history_open_interest(self, **kw):
        return self._day(**kw)[["expiration", "strike", "right", "open_interest"]].iloc[::-1]

    def stock_history_eod(self, symbol, start_date, end_date):
        d = self.raw.drop_duplicates("quote_date")
        return pd.DataFrame({"created": pd.to_datetime(d["quote_date"] + " 17:15"), "close": d["underlying_price"]})


def test_theta_download_matches_file_import_and_resumes(tmp_path, raw, con):
    c, days = connect(tmp_path / "x.db"), sorted(raw["quote_date"].unique())[:6]
    fake = FakeTheta(raw[raw["quote_date"].isin(set(days) - {days[2]})])  # days[2] acts as a holiday
    ask = lambda end: providers.download_theta(c, "demo", dt.date.fromisoformat(days[0]), dt.date.fromisoformat(end),
                                               client=fake)
    assert ask(days[3])["days"] == 3
    assert ask(days[5])["days"] == 2
    assert fake.calls.count(dt.date.fromisoformat(days[0])) == 1
    q = "SELECT * FROM daily WHERE date=?"
    assert tuple(c.execute(q, (days[5],)).fetchone()) == pytest.approx(tuple(con.execute(q, (days[5],)).fetchone()))


def test_one_day_is_found_by_date_not_by_reading_every_quote(con):
    """Left to itself SQLite reads all of a symbol's rows: half a second a step over a few years of SPXW."""
    seen, date = [], con.execute("SELECT MAX(date) FROM daily").fetchone()[0]
    con.set_trace_callback(seen.append)
    df = analytics.load_day(con, "DEMO", date)
    intraday._open_interest(con, "DEMO", date + " 10:00", df)
    con.set_trace_callback(None)
    plans = [con.execute("EXPLAIN QUERY PLAN " + q).fetchone()[3] for q in seen if "FROM quotes" in q]
    assert len(df) and len(plans) == 2 and all("quotes_by_date (symbol=? AND date=?)" in p for p in plans)


def test_theta_download_skips_holidays_with_overnight_quotes(tmp_path, raw, monkeypatch):
    c, days = connect(tmp_path / "x.db"), sorted(raw["quote_date"].unique())[:5]
    closes = {d: 100.0 for d in days[1:4] if d != days[2]}  # quotes on every day, no close on days[2]
    monkeypatch.setattr(providers, "theta_closes", lambda *a: closes)
    r = providers.download_theta(c, "demo", dt.date.fromisoformat(days[0]), dt.date.fromisoformat(days[4]),
                                 client=FakeTheta(raw[raw["quote_date"].isin(days)]))
    # Days before the first and after the last known close are kept: there the price may only be out of the plan.
    assert [d for (d,) in c.execute("SELECT date FROM daily ORDER BY 1")] == [d for d in days if d != days[2]]
    assert r["days"] == 4


class FakeIntraday(FakeTheta):
    """Adds half-hourly quotes: the day's chain, dearer by a cent at each step."""
    closes = {}

    def calendar_on_date(self, date):
        return pd.DataFrame({"type": ["open"], "close": [self.closes.get(date.isoformat(), "16:00:00")]})

    def option_history_quote(self, symbol, expiration, interval, date, max_dte, start_time, end_time):
        self.calls.append((interval, date))
        d = self._day(symbol, date, date, expiration, max_dte)
        stamps = pd.date_range(f"{date} {start_time}", f"{date} {end_time}", freq=interval.replace("m", "min"),
                               tz="America/New_York")
        return pd.concat([d.assign(timestamp=s, bid=d["bid"] + .01 * i, ask=d["ask"] + .01 * i)
                          for i, s in enumerate(stamps)])[["expiration", "strike", "right", "timestamp", "bid", "ask"]]


@pytest.fixture()
def day_trading(tmp_path, raw, monkeypatch):
    days = sorted(raw["quote_date"].unique())[:3]
    fake = FakeIntraday(raw[raw["quote_date"].isin(days)])
    fake.closes = {days[1]: "13:00:00"}
    spot = raw.drop_duplicates("quote_date").set_index("quote_date")["underlying_price"]
    monkeypatch.setattr(providers, "massive_intraday", lambda s, a, b, m: {f"{d} 10:00": spot[d] for d in days})
    c = connect(tmp_path / "i.db")
    get = lambda **kw: providers.download_intraday(c, "demo", dt.date.fromisoformat(days[0]),
                                                   dt.date.fromisoformat(days[-1]), client=fake, **kw)
    return c, days, fake, get, tmp_path / "i.db"


def test_intraday_download_short_days_and_resume(day_trading):
    c, days, fake, get, _ = day_trading
    r = get(max_dte=30)
    assert (r["days"], r["intraday_days"], r["snapshots"]) == (3, 3, 12 + 6 + 12)
    assert any("parity in 27 snapshot" in w for w in r["warnings"])  # only 10:00 had a price
    asked = len(fake.calls)
    assert get(max_dte=30)["intraday_already"] == 3 and len(fake.calls) == asked
    assert get(max_dte=60)["intraday_days"] == 3  # longer expiries are fetched again
    assert get(max_dte=30, interval="5m")["intraday_days"] == 3
    assert c.execute("SELECT max_dte FROM intraday WHERE moment=?", (days[0] + " 10:00",)).fetchone()[0] == 60
    m = Market(c, "DEMO")
    assert m.moments[:2] == [days[0] + " 09:35", days[0] + " 09:40"]
    assert m.moments.index(days[0]) == m.moments.index(days[1] + " 09:35") - 1  # the close ends the day


def test_intraday_chain_agrees_with_the_close(day_trading):
    c, days, _, get, _ = day_trading
    get()
    m = Market(c, "DEMO")
    a, b = m.chain(days[0] + " 10:00"), Market(c, "DEMO").chain(days[0])
    both = a.merge(b, on=["expiry", "strike", "type"])
    assert len(both) == len(a) > 100
    assert both["bid_x"].to_numpy() == pytest.approx(both["bid_y"].to_numpy())
    assert both["oi_x"].to_numpy() == pytest.approx(both["oi_y"].to_numpy())
    assert (both["t_x"] - both["t_y"]).to_numpy() == pytest.approx(0.25 / 365)  # six hours longer to run
    near = both[both["delta_y"].abs().between(.2, .8) & (both["dte_x"] > 20)]
    assert near["iv_x"].to_numpy() == pytest.approx(near["iv_y"].to_numpy(), abs=.004)
    stored = c.execute("SELECT * FROM intraday WHERE moment=?", (days[0] + " 10:00",)).fetchone()
    assert stored["net_gex"] == pytest.approx(analytics.gamma_exposure(a, stored["spot"])["net_gex"], rel=1e-4)


def test_trading_within_a_day(day_trading):
    c, days, _, get, path = day_trading
    get()
    at = lambda t, d=0: f"{days[d]} {t}"
    m = Market(c, "DEMO")
    legs = resolve(m, at("10:00"), TEMPLATES["bull_put_spread"][1], 20)
    cost = {"slippage": 0, "commission": 0}
    tid = portfolio.execute(c, "DEMO", at("11:00"), legs, **cost)
    assert not portfolio.list_trades(c, "DEMO", at("10:30"))
    for wrong in (at("10:30"), days[0][:8] + "01"):
        with pytest.raises(MarketError):
            portfolio.execute(c, "DEMO", wrong, legs, tid)
    long = portfolio.execute(c, "DEMO", at("10:00"), [{**legs[0], "qty": 1}], **cost)
    pnl = {t["id"]: t["pnl"] for t in portfolio.list_trades(c, "DEMO", at("12:00"))}
    assert pnl[tid] == pytest.approx(0, abs=1e-6) and pnl[long] == pytest.approx(4)  # a cent per half hour
    portfolio.execute(c, "DEMO", at("13:00"), [{**legs[0], "qty": -1}], long, **cost)
    assert [t["status"] for t in portfolio.list_trades(c, "DEMO", days[0]) if t["id"] == long] == ["closed"]
    h = portfolio.history(c, long, days[1])
    assert [d for d, _ in h][::6] == [at("10:00"), at("13:00")] and h[-1][1] == pytest.approx(6)
    assert [d for d, _ in portfolio.history(c, tid, days[0])][-2:] == [at("15:30"), days[0]]


def test_same_day_expiry_is_live_until_the_close(tmp_path):
    c, day, spot = connect(tmp_path / "z.db"), "2026-03-06", 100.0
    k, call = (a.ravel() for a in np.meshgrid(np.arange(95.0, 106), [True, False], indexing="ij"))
    for moment, hours in ((day + " 10:00", 6), (day + " 15:30", .5)):
        px = pricing.price(spot, k, hours / 24 / 365, .04, 0, .25, call)
        assert intraday.save(c, "Z", moment, pd.DataFrame({"expiry": day, "strike": k, "type": np.where(call, "C", "P"),
                                                          "bid": px, "ask": px + 1e-9}), spot)
    c.execute("INSERT INTO daily (symbol,date,spot) VALUES ('Z',?,101.5)", (day,))
    m, leg = Market(c, "Z"), {"type": "C", "expiry": day, "strike": 100.0, "qty": 1}
    early, late, end = (m.mark(leg, d) for d in (day + " 10:00", day + " 15:30", day))
    assert early["iv"] == pytest.approx(.25, abs=.005) and early["price"] > late["price"] > 0
    assert (end["source"], end["price"]) == ("settled", 1.5)
    r = risk.analyze(m, day + " 10:00", [], portfolio.fill_legs(m, day + " 10:00", [leg], 0))
    assert (r["span"], r["front"], r["when"]) == (0, day, day + " 10:00")
    assert r["max_loss"] == pytest.approx(-100 * early["price"], rel=.01) and r["move"] > 0
    assert max(np.array(r["today"]) - np.array(r["expiry"])) > 10  # time value is left at 10:00


def test_intraday_api_and_no_lookahead(day_trading, monkeypatch):
    c, days, _, get, path = day_trading
    get()
    monkeypatch.setenv("OTS_DB", str(path))
    api = TestClient(__import__("ots.api", fromlist=["app"]).app)
    assert api.get("/api/symbols").json()[0]["times"][days[1]] == ["10:00", "10:30", "11:00", "11:30", "12:00", "12:30"]
    q = {"symbol": "DEMO", "date": days[1] + " 11:00"}
    for p in ("vol", "gex"):
        assert [r[0] for r in api.get(f"/api/{p}", params=q).json()["history"]] == [days[0], q["date"]]
    assert [r[0][11:] for r in api.get("/api/gex", params=q).json()["today"]] == ["10:00", "10:30", "11:00"]
    legs = api.post("/api/resolve", json={**q, "strategy": "iron_condor", "dte": 20}).json()
    r = api.post("/api/analyze", json={**q, "legs": legs, "days": 2}).json()
    assert r["when"].endswith(" 11:00") and r["prob"] > 0
    assert api.get("/api/chain", params={**q, "date": days[1] + " 14:00"}).status_code == 400  # after an early close
    api.delete("/api/symbols/DEMO")
    assert c.execute("SELECT (SELECT COUNT(*) FROM intraday) + (SELECT COUNT(*) FROM intraday_days)").fetchone()[0] == 0


def test_stopped_intraday_day_is_not_half_saved(day_trading):
    c, _, fake, get, _ = day_trading
    stop = lambda: any(isinstance(x, tuple) for x in fake.calls)  # once the first intraday request was made
    r = get(interval="5m", cancelled=stop)
    assert r["snapshots"] == 0 and c.execute("SELECT COUNT(*) FROM intraday").fetchone()[0] == 0


def test_theta_errors_hide_credentials(monkeypatch):
    monkeypatch.setattr(providers, "ENV_FILE", "/nonexistent")
    monkeypatch.delenv("THETADATA_API_KEY", raising=False)
    monkeypatch.delenv("THETADATA_CREDENTIALS_FILE", raising=False)
    with pytest.raises(providers.ProviderError, match="THETADATA_API_KEY"):
        providers.theta_client()


def test_massive_snapshot_pages_and_import(monkeypatch, tmp_path):
    def contract(kind, bid):
        return {"details": {"ticker": f"O:XYZ260116{kind[0].upper()}00100000", "expiration_date": "2026-01-16",
                            "strike_price": 100, "contract_type": kind, "shares_per_contract": 100},
                "last_quote": {"bid": bid, "ask": bid + .2, "last_updated": 1765573200000000000},
                "open_interest": 50, "implied_volatility": .3, "underlying_asset": {"price": 101}}
    pages = {None: {"results": [contract("call", 4)], "next_url": providers.MASSIVE + "/next"},
             "/next": {"results": [contract("put", 3)]}}
    monkeypatch.setattr(providers, "massive_get", lambda url: pages["/next" if url.endswith("/next") else None])
    c = connect(tmp_path / "x.db")
    assert providers.download_massive(c, "XYZ")["quotes"] == 2
    assert c.execute("SELECT date, spot FROM daily").fetchone()[:] == ("2025-12-12", 101)


@pytest.mark.parametrize("hour", [0, 4, 5])  # midnight UTC, and midnight New York in summer and winter
def test_massive_closes_land_on_their_own_day(monkeypatch, hour):
    stamp = dt.datetime(2026, 12, 21, hour, tzinfo=dt.timezone.utc).timestamp() * 1000
    monkeypatch.setattr(providers, "massive_get", lambda url: {"results": [{"t": stamp, "c": 731.48}]})
    assert providers.massive_closes("SPY", "2026-12-21", "2026-12-21") == {"2026-12-21": 731.48}


def test_massive_key_only_goes_to_massive(monkeypatch):
    monkeypatch.setenv("MASSIVE_API_KEY", "secret")
    with pytest.raises(providers.ProviderError, match="unexpected site"):
        providers.massive_get("https://api.massive.com.evil.example/x")


def test_symbol_selects_rows_in_whole_market_files():
    _, df = normalize(pd.read_csv(csv("ticker,close,window_start\nO:SPY240216C00470000,8,1704171600000000000\n"
                                      "O:QQQ240216C00400000,9,1704171600000000000\n")), "SPY")
    assert df["strike"].tolist() == [470]
