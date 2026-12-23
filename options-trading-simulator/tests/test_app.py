import datetime as dt
import io
import shutil
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from ots import analytics, backtest, demo, desktop, portfolio, pricing, providers, risk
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


# ---- API

def test_api(dbfile, monkeypatch, con):
    monkeypatch.setenv("OTS_DB", str(dbfile))
    api = TestClient(__import__("ots.api", fromlist=["app"]).app)
    s = api.get("/api/symbols").json()[0]
    q = {"symbol": "DEMO", "date": s["dates"][80]}
    for path in ("chain", "vol", "gex", "trades"):
        assert api.get(f"/api/{path}", params=q).status_code == 200, path
    legs = api.post("/api/resolve", json={**q, "strategy": "iron_condor", "dte": 30}).json()
    assert api.post("/api/analyze", json={**q, "legs": legs, "days": 5}).json()["max_loss"] < 0
    tid = api.post("/api/trades", json={**q, "legs": legs}).json()["id"]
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
