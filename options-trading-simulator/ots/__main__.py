"""Command line: python -m ots [serve | demo | import FILE...]"""
import argparse

from . import demo
from .db import connect
from .importer import ImportError_, import_file


def main():
    p = argparse.ArgumentParser(prog="ots", description="Options Trading Simulator")
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="start the app (default)")
    s.add_argument("--port", type=int, default=8000)
    sub.add_parser("demo", help="load synthetic sample data")
    i = sub.add_parser("import", help="import provider files (CSV, optionally .gz or .zip)")
    i.add_argument("files", nargs="+")
    i.add_argument("--symbol", help="underlying symbol, if the file has none")
    i.add_argument("--rate", type=float, default=0.04, help="risk-free rate, default 0.04")
    a = p.parse_args()

    if a.cmd == "demo":
        print(demo.load(connect()))
    elif a.cmd == "import":
        con = connect()
        for f in a.files:
            try:
                print(f, import_file(con, f, a.symbol, a.rate))
            except (ImportError_, OSError) as e:
                raise SystemExit(f"{f}: {e}")
    else:
        import uvicorn
        uvicorn.run("ots.api:app", host="127.0.0.1", port=getattr(a, "port", 8000))


main()
