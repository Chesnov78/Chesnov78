"""Command line: python -m ots [serve | app | install-app | demo | import FILE... | theta SYMBOL | massive SYMBOL]"""
import argparse
import datetime as dt

from . import demo, providers
from .db import connect
from .importer import ImportError_, import_file


def main():
    p = argparse.ArgumentParser(prog="ots", description="Options Trading Simulator")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="start the app (default)")
    s.add_argument("--port", type=int, default=8000)
    sub.add_parser("app", help="open the simulator in its own window")
    w = sub.add_parser("install-app", help="create a double-clickable macOS app")
    w.add_argument("--folder", default="~/Desktop")
    sub.add_parser("demo", help="load synthetic sample data")
    i = sub.add_parser("import", help="import provider files (CSV, optionally .gz or .zip)")
    i.add_argument("files", nargs="+")
    i.add_argument("--symbol", help="underlying symbol, if the file has none")
    i.add_argument("--rate", type=float, default=0.04, help="risk-free rate, default 0.04")
    t = sub.add_parser("theta", help="download history from Theta Data")
    t.add_argument("symbol")
    t.add_argument("--start", type=dt.date.fromisoformat, required=True)
    t.add_argument("--end", type=dt.date.fromisoformat, default=dt.date.today())
    t.add_argument("--max-dte", type=int, default=90, help="longest expiry to keep, in days (default 90)")
    t.add_argument("--interval", choices=["day", *providers.INTERVALS], default="day",
                   help="also save intraday chains this far apart (default: daily closes only)")
    m = sub.add_parser("massive", help="save the current chain from Massive")
    m.add_argument("symbol")
    a = p.parse_args()

    if a.cmd == "app":
        from . import desktop
        desktop.run()
    elif a.cmd == "install-app":
        from . import desktop
        print("Created", desktop.install(a.folder))
    elif a.cmd == "demo":
        print(demo.load(connect()))
    elif a.cmd == "import":
        con = connect()
        for f in a.files:
            try:
                print(f, import_file(con, f, a.symbol, a.rate))
            except (ImportError_, OSError) as e:
                raise SystemExit(f"{f}: {e}")
    elif a.cmd in ("theta", "massive"):
        try:
            if a.cmd == "massive":
                print(providers.download_massive(connect(), a.symbol))
            else:
                run, extra = providers.download_theta, {}
                if a.interval != "day":
                    run, extra = providers.download_intraday, {"interval": a.interval}
                print(run(connect(), a.symbol, a.start, a.end, max_dte=a.max_dte,
                          progress=lambda i, n, d: print(f"{i + 1}/{n} {d}", flush=True), **extra))
        except (providers.ProviderError, ImportError_) as e:
            raise SystemExit(str(e))
    else:
        import uvicorn
        uvicorn.run("ots.api:app", host="127.0.0.1", port=getattr(a, "port", 8000))


main()
