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


def _has_control_chars(cfg):
    # "C:\\temp\\new" written with single backslashes is valid JSON, but means TAB and NEWLINE.
    return any(isinstance(v, str) and any(ord(ch) < 32 for ch in v) for v in cfg.values())


def load_config():
    path = find_config()
    text = path.read_text(encoding="utf-8-sig")  # also tolerates a BOM added by some editors
    cfg, error = None, None
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError as e:
        error = e
    if error is not None or _has_control_chars(cfg):
        # The usual mistake: a Windows path like "C:\Games" (JSON needs "C:\\Games" or "C:/Games").
        try:
            cfg = json.loads(text.replace("\\", "\\\\"))
            print(f"Note: {path} has single backslashes; reading them literally. "
                  "Write C:\\\\Games or C:/Games to avoid this.")
        except json.JSONDecodeError:
            if error is not None:
                raise ValueError(
                    f"{path} isn't valid JSON: {error.msg} (line {error.lineno}, column {error.colno}).\n\n"
                    "Check for a missing quote or comma. Backslashes in paths must be doubled (C:\\\\Games) "
                    "or written as forward slashes (C:/Games)."
                ) from None
    for key in ("token", "channel_id"):
        if not str(cfg.get(key, "")).strip():
            raise ValueError(f"'{key}' is missing or empty in {path}.")
    if not (cfg.get("user_ids") or cfg.get("user_id")):
        raise ValueError(f"'user_ids' is missing or empty in {path}.")
    return cfg


def data_dir():
    return _data_dir()


def get_setting(name, default=None):
    """Read one setting fresh from config.json (so tray changes apply without a restart)."""
    try:
        return load_config().get(name, default)
    except Exception:
        return default


def update_config(**changes):
    """Change settings in config.json and save it (rewritten as tidy JSON). Raises if it can't be read/written."""
    cfg = load_config()
    cfg.update(changes)
    find_config().write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")


def fatal(message):
    """Log a startup problem and, in the packaged exe, show it in a box instead of a Python traceback."""
    print("FATAL:", message)
    if FROZEN:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, message, "JD Installer Bot", 0x10)
        except Exception:
            pass
    raise SystemExit(1)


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
