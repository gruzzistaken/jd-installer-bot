"""Locating config.json and (for the packaged .exe) logging, shared by bot.py and notify.py."""
import json
import os
import sys
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)


def _data_dir():
    return Path(os.environ.get("PROGRAMDATA", ".")) / "JDInstallerBot"


def log_path():
    return _data_dir() / "bot.log"


def _candidates():
    env = os.environ.get("JD_BOT_CONFIG")
    if env:
        yield Path(env)
    base = Path(sys.executable).parent if FROZEN else Path(__file__).parent
    yield base / "config.json"
    yield _data_dir() / "config.json"  # where the Windows installer writes it


def find_config():
    tried = []
    for p in _candidates():
        tried.append(str(p))
        if p.is_file():
            return p
    raise FileNotFoundError("config.json not found. Looked in: " + "; ".join(tried))


def load_config():
    return json.loads(find_config().read_text(encoding="utf-8"))


def setup_logging():
    """The packaged exe has no console, so send output to a log file instead."""
    if not FROZEN:
        return
    try:
        d = _data_dir()
        d.mkdir(parents=True, exist_ok=True)
        log = open(log_path(), "a", encoding="utf-8", buffering=1)
        sys.stdout = log
        sys.stderr = log
    except OSError:
        pass
