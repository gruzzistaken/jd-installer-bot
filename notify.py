"""Called by JDownloader when a package finishes: notify.py "<download folder>"
(or jd-notify.exe "<download folder>" when installed with the Windows installer).

Failures are written to notify.log next to bot.log (the exe has no console to print to)."""
import json
import sys
import time
import urllib.error
import urllib.request

import appconfig

RETRY_SECONDS = 120


def _log(msg):
    try:
        path = appconfig.log_path().with_name("notify.log")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")
    except Exception:
        pass


def main():
    if len(sys.argv) < 2:
        _log("No folder argument given.")
        return 2
    # Join all args and strip stray quotes: some callers pass unquoted paths with spaces, or a
    # trailing backslash that turns the closing quote into part of the path.
    args = sys.argv[1:]
    manual = "--manual" in args          # started by hand (right-click menu), not by JDownloader
    folder = " ".join(a for a in args if a != "--manual").strip().strip('"')
    try:
        port = int(appconfig.load_config().get("port", 8765))
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/new",
            data=json.dumps({"folder": folder, "manual": manual}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        # Never go through a system/VPN proxy for a localhost call.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        # An update restarts the bot, and nothing listens for a few seconds: keep trying, or this download would be missed.
        give_up = time.time() + RETRY_SECONDS
        while True:
            try:
                opener.open(req, timeout=10).read()
                break
            except urllib.error.HTTPError:      # the bot is running and refused it, so asking again won't help
                raise
            except OSError:
                if manual or time.time() >= give_up:
                    raise
                time.sleep(2)
    except Exception as e:
        # A windowed exe would pop up an error dialog on an uncaught exception, so exit quietly instead.
        _log(f"Couldn't notify the bot about {folder!r}: {type(e).__name__}: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
