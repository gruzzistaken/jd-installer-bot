"""Reads and drives a Windows installer's UI through UI Automation (pywinauto).

All pywinauto calls must happen on ONE thread (COM apartments); bot.py guarantees that
by funnelling everything through a single-worker executor.
"""
import io
import os
import subprocess
import time

from pywinauto import Desktop, keyboard

BACKEND = "uia"

# MSAA (LegacyIAccessible) roles/states. NSIS component trees and Inno Setup check lists don't support the
# UIA Toggle pattern, but they do report their checked state this way.
ROLE_OUTLINEITEM = 0x24
ROLE_CHECKBUTTON = 0x2C
ROLE_RADIOBUTTON = 0x2D
STATE_UNAVAILABLE = 0x1
STATE_CHECKED = 0x10
STATE_MIXED = 0x20


def _clean(text):
    # Installer labels use '&' for keyboard accelerators ("&Next >").
    return (text or "").replace("&", "").strip()


# Scroll bars expose their arrows and page areas as buttons ("Column left", "Page right", "Line down"...).
# They're not part of the installer's own UI, so they're hidden from the Discord panel.
_SCROLL_PARTS = {
    "column left", "column right", "page left", "page right",
    "line up", "line down", "page up", "page down",
    "scroll left", "scroll right", "scroll up", "scroll down",
}


def is_scrollbar_part(c, name):
    if (name or "").strip().lower() in _SCROLL_PARTS:
        return True
    try:
        parent = c.element_info.parent
        return parent is not None and parent.control_type == "ScrollBar"
    except Exception:
        return False


def _legacy(c):
    """(role, state) from MSAA, or None if unavailable."""
    try:
        p = c.legacy_properties()
        return int(p.get("Role", 0)), int(p.get("State", 0))
    except Exception:
        return None


def read_check(c, ct):
    """Classify a checkbox-like control. Returns (kind, checked, partial, enabled) or None if it isn't one."""
    try:
        s = c.iface_toggle.CurrentToggleState  # 0 off, 1 on, 2 indeterminate
        return ("check", s == 1, s == 2, True)
    except Exception:
        pass
    legacy = _legacy(c)
    if legacy is None:
        return ("check", False, False, True) if ct == "CheckBox" else None
    role, st = legacy
    if role == ROLE_RADIOBUTTON:
        kind = "radio"
    elif role == ROLE_CHECKBUTTON or ct == "CheckBox" or (ct == "TreeItem" and role == ROLE_OUTLINEITEM):
        kind = "check"
    else:
        return None
    return (kind, bool(st & STATE_CHECKED), bool(st & STATE_MIXED), not (st & STATE_UNAVAILABLE))


def is_checked(c):
    """Live checked state, or None if it can't be read."""
    try:
        return c.iface_toggle.CurrentToggleState == 1
    except Exception:
        pass
    legacy = _legacy(c)
    return None if legacy is None else bool(legacy[1] & STATE_CHECKED)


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
        saw_tree = False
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
                        if is_scrollbar_part(c, txt):
                            continue
                        items.append(Item("button", txt, c, enabled))
                    elif ct in ("CheckBox", "ListItem", "TreeItem", "DataItem"):
                        r = read_check(c, ct)
                        if r is None:
                            continue
                        kind, checked, partial, en = r
                        items.append(Item(kind, txt + (" (partial)" if partial else ""), c,
                                          enabled and en, checked=checked))
                    elif ct == "Tree":
                        saw_tree = True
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

        if saw_tree and not any(i.kind in ("check", "radio") for i in items):
            texts.append("(A list of options is on this page but its items couldn't be read. "
                         "Press Screenshot to see it.)")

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

    def _fingerprint(self):
        """What the page looks like right now (None if the installer window is gone)."""
        snap = self.refresh()
        if snap is None:
            return None
        return (snap["title"], tuple(snap["texts"]),
                tuple((i.kind, i.text, i.enabled, i.checked, i.value) for i in self.items))

    def press(self, idx):
        item = self.items[idx]
        w = item.w
        before = self._fingerprint()
        try:
            w.iface_invoke.Invoke()
        except Exception:
            w.click_input()
            return
        # Some installers' buttons accept Invoke without doing anything. Give the page up to ~2.5 s
        # to react; if it doesn't, fall back to a real mouse click.
        for _ in range(5):
            time.sleep(0.5)
            after = self._fingerprint()
            if after is None or after != before:
                return  # window gone or page changed: the click worked
        # Only click if it's still the same, enabled button (a late page change could put another
        # button, such as Close, under the same spot).
        try:
            same_button = _clean(w.window_text()) == item.text and w.is_enabled() and w.is_visible()
        except Exception:
            same_button = False
        print(f"press: no change after Invoke on {item.text!r}; real click: {same_button}")
        if same_button:
            w.click_input()

    def _toggle(self, w):
        try:
            w.iface_toggle.Toggle()
            return
        except Exception:
            pass
        # Tree/list checkboxes (NSIS components, Inno check lists): focus the row and press Space.
        try:
            self.current.set_focus()
        except Exception:
            pass
        try:
            w.iface_legacy_iaccessible.Select(3)  # SELFLAG_TAKEFOCUS | SELFLAG_TAKESELECTION
        except Exception:
            w.click_input()
        keyboard.send_keys("{SPACE}")
        time.sleep(0.3)

    def set_checks(self, wanted):
        for idx, want in wanted.items():
            item = self.items[idx]
            if not item.enabled:
                continue
            # Re-read the live state: toggling a group in a tree also changes its children.
            current = is_checked(item.w)
            if current is None:
                current = item.checked
            if current != want:
                self._toggle(item.w)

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
