"""Run the simulator in its own window, and create a double-clickable macOS app for it."""
import plistlib
import shlex
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "Options Simulator"


def start_server():
    """Serve the app on a free local port from a background thread."""
    import uvicorn
    sock = socket.create_server(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config("ots.api:app", log_level="warning"))
    threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True).start()
    deadline = time.time() + 30
    while not server.started:
        if time.time() > deadline:
            raise SystemExit("The simulator did not start.")
        time.sleep(0.05)
    return server, f"http://127.0.0.1:{sock.getsockname()[1]}"


def run():
    try:
        import webview
    except ImportError:
        raise SystemExit("The window library is missing. Run: pip install -r requirements-app.txt")
    server, url = start_server()
    webview.create_window("Options Trading Simulator", url, width=1560, height=980, min_size=(900, 600))
    webview.start()
    server.should_exit = True


def install(folder):
    """Create `Options Simulator.app` in `folder`. It runs this copy of the project."""
    app = Path(folder).expanduser() / f"{NAME}.app"
    run_file = app / "Contents" / "MacOS" / "run"
    run_file.parent.mkdir(parents=True, exist_ok=True)
    (ROOT / "data").mkdir(exist_ok=True)
    with open(app / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleExecutable": "run",
                       "CFBundleIdentifier": "local.options-trading-simulator", "CFBundlePackageType": "APPL",
                       "CFBundleShortVersionString": "1.0", "NSHighResolutionCapable": True,
                       "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True}}, f)
    root, python = shlex.quote(str(ROOT)), shlex.quote(sys.executable)
    run_file.write_text(f"#!/bin/sh\ncd {root} || exit 1\nexec {python} -m ots app >> data/app.log 2>&1\n")
    run_file.chmod(0o755)
    return app
