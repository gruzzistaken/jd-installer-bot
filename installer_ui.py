"""Reads and drives a Windows installer's UI through UI Automation (pywinauto).

All pywinauto calls must happen on ONE thread (COM apartments); bot.py guarantees that
by funnelling everything through a single-worker executor.
"""
import ctypes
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

# Native tree view messages. NSIS draws its component checkboxes as custom "state images", which
# accessibility APIs don't interpret, so the state is read straight from the tree control.
TVM_GETNEXTITEM = 0x110A
TVM_GETITEMSTATE = 0x1127
TVGN_ROOT = 0
TVGN_NEXTVISIBLE = 6
TVIS_STATEIMAGEMASK = 0xF000
# NSIS check bitmap order: 1 not checked, 2 checked, 3 greyed (partial), 4 unchecked read-only,
# 5 checked read-only. 0 means the item has no checkbox at all.
STATE_CHECKED_IMAGES = (2, 5)
STATE_READONLY_IMAGES = (4, 5)
STATE_PARTIAL_IMAGE = 3


def tree_state_images(hwnd, limit=1000):
    """State-image index of every visible item in a native tree view, in display order."""
    send = ctypes.windll.user32.SendMessageW
    send.restype = ctypes.c_ssize_t
    send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    states = []
    h = send(hwnd, TVM_GETNEXTITEM, TVGN_ROOT, 0)
    while h and len(states) < limit:
        st = send(hwnd, TVM_GETITEMSTATE, h, TVIS_STATEIMAGEMASK)
        states.append((st & TVIS_STATEIMAGEMASK) >> 12)
        h = send(hwnd, TVM_GETNEXTITEM, TVGN_NEXTVISIBLE, h)
    return states


def apply_tree_states(trees, items):
    """Correct tree-item checkboxes using the tree control's real state images.

    trees: list of (tree_wrapper, [Item, ...]) in display order. Trees whose items have no
    checkbox at all (a plain folder tree, say) are removed from the item list."""
    for tree, titems in trees:
        if not titems:
            continue
        try:
            hwnd = tree.element_info.handle
            states = tree_state_images(hwnd) if hwnd else None
        except Exception:
            states = None
        if not states:
            continue  # couldn't read it: keep the accessibility-based guess
        if len(states) != len(titems):
            print(f"tree: {len(titems)} items from UI Automation but {len(states)} from the control; "
                  "leaving states as read")
            continue
        if not any(states):
            for it in titems:
                items.remove(it)
            continue
        for n, (it, st) in enumerate(zip(titems, states)):
            it.tree = (hwnd, n)
            it.raw = st
            it.checked = st in STATE_CHECKED_IMAGES
            if st in STATE_READONLY_IMAGES:
                it.enabled = False
            if st == STATE_PARTIAL_IMAGE and not it.text.endswith("(partial)"):
                it.text += " (partial)"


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
        self.tree = None          # (tree hwnd, index) when the state comes from a native tree view
        self.raw = None           # raw state image index, for the log


class InstallerSession:
    def __init__(self, exe):
        self.exe = exe
        self.baseline = set()     # window handles that existed before launch
        self.root_pid = None      # the process we launched
        self.main_pid = None      # the process whose window we're currently showing
        self.current = None       # window we're currently showing (main or a dialog on top of it)
        self.items = []

    # ---- launching / finding windows -------------------------------------------------

    def launch(self):
        self.baseline = {w.handle for w in Desktop(backend=BACKEND).windows()}
        try:
            self.root_pid = subprocess.Popen([self.exe], cwd=os.path.dirname(self.exe)).pid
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

    def _pid_tree(self):
        """The launched installer's process plus everything it started (children, grandchildren...).
        Only windows from these processes are ever shown or clicked: an unrelated window that happens
        to open (File Explorer, another app) must never end up in the Discord panel."""
        pids = {self.root_pid} if self.root_pid else set()
        try:
            import psutil

            kids = {}
            for p in psutil.process_iter(["pid", "ppid"]):
                kids.setdefault(p.info["ppid"], []).append(p.info["pid"])
            stack = list(pids)
            while stack:
                for k in kids.get(stack.pop(), []):
                    if k not in pids:
                        pids.add(k)
                        stack.append(k)
        except Exception:
            pass
        return pids

    def kill(self):
        """Force-quit the launched installer and everything it started. Returns how many processes were
        found. Only the launched process tree is touched, never anything else on the PC."""
        import psutil

        procs = []
        for pid in self._pid_tree():
            try:
                procs.append(psutil.Process(pid))
            except psutil.Error:
                pass
        for p in procs:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(procs, timeout=3)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
        return len(procs)

    def _pick(self):
        """Returns the window to show: the topmost window of the installer's main process (so a
        'Cancel setup?' dialog on top of the wizard is picked up), or None if it has none."""
        pids = self._pid_tree()
        wins = []
        for w in self._top_level():
            try:
                if w.element_info.process_id in pids:
                    wins.append(w)
            except Exception:
                pass
        if not wins:
            return None
        if self.main_pid is not None:
            mine = [w for w in wins if w.element_info.process_id == self.main_pid]
            if mine:
                return mine[0]
        self.main_pid = wins[0].element_info.process_id
        return wins[0]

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
        trees, current_tree = [], None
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
                        item = Item(kind, txt + (" (partial)" if partial else ""), c,
                                    enabled and en, checked=checked)
                        items.append(item)
                        if ct == "TreeItem" and current_tree is not None:
                            current_tree[1].append(item)
                    elif ct == "Tree":
                        saw_tree = True
                        current_tree = (c, [])
                        trees.append(current_tree)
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

        apply_tree_states(trees, items)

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

    def _live_checked(self, item):
        if item.tree is not None:
            hwnd, n = item.tree
            try:
                states = tree_state_images(hwnd)
                if n < len(states):
                    return states[n] in STATE_CHECKED_IMAGES
            except Exception:
                pass
        live = is_checked(item.w)
        return item.checked if live is None else live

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
            current = self._live_checked(item)
            if current != want:
                self._toggle(item.w)
                print(f"toggle: {item.text!r} wanted={want} was={current} now={self._live_checked(item)}")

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
