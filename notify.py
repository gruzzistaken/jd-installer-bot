"""Called by JDownloader when a package finishes: python notify.py "<download folder>" """
import json
import sys
import urllib.request
from pathlib import Path

cfg = json.loads((Path(__file__).parent / "config.json").read_text(encoding="utf-8"))
port = int(cfg.get("port", 8765))

req = urllib.request.Request(
    f"http://127.0.0.1:{port}/new",
    data=json.dumps({"folder": sys.argv[1]}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
)
urllib.request.urlopen(req, timeout=10)
