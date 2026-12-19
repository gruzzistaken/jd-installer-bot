"""System tray icon for the bot (Windows): quick Stop, Restart, settings, log and Uninstall."""
import os
import subprocess
import sys
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

import appconfig


def _icon_image():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 61, 61), radius=14, fill=(88, 101, 242, 255))
    d.polygon([(32, 46), (16, 28), (26, 28), (26, 14), (38, 14), (38, 28), (48, 28)], fill="white")
    d.rectangle((16, 50, 48, 55), fill="white")
    return img


def _message(text, title, flags):
    import ctypes
    # 0x10000 = MB_SETFOREGROUND so the box doesn't open behind other windows.
    return ctypes.windll.user32.MessageBoxW(0, text, title, flags | 0x10000)


def _open_in_notepad(path):
    try:
        subprocess.Popen(["notepad.exe", str(path)])
    except OSError as e:
        _message(f"Couldn't open {path}\n\n{e}", "JD Installer Bot", 0x10)


def _edit_settings(icon, item):
    try:
        _open_in_notepad(appconfig.find_config())
    except FileNotFoundError as e:
        _message(str(e), "JD Installer Bot", 0x10)


def _view_log(icon, item):
    _open_in_notepad(appconfig.log_path())


def _restart(icon, item):
    # The new copy retries binding its local port for a few seconds, so starting it right away is safe.
    cmd = [sys.executable] if appconfig.FROZEN else [sys.executable] + sys.argv
    subprocess.Popen(cmd)
    icon.stop()
    os._exit(0)


def _stop(icon, item):
    print("Stopped from the tray icon.")
    icon.stop()
    os._exit(0)


def _uninstall(icon, item):
    if not appconfig.FROZEN:
        _message("Uninstall is only available in the version installed with the Windows installer.",
                 "JD Installer Bot", 0x40)
        return
    unins = Path(sys.executable).parent / "unins000.exe"
    if not unins.is_file():
        _message(f"Couldn't find the uninstaller at:\n{unins}\n\nUse Windows Settings > Apps instead.",
                 "JD Installer Bot", 0x10)
        return
    answer = _message(
        "Uninstall JD Installer Bot?\n\nThe bot will stop and the uninstaller will open. "
        "You'll be asked whether to delete your saved settings too.",
        "JD Installer Bot", 0x24)  # Yes/No + question icon
    if answer != 6:  # IDYES
        return
    subprocess.Popen([str(unins)])
    print("Uninstall started from the tray icon.")
    icon.stop()
    os._exit(0)


def start(bot):
    """Show the tray icon on its own thread; the bot keeps the main thread."""

    def status(item):
        try:
            return f"Connected as {bot.user}" if bot.is_ready() else "Connecting to Discord..."
        except Exception:
            return "JD Installer Bot"

    menu = pystray.Menu(
        pystray.MenuItem(status, lambda icon, item: None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Edit settings", _edit_settings),
        pystray.MenuItem("View log", _view_log),
        pystray.MenuItem("Restart bot", _restart),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Stop bot", _stop),
        pystray.MenuItem("Uninstall...", _uninstall),
    )
    icon = pystray.Icon("jd-installer-bot", _icon_image(), "JD Installer Bot", menu)
    icon.run_detached()
    return icon
