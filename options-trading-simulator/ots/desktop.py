"""Run the simulator in its own window, and create a double-clickable macOS app for it."""
import json
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "Options Simulator"
ICON = ROOT / "assets" / "icon.icns"  # drawn in icon.svg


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


def show_dock_icon():
    """The window belongs to Python, so without this the Dock shows Python's icon."""
    try:
        from AppKit import NSApplication, NSImage
        from PyObjCTools import AppHelper
    except ImportError:
        return
    image = NSImage.alloc().initWithContentsOfFile_(str(ICON))
    if image:
        AppHelper.callAfter(lambda: NSApplication.sharedApplication().setApplicationIconImage_(image))


def run():
    try:
        import webview
    except ImportError:
        raise SystemExit("The window library is missing. Run: pip install -r requirements-app.txt")
    server, url = start_server()
    webview.create_window("Options Trading Simulator", url, width=1560, height=980, min_size=(900, 600),
                          background_color="#0c1016")
    webview.start(show_dock_icon if sys.platform == "darwin" else None)
    server.should_exit = True


# macOS guards folders such as the Desktop and only asks the user about access for a compiled, signed app;
# a shell script in its place is refused silently. The simulator runs as a child, so access is granted to the app.
LAUNCHER = """
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <sys/wait.h>
#include <unistd.h>
extern char **environ;
static pid_t child;
static void stop(int s) { (void)s; if (child > 0) kill(child, SIGTERM); }
int main(void) {
    if (chdir(ROOT)) { perror("folder"); return 1; }
    FILE *f = fopen("requirements.txt", "r");  /* reading a file is what makes macOS ask */
    if (!f) { perror("access"); return 2; }
    fclose(f);
    if (!freopen("data/app.log", "a", stdout) || !freopen("data/app.log", "a", stderr)) return 3;
    char *argv[] = {PYTHON, "-m", "ots", "app", NULL};
    signal(SIGTERM, stop);
    if (posix_spawn(&child, PYTHON, NULL, NULL, argv, environ)) return 4;
    int status;
    while (waitpid(child, &status, 0) < 0) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 5;
}
"""


def launcher_source(root, python):
    quote = lambda s: json.dumps(str(s), ensure_ascii=False)  # JSON escaping of quotes and backslashes suits C
    return f"#define ROOT {quote(root)}\n#define PYTHON {quote(python)}\n{LAUNCHER}"


def install(folder):
    """Create `Options Simulator.app` in `folder`. It runs this copy of the project."""
    if sys.platform != "darwin":
        raise SystemExit("install-app is for macOS. Use: python -m ots app")
    if not shutil.which("clang"):
        raise SystemExit("Apple's command line tools are needed. Run: xcode-select --install")
    target = Path(folder).expanduser() / f"{NAME}.app"
    (ROOT / "data").mkdir(exist_ok=True)
    # Build elsewhere: folders synced to iCloud add attributes that make signing fail.
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / f"{NAME}.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Resources").mkdir()
        shutil.copyfile(ICON, app / "Contents" / "Resources" / "icon.icns")
        with open(app / "Contents" / "Info.plist", "wb") as f:
            why = "The simulator and its data are in this folder."
            plistlib.dump({"CFBundleName": NAME, "CFBundleDisplayName": NAME, "CFBundleExecutable": "run", "CFBundleIconFile": "icon",
                           "CFBundleIdentifier": "local.options-trading-simulator", "CFBundlePackageType": "APPL",
                           "CFBundleShortVersionString": "1.0", "LSUIElement": True,  # the window has its own Dock icon
                           "NSDesktopFolderUsageDescription": why, "NSDocumentsFolderUsageDescription": why,
                           "NSDownloadsFolderUsageDescription": why}, f)
        source = Path(tmp) / "launcher.c"
        source.write_text(launcher_source(ROOT, sys.executable), encoding="utf-8")
        for cmd in (["clang", "-O", "-o", app / "Contents" / "MacOS" / "run", source],
                    ["codesign", "--force", "--sign", "-", app]):
            subprocess.run(cmd, check=True)
        if target.exists():
            shutil.rmtree(target)
        subprocess.run(["ditto", app, target], check=True)
    return target
