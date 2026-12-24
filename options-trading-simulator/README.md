# Options Trading Simulator

Import historical option chains, paper-trade them day by day, and backtest strategies. It also builds
implied volatility and dealer gamma exposure from the same data. Everything runs and stays on your computer.

## Start

Needs Python 3.12 or newer for Theta Data (3.10 for everything else).

```bash
cd options-trading-simulator
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -r requirements-theta.txt -r requirements-app.txt
.venv/bin/python -m ots app
```

This opens the simulator in its own window. On a Mac, `.venv/bin/python -m ots install-app` puts a double-clickable
**Options Simulator** on the Desktop. macOS asks once for access to the project's folder;
allow it. The app runs this folder, so run the command again if you move it. Problems are logged in `data/app.log`.

To use a browser instead, run `python -m ots` and open http://127.0.0.1:8000 (`python -m ots serve --port 8010` for
another port). With no data yet, choose **Load sample data** on the Data tab to get a made-up symbol, DEMO.

## Explorer

1. Pick a date, then load a strategy or click prices in the chain. Nothing is traded yet.
2. Watch the risk graph while you change strikes, expiries and quantities, or move the date and volatility sliders.
3. **Open trade**, then step the date forward (`+1`, or the `[` and `]` keys). With intraday data loaded, choose a
   time next to the date, or step through snapshots with `◂` and `▸` (keys `,` and `.`).
4. Or press **▶ Play** (space bar): the date runs forward and the P&L is redrawn at each step. Press **Pause**, or click
   anything on the page, when you want to adjust. Playing also pauses at the last step before a contract expires.
5. The candle chart shows the price itself up to the date on screen, never later, with your strikes and adjustments on
   it. Hover over a candle for its open, high, low and close.
6. Adjust: **Close** or **Roll** a leg, or click more prices. The graph shows the result before you execute it.
   **Undo last change** takes back the latest execution. **What was done** lists every step and the P&L since.

## Portfolio

The **Portfolio** tab puts every open trade, whatever its symbol, on one graph. The horizontal axis is the percentage
move of the S&P 500, and each symbol moves by its beta times that. It shows the change from now, today and on a later
date, the total margin, which trades offset each other, and a table of price moves combined with volatility changes.
Untick a trade to see the portfolio without it. Beta is measured on daily prices where SPX or SPY history is loaded;
otherwise it is assumed to be 1, and you can set your own.

## Margin

The Explorer shows the account equity a position ties up, before you open it, and **Price slices** shows how that
grows if the price moves. Two estimates are given:

- **Reg T** (strategy margin): an uncovered short option needs 15% of the underlying's value for broad indexes and 20%
  for everything else, less the amount it is out of the money, but at least 10%. A spread needs its largest loss. For a
  short put and call, only the larger side counts. Shares need 50%. Change the percentage with **Naked margin %**.
- **Portfolio margin:** the largest loss today across a range of price moves, with IV unchanged: −8% to +6% for large
  indexes and their funds, ±10% for small caps, ±15% for the rest. Not available for VIX.

In a backtest, a trade is skipped when the account cannot cover its margin. Results show margin in use, P&L against
it, and the days the account fell short. No forced sale is simulated. Brokers can set higher requirements and change
them at any time, so check yours before trading.

## Event calendar

The **Calendar** tab lists Fed decisions, inflation (CPI) and jobs reports, dividends, holidays and expirations. The
Explorer shows which of them fall before a trade expires and warns about a short call held into an ex-dividend date.
The volatility and ATR charts mark them, and a backtest can skip entries shortly before one (**Skip entry before**).

- **Fed, CPI, jobs:** dates are built in from 2025 to 2027. Fed dates were read from federalreserve.gov. bls.gov refuses
  programs, so its dates were taken from search results; four 2027 jobs dates are marked *unconfirmed*. To replace them
  with the official file, open `bls.gov/schedule/news_release/bls.ics` in a browser and import it on the Calendar tab.
- **Dividends, splits, holidays:** from Massive, with each download or on request.
- **Earnings and anything else:** add by hand, or import a CSV with `date`, `name`, `kind` and `symbol`.

Past releases are listed on the day they came out. Some were moved by government shutdowns, so a backtest over late
2025 and early 2026 can avoid a date that was not yet known then.

## ATR and exposure maps

- **ATR** tab: the average true range over 45 trading days (adjustable), compared with implied volatility. It lists
  strikes by their distance in ATRs, with the chance options price in and how often the price really got that far.
  Backtests can place strikes the same way: set **Strike by** to *ATRs from spot*.
- **Gamma exposure → By strike and expiry:** a 3D view you can turn, or a flat map with the numbers. It also shows
  vanna (effect of a one-point rise in IV), charm (effect of one day passing) and open interest.

ATR needs daily highs and lows. They are fetched with each Theta Data download, or with **Load price history** on the
ATR tab: indexes from Theta Data, stocks from Massive (or Theta Data if your plan has stocks). A price file with
`date`, `high`, `low` and `close` works too.

## Theta Data and Massive

1. Copy `.env.example` to `.env` and paste your keys into it. Git ignores `.env`; never commit it.
2. For Theta Data, run `pip install -r requirements-theta.txt` (Python 3.12 or newer). Theta Terminal is not needed.
3. Restart the app and use **Data → Download from your provider**, or the command line:

```bash
python -m ots theta SPY --start 2025-01-01 --max-dte 90
python -m ots massive SPY
```

**Theta Data** supplies daily closing quotes and open interest. Theta lists open interest from the Value plan up.
Each day is saved as it arrives, so a stopped download resumes where it left off. Days already stored are skipped,
even if you ask for longer expiries.

**Intraday:** set **Detail** to 5, 15, 30 or 60 minutes, or add `--interval 30m` to the command. Whole chains are
saved at each time between the open and the close, for completed days only. Expect 10 to 60 seconds per day of
history, so start with a week and short expiries. SPX holds the monthly expiries; weeklies and 0DTE are under SPXW.
Index prices come from Theta Data and stock prices from Massive; without them the price is estimated from
put-call parity.

**Massive** saves the current chain only. It is also the fallback for underlying prices when your Theta plan has
none. Its options day-aggregate flat files can be imported by hand with `--symbol`, but have no bid/ask or open interest.

## Files from any provider

Import on the **Data** tab, or from the command line, which suits many or large files:

```bash
python -m ots import chains/*.csv --symbol SPY --rate 0.04
```

Files are CSV, optionally `.gz` or `.zip`. Column names are recognised automatically in three layouts:

| Layout | Needs |
|---|---|
| One row per contract | quote date, expiration, strike, call/put, and bid/ask (or mark, or last) |
| One row per strike | quote date, expiration, strike, and call and put bid/ask columns (`C_BID`, `P_BID`, ...) |
| OCC symbols | quote date, a contract symbol such as `SPY240216C00470000`, and a price |

- **Open interest** is needed for gamma exposure.
- **Underlying price** is used if present. Otherwise it is estimated from put-call parity until you import a
  price file with `date` and `close` columns.
- **Intraday files** keep the last snapshot of each day. Intraday history comes from Theta Data only.
- Prices must not be split-adjusted unless strikes are too.
- SPX and SPXW share strikes on monthly expiries. Import them as separate symbols or one overwrites the other.

If a provider's columns are not recognised, add their names to `ALIASES` or `QUOTE_FIELDS` in `ots/importer.py`.

The **?** on every panel explains, in Russian, what it shows, how to use it and where it can mislead. The texts are in
`ots/static/help.js`.

## How it works

- **Date control:** every screen shows the market as of the date at the top. Step it forward to see positions evolve.
- **Implied volatility:** Black-Scholes solved from the mid price, using each expiry's parity-implied forward.
  Your provider's IV is used only where no solution exists. American early exercise is ignored.
- **Gamma exposure:** gamma x open interest x 100 x spot² x 1%, calls positive and puts negative. This assumes
  dealers are long calls and short puts, a common convention that the data cannot confirm.
- **Trades:** fills fall between mid (0) and the far side of the market (1). Expired options settle in cash at
  intrinsic value. Contracts with no quote on a date are valued with their last known IV and marked `*`.
- **Risk graph:** IVs stay with their strikes as the price moves, and the volatility slider shifts them all equally.
  Chance of profit is at the first expiry, from a lognormal distribution with the 30-day IV.
- **Backtests:** entries, exits and fills use the same daily snapshot, so a stop can fill past its level. IV rank
  uses past data only. A trade closes in full when its first leg expires.

- **Intraday:** time to expiry counts down to 16:00 New York time on the expiry date. Gamma exposure uses open
  interest published that morning, so it does not see positions opened during the day. Backtests, IV rank and
  realised volatility use daily closes.

All expiries settle at the closing price. Real monthly SPX options settle on that morning's opening prices. Not modelled: early assignment, dividends on shares, interest on cash.

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Data is stored in `data/simulator.db`; set `OTS_DB` to use another file.

This is a research tool, not investment advice.
