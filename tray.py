"""System tray icon for the bot (Windows): quick Stop, Restart, settings, log and Uninstall."""
import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path

import pystray
from PIL import Image, ImageDraw

import appconfig
import updater


def _icon_image():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 61, 61), radius=14, fill=(88, 101, 242, 255))
    d.polygon([(32, 46), (16, 28), (26, 28), (26, 14), (38, 14), (38, 28), (48, 28)], fill="white")
    d.rectangle((16, 50, 48, 55), fill="white")
    return img


def _message(text, title, flags):
    import ctypes
    # 0x10000 = MB_SETFOREGROUND, 0x40000 = MB_TOPMOST, so the box does not open behind other windows.
    return ctypes.windll.user32.MessageBoxW(0, text, title, flags | 0x50000)


def _off_tray_thread(handler):
    """Run a menu handler on its own thread. pystray calls handlers on the thread that runs the tray icon, from
    inside its message handling, and a Yes/No box opened there was seen not reacting to clicks.
    While one is still open, clicking the same item again does nothing, so boxes cannot pile up."""
    open_box = threading.Lock()

    def work(icon, item):
        try:
            handler(icon, item)
        except Exception as e:
            print(f"tray: {type(e).__name__}: {e}")
        finally:
            open_box.release()

    def run(icon, item):    # pystray counts the arguments, so keep exactly these two
        if open_box.acquire(blocking=False):
            threading.Thread(target=work, args=(icon, item), daemon=True).start()

    return run


def _open_in_notepad(path):
    try:
        subprocess.Popen(["notepad.exe", str(path)])
    except OSError as e:
        _message(f"Couldn't open {path}\n\n{e}", "JD Installer Bot", 0x10)


@_off_tray_thread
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


@_off_tray_thread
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
    print(f"tray: uninstall question answered {answer} (6 = Yes)")
    if answer != 6:  # IDYES
        return
    subprocess.Popen([str(unins)])
    print("Uninstall started from the tray icon.")
    icon.stop()
    os._exit(0)


def _refresh_menu(icon):
    # On Windows pystray builds the menu once and does not redraw it after an item is clicked, so the
    # checkmarks stay stale until this is called.
    try:
        if icon is not None:
            icon.update_menu()
    except Exception as e:
        print(f"tray: couldn't refresh the menu: {e}")


_tray_icon = None       # set by start()


def refresh():
    """Redraw the menu after a setting was changed from Discord."""
    _refresh_menu(_tray_icon)


def _report(text):
    """Show the result of a tray action. A message box, not a balloon: Windows often hides balloons."""
    print(f"tray: {text}")
    threading.Thread(target=_message, args=(text, "JD Installer Bot", 0x40), daemon=True).start()


def _check_now(bot, prefix=""):
    def run(icon, item):
        def work():
            try:
                text = asyncio.run_coroutine_threadsafe(bot.updater.check_now(), bot.loop).result(timeout=300)
            except Exception as e:
                text = f"Couldn't check for updates: {e}"
            _report(prefix + text)

        threading.Thread(target=work, daemon=True).start()   # a download can take a while; keep the menu responsive

    return run


@_off_tray_thread
def _toggle_auto(icon, item):
    try:
        appconfig.update_config(auto_update=not bool(appconfig.get_setting("auto_update", True)))
    except Exception as e:
        _message(f"Couldn't save the setting:\n{e}", "JD Installer Bot", 0x10)
    _refresh_menu(icon)


def _set_channel(bot, channel):
    @_off_tray_thread
    def run(icon, item):
        if channel == "dev":
            answer = _message(
                "Developer builds are the newest code straight from the main branch. They're untested and can "
                "break things, including the bot's ability to drive installers.\n\nSwitch to developer builds?",
                "JD Installer Bot", 0x34)   # Yes/No + warning icon
            print(f"tray: developer builds question answered {answer} (6 = Yes)")
            if answer != 6:
                return
        try:
            appconfig.update_config(update_channel=channel)
        except Exception as e:
            _message(f"Couldn't save the setting:\n{e}", "JD Installer Bot", 0x10)
            return
        _refresh_menu(icon)
        name = "developer builds" if channel == "dev" else "stable releases"
        _check_now(bot, prefix=f"Now following {name}.\n\n")(icon, item)

    return run


def _toggle_dms(bot):
    @_off_tray_thread
    def run(icon, item):
        to_dms = str(appconfig.get_setting("post_to", "channel")).lower() != "dm"
        try:
            appconfig.update_config(post_to="dm" if to_dms else "channel")
        except Exception as e:
            _message(f"Couldn't save the setting:\n{e}", "JD Installer Bot", 0x10)
            return
        _refresh_menu(icon)
        try:
            asyncio.run_coroutine_threadsafe(bot.show_destination(), bot.loop).result(timeout=30)
        except Exception as e:
            print(f"tray: couldn't post after switching: {type(e).__name__}: {e}")

    return run


def start(bot):
    """Show the tray icon on its own thread; the bot keeps the main thread."""
    global _tray_icon

    def status(item):
        try:
            return f"Connected as {bot.user}" if bot.is_ready() else "Connecting to Discord..."
        except Exception:
            return "JD Installer Bot"

    def channel_is(name):
        return lambda item: str(appconfig.get_setting("update_channel", "stable")).lower() == name

    updates = pystray.Menu(
        pystray.MenuItem(f"You have {updater.current_label()}", lambda icon, item: None, enabled=False),
        pystray.MenuItem("Check for updates now", _check_now(bot)),
        pystray.MenuItem("Install updates automatically", _toggle_auto,
                         checked=lambda item: bool(appconfig.get_setting("auto_update", True))),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Stable releases", _set_channel(bot, "stable"), checked=channel_is("stable"), radio=True),
        pystray.MenuItem("Developer builds (experimental)", _set_channel(bot, "dev"),
                         checked=channel_is("dev"), radio=True),
    )

    menu = pystray.Menu(
        pystray.MenuItem(status, lambda icon, item: None, enabled=False),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Edit settings", _edit_settings),
        pystray.MenuItem("View log", _view_log),
        pystray.MenuItem("Updates", updates),
        pystray.MenuItem("Post in my DMs", _toggle_dms(bot),
                         checked=lambda item: str(appconfig.get_setting("post_to", "channel")).lower() == "dm"),
        pystray.MenuItem("Restart bot", _restart),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Stop bot", _stop),
        pystray.MenuItem("Uninstall...", _uninstall),
    )
    icon = pystray.Icon("jd-installer-bot", _icon_image(), "JD Installer Bot", menu)
    icon.run_detached()
    _tray_icon = icon
    return icon
