"""Moving a downloaded folder somewhere else (e.g. into C:\\Games). Kept separate from the Discord code so it
can be tested on its own."""
import os
import shutil
from pathlib import Path

STAT_LIMIT = 50000   # stop counting files after this many (the number is only shown as a sanity check)


def _norm(p):
    return os.path.normcase(os.path.normpath(str(p)))


def folder_stats(path, limit=STAT_LIMIT):
    """(file count, total bytes, hit the limit?) for a folder."""
    count = total = 0
    for p in Path(path).rglob("*"):
        try:
            if p.is_file():
                count += 1
                total += p.stat().st_size
        except OSError:
            pass
        if count >= limit:
            return count, total, True
    return count, total, False


def _protected(src):
    """Folders that are clearly not 'one download': moving them would move far more than intended."""
    home = Path.home()
    names = {_norm(home)} | {_norm(home / n) for n in ("Downloads", "Desktop", "Documents")}
    return _norm(src) in names


def target_for(src, dest_root):
    return Path(dest_root) / Path(src).name


def problem(src, dest_root):
    """Why this move shouldn't happen, or None if it's fine."""
    src = Path(src)
    dest_root = Path(str(dest_root).strip().strip('"'))
    if not src.is_dir():
        return f"`{src}` isn't a folder any more."
    if not dest_root.is_absolute():
        return "That isn't a full path. Use something like `D:\\Games`."
    if src.parent == src:
        return "I won't move a whole drive."
    if _protected(src):
        return (f"`{src}` looks like your general downloads/desktop/documents folder, not a single download, "
                f"so I won't move it. Set JDownloader to save each package in its own folder.")
    if _norm(dest_root) == _norm(src.parent):
        return "It's already in that folder."
    dr, s = _norm(dest_root), _norm(src)
    if dr == s or dr.startswith(s + os.sep):
        return "I can't move a folder into itself."
    if target_for(src, dest_root).exists():
        return f"`{target_for(src, dest_root)}` already exists. I won't overwrite it."
    return None


def move(src, dest_root):
    """Moves the folder to dest_root/<its name>. Returns the new path. Raises on failure.
    (Across drives this copies then deletes, so it can take a while: call it off the event loop.)"""
    err = problem(src, dest_root)
    if err:
        raise ValueError(err.replace("`", ""))
    dest_root = Path(str(dest_root).strip().strip('"'))
    dest_root.mkdir(parents=True, exist_ok=True)
    return Path(shutil.move(str(src), str(target_for(src, dest_root))))
