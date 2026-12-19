"""Reads and drives a Windows installer's UI through UI Automation (pywinauto).

All pywinauto calls must happen on ONE thread (COM apartments); bot.py guarantees that
by funnelling everything through a single-worker executor.
"""
import io
import os
import subprocess
import time

from pywinauto import Desktop

BACKEND = "uia"


def _clean(text):
    # Installer labels use '&' for keyboard accelerators ("&Next >").
    return (text or "").replace("&", "").strip()


class Item:
    def __init__(self, kind, text, wrapper, enabled=True, checked=False, value=""):
        self.kind = kind          # button | check | radio | edit
        self.text = text
        self.w = wrapper
        self.enabled = enabled
        self.checked = checked
        self.value = value


class InstallerSession:
    def __init__(self, exe):
        self.exe = exe
        self.baseline = set()     # window handles that existed before launch
        self.main = None          # handle of the installer's main window
        self.current = None       # window we're currently showing (main or a dialog on top of it)
        self.items = []

    # ---- launching / finding windows -------------------------------------------------

    def launch(self):
        self.baseline = {w.handle for w in Desktop(backend=BACKEND).windows()}
        try:
            subprocess.Popen([self.exe], cwd=os.path.dirname(self.exe))
        except OSError as e:
            if getattr(e, "winerror", None) == 740:
                raise RuntimeError(
                    "This installer needs admin rights. Run the bot as administrator "
                    "(a UAC prompt can't be clicked from Discord)."
                )
            raise

    def wait_for_window(self, timeout=45):
        end = time.time() + timeout
        while time.time() < end:
            snap = self.refresh()
            if snap is not None:
                return snap
            time.sleep(1)
        return None

    def _top_level(self):
        out = []
        for w in Desktop(backend=BACKEND).windows():
            try:
                if w.handle and w.handle not in self.baseline and w.is_visible():
                    out.append(w)
            except Exception:
                pass
        return out

    def _pick(self):
        """Returns the window to show: the topmost window of the installer's process
        (so a 'Cancel setup?' dialog on top of the wizard is picked up)."""
        wins = self._top_level()
        if self.main is not None:
            main = [w for w in wins if w.handle == self.main]
            if main:
                pid = main[0].element_info.process_id
                same = [w for w in wins if w.element_info.process_id == pid]
                return same[0] if same else main[0]
            self.main = None  # the wizard window went away; look for a replacement
        if wins:
            self.main = wins[0].handle
            return wins[0]
        return None

    # ---- reading the UI --------------------------------------------------------------

    def refresh(self):
        win = self._pick()
        if win is None:
            self.current = None
            self.items = []
            return None
        self.current = win

        items, texts, progress = [], [], None
        try:
            children = win.children()
        except Exception:
            children = []
        for child in children:
            try:
                if child.element_info.control_type in ("TitleBar", "MenuBar"):
                    continue
                nodes = [child] + child.descendants()
            except Exception:
                continue
            for c in nodes:
                try:
                    if not c.is_visible():
                        continue
                    ct = c.element_info.control_type
                    txt = _clean(c.window_text())
                    enabled = c.is_enabled()

                    if ct == "Button":
                        items.append(Item("button", txt, c, enabled))
                    elif ct in ("CheckBox", "ListItem", "TreeItem", "DataItem"):
                        try:
                            state = c.iface_toggle.CurrentToggleState
                        except Exception:
                            if ct != "CheckBox":
                                continue
                            state = 0
                        items.append(Item("check", txt, c, enabled, checked=(state == 1)))
                    elif ct == "RadioButton":
                        try:
                            sel = bool(c.iface_selection_item.CurrentIsSelected)
                        except Exception:
                            sel = False
                        items.append(Item("radio", txt, c, enabled, checked=sel))
                    elif ct in ("Edit", "Document"):
                        try:
                            value = c.iface_value.CurrentValue or ""
                            readonly = bool(c.iface_value.CurrentIsReadOnly)
                        except Exception:
                            value, readonly = txt, True
                        if readonly or ct == "Document":
                            if value.strip():
                                texts.append(value.strip()[:400] + ("…" if len(value) > 400 else ""))
                        else:
                            items.append(Item("edit", txt, c, enabled, value=value))
                    elif ct == "Text":
                        if len(txt) > 1:
                            texts.append(txt)
                    elif ct == "ProgressBar":
                        try:
                            rv = c.iface_range_value
                            span = rv.CurrentMaximum - rv.CurrentMinimum
                            if span > 0:
                                progress = (rv.CurrentValue - rv.CurrentMinimum) * 100.0 / span
                        except Exception:
                            pass
                except Exception:
                    continue

        button_texts = {i.text for i in items if i.kind != "edit"}
        seen, clean_texts = set(), []
        for t in texts:
            if t not in seen and t not in button_texts:
                seen.add(t)
                clean_texts.append(t)

        self.items = items
        return {
            "title": _clean(win.window_text()),
            "texts": clean_texts,
            "progress": progress,
        }

    def settle(self, delay=1.0, retries=5):
        """Wait for the UI to react to an action, then re-read it. None = window is gone."""
        time.sleep(delay)
        for _ in range(retries):
            snap = self.refresh()
            if snap is not None:
                return snap
            time.sleep(1)
        return None

    # ---- actions ---------------------------------------------------------------------

    def press(self, idx):
        w = self.items[idx].w
        try:
            w.iface_invoke.Invoke()
        except Exception:
            w.click_input()

    def set_checks(self, wanted):
        for idx, want in wanted.items():
            item = self.items[idx]
            if item.enabled and item.checked != want:
                try:
                    item.w.iface_toggle.Toggle()
                except Exception:
                    item.w.click_input()

    def choose_radio(self, idx):
        w = self.items[idx].w
        try:
            w.iface_selection_item.Select()
        except Exception:
            w.click_input()

    def set_text(self, idx, text):
        w = self.items[idx].w
        try:
            w.iface_value.SetValue(text)
        except Exception:
            w.set_edit_text(text)

    def screenshot(self):
        if self.current is None:
            raise RuntimeError("No installer window to capture.")
        try:
            self.current.set_focus()
        except Exception:
            pass
        img = self.current.capture_as_image()
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()
