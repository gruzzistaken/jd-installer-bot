"""Called by JDownloader when a package finishes: notify.py "<download folder>"
(or jd-notify.exe "<download folder>" when installed with the Windows installer)."""
import json
import sys
import urllib.request

import appconfig


def main():
    if len(sys.argv) < 2:
        return 2
    try:
        port = int(appconfig.load_config().get("port", 8765))
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/new",
            data=json.dumps({"folder": sys.argv[1]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception:
        # Bot not running or no config yet: fail quietly (a windowed exe would pop up an error dialog).
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
