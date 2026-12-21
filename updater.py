"""Self-update from this project's GitHub releases.

Two channels (setting "update_channel" in config.json):
  stable  numbered releases (tags like v0.2.1). The default.
  dev     the rolling "Latest build" pre-release (tag latest-build): newest code from main, can be buggy.

Each release carries a build-info.json written by the build workflow: {version, sha, exe, sha256}. The updater
downloads the installer named there, checks its SHA-256, then runs it silently; the installer stops the old bot,
upgrades in place (settings are kept) and starts the new one. It never runs while an installer session is open.

Only the installed (frozen) program can update itself. A copy run from source never does."""
import asyncio
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import traceback
from dataclasses import dataclass
from pathlib import Path

import aiohttp

import appconfig

try:
    import version as _version

    VERSION, BUILD = _version.VERSION, _version.BUILD
except Exception:  # running from a source checkout without version.py
    VERSION, BUILD = "dev", ""

REPO = "gruzzistaken/jd-installer-bot"
API = f"https://api.github.com/repos/{REPO}"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
DEV_TAG = "latest-build"
CHANNELS = ("stable", "dev")
HEADERS = {"User-Agent": "jd-installer-bot-updater", "Accept": "application/vnd.github+json"}
MIN_EXE_BYTES = 1_000_000
LAUNCH_GRACE_S = 180   # after starting an installer, refuse another for this long
DONE_MESSAGE_S = 60     # "Updated to ..." removes itself after this long


class UpdateError(Exception):
    pass


@dataclass
class Update:
    channel: str
    version: str
    sha: str
    url: str
    sha256: str
    exe_name: str

    @property
    def label(self):
        return f"v{self.version}" if self.channel == "stable" else f"dev build {self.sha[:7]}"


def parse_version(s):
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(s or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def current_label():
    if parse_version(VERSION):
        return f"v{VERSION}"
    return f"dev build {BUILD[:7]}" if BUILD else "a build from source"


def can_update():
    """(possible?, why not)"""
    if not appconfig.FROZEN:
        return False, "Updates only work in the version installed with the Windows installer."
    if not BUILD:
        return False, "This build has no version information, so it can't check for updates."
    return True, ""


def _session(total=30):
    return aiohttp.ClientSession(headers=HEADERS, timeout=aiohttp.ClientTimeout(total=total))


async def _get_json(sess, url):
    try:
        async with sess.get(url) as r:
            if r.status == 404:
                return None
            if r.status in (403, 429):
                raise UpdateError("GitHub is limiting requests right now. Try again in a while.")
            if r.status != 200:
                raise UpdateError(f"GitHub answered HTTP {r.status}.")
            return await r.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError) as e:
        raise UpdateError(f"Couldn't reach GitHub ({type(e).__name__}).") from e


async def _build_info(sess, release):
    for a in release.get("assets", []):
        if a.get("name") == "build-info.json":
            url = a.get("browser_download_url", "")
            if not url.startswith(DOWNLOAD_PREFIX):
                raise UpdateError("build-info.json isn't hosted where it should be.")
            try:
                async with sess.get(url) as r:
                    if r.status != 200:
                        raise UpdateError(f"Couldn't read build-info.json (HTTP {r.status}).")
                    return json.loads((await r.text()).lstrip("\ufeff"))
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
                raise UpdateError(f"Couldn't read build-info.json ({type(e).__name__}).") from e
    return None


def _to_update(channel, release, info):
    exe = str((info or {}).get("exe", ""))
    sha256 = str((info or {}).get("sha256", "")).lower()
    sha = str((info or {}).get("sha", ""))
    if not (re.fullmatch(r"[A-Za-z0-9._-]+\.exe", exe) and re.fullmatch(r"[0-9a-f]{64}", sha256) and sha):
        raise UpdateError("That release's build-info.json is incomplete, so I won't install it.")
    for a in release.get("assets", []):
        if a.get("name") == exe:
            url = a.get("browser_download_url", "")
            if not url.startswith(DOWNLOAD_PREFIX):
                raise UpdateError("The installer isn't hosted where it should be, so I won't download it.")
            return Update(channel, str(info.get("version", "")), sha, url, sha256, exe)
    raise UpdateError(f"The release has no {exe}.")


async def find_update(channel):
    """The Update to install on this channel, or None if you're up to date. Raises UpdateError."""
    channel = channel if channel in CHANNELS else "stable"
    async with _session() as sess:
        if channel == "stable":
            # A dev build counts as 0.0.0 here, so switching back to stable offers the newest numbered release.
            cur = parse_version(VERSION) or (0, 0, 0)
            best = None
            for r in await _get_json(sess, f"{API}/releases?per_page=50") or []:
                v = parse_version(r.get("tag_name"))
                if r.get("draft") or v is None:
                    continue
                if best is None or v > best[0]:
                    best = (v, r)
            if best is None or best[0] <= cur:
                return None
            info = await _build_info(sess, best[1])
            if info is None:
                raise UpdateError(f"{best[1].get('tag_name')} has no build-info.json, so it can't be installed automatically.")
            return _to_update(channel, best[1], info)
        rel = await _get_json(sess, f"{API}/releases/tags/{DEV_TAG}")
        if not rel:
            return None
        info = await _build_info(sess, rel)
        if info is None:
            return None
        if str(info.get("sha", "")) == BUILD:
            return None
        return _to_update(channel, rel, info)


async def download(update):
    """Downloads the installer and checks it against the SHA-256 in build-info.json. Returns its path."""
    folder = Path(tempfile.gettempdir()) / "JDInstallerBot-update"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / update.exe_name
    tmp = folder / (update.exe_name + ".part")
    h = hashlib.sha256()
    size = 0
    try:
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=20, sock_read=60)
        async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as sess:
            async with sess.get(update.url) as r:
                if r.status != 200:
                    raise UpdateError(f"The download failed (HTTP {r.status}).")
                with open(tmp, "wb") as f:
                    async for chunk in r.content.iter_chunked(1 << 20):
                        f.write(chunk)
                        h.update(chunk)
                        size += len(chunk)
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        tmp.unlink(missing_ok=True)
        raise UpdateError(f"The download failed ({type(e).__name__}).") from e
    try:
        with open(tmp, "rb") as f:
            magic = f.read(2)
        if h.hexdigest() != update.sha256:
            raise UpdateError("The download doesn't match its checksum, so I deleted it.")
        if size < MIN_EXE_BYTES or magic != b"MZ":
            raise UpdateError("The download isn't a valid installer, so I deleted it.")
        os.replace(tmp, dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return dest


def _marker_path():
    return appconfig.data_dir() / "update-marker.json"


def _failed_path():
    return appconfig.data_dir() / "update-failed.txt"


def launch_installer(path):
    """Runs the installer silently and detached. /RESTARTBOT=1 makes it start the new bot when it's done."""
    args = [str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RESTARTBOT=1",
            f"/LOG={appconfig.data_dir() / 'update-install.log'}"]
    flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0    # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, creationflags=flags, close_fds=True)


class UpdateManager:
    """Checks on a schedule. `say(text, delete_after=None)` posts to the channel and returns the message;
    `unsay(message_id)` deletes one of those; `offer(update)` posts an Update now/Later prompt;
    `is_busy()` says whether an installer session is open (updates wait until it's closed)."""

    def __init__(self, say, unsay, offer, is_busy):
        self.say, self.unsay, self.offer, self.is_busy = say, unsay, offer, is_busy
        self.lock = asyncio.Lock()
        self.offered = None
        self.updating = False   # a download or installer launch is under way
        self.attempted = set()  # labels whose installer was started since this bot started: never auto-applied again
        self.launched_at = None # when the last installer was started (it takes a moment to stop this bot)

    # ---- settings are re-read each time, so tray changes apply right away --------------------------------

    @staticmethod
    def channel():
        c = str(appconfig.get_setting("update_channel", "stable") or "stable").lower()
        return c if c in CHANNELS else "stable"

    @staticmethod
    def auto():
        return bool(appconfig.get_setting("auto_update", True))

    @staticmethod
    def hours():
        try:
            return max(1.0, float(appconfig.get_setting("update_check_hours", 6)))
        except (TypeError, ValueError):
            return 6.0

    # ---- checking -----------------------------------------------------------------------------------------

    async def check(self):
        """(status text, Update or None). Never raises."""
        ok, why = can_update()
        if not ok:
            return why, None
        ch = self.channel()
        try:
            upd = await find_update(ch)
        except UpdateError as e:
            return f"Couldn't check for updates: {e}", None
        except Exception as e:
            traceback.print_exc()
            return f"Couldn't check for updates ({type(e).__name__}).", None
        name = "stable releases" if ch == "stable" else "developer builds (experimental)"
        if upd is None:
            return f"You're up to date: {current_label()} (updates: {name}).", None
        return f"Update available: {upd.label}. You have {current_label()} (updates: {name}).", upd

    async def apply(self, upd):
        """Download, verify and start the installer. Raises UpdateError if it can't (e.g. a session is open)."""
        if self.is_busy():
            raise UpdateError("An installer session is open. Finish or stop it first, then update.")
        async with self.lock:
            if self.updating:
                raise UpdateError("An update is already in progress.")
            if self.launched_at is not None and time.monotonic() - self.launched_at < LAUNCH_GRACE_S:
                raise UpdateError("An update was started a moment ago. Give it a few minutes before trying again.")
            self.updating = True
        try:
            await self._apply(upd)
        finally:
            self.updating = False

    async def _apply(self, upd):
        note = await self._say(f"⬆️ Updating JD Installer Bot to {upd.label}. I'll be back in a minute.")
        try:
            path = await download(upd)
        except UpdateError as e:
            await self._say(f"⚠️ The update to {upd.label} failed: {e} I'm still on {current_label()}.")
            await self._unsay(note)
            raise
        appconfig.data_dir().mkdir(parents=True, exist_ok=True)
        _marker_path().write_text(json.dumps(
            {"label": upd.label, "sha": upd.sha, "from": current_label(), "message_id": note}), encoding="utf-8")
        print(f"update: starting {path} for {upd.label}")
        self.attempted.add(upd.label)
        launch_installer(path)
        self.launched_at = time.monotonic()

    def _auto_ok(self, label):
        """Auto-apply only labels that haven't failed before and weren't already tried since this bot started.
        If an installer fails before it stops the bot (e.g. elevation was refused), the bot keeps running; without
        this it would re-download and retry every cycle. Such a label is offered instead."""
        return label not in self.attempted and label not in self._failed()

    async def _say(self, text, delete_after=None):
        """Post to the channel. Returns the message id, or None if it couldn't be posted."""
        try:
            return getattr(await self.say(text, delete_after), "id", None)
        except Exception as e:
            print(f"update: couldn't post to the channel: {type(e).__name__}: {e}")
            return None

    async def _unsay(self, message_id):
        if not message_id:
            return
        try:
            await self.unsay(message_id)
        except Exception as e:     # e.g. already deleted by hand
            print(f"update: couldn't remove the update message: {type(e).__name__}: {e}")

    async def check_now(self):
        """For the tray menu and /update-like manual checks: act on what's found. Returns a status line."""
        text, upd = await self.check()
        if upd is None:
            return text
        if self.is_busy():
            return text + " It will wait until your installer session is closed."
        if self.auto() and self._auto_ok(upd.label):
            try:
                await self.apply(upd)
                return f"Installing {upd.label}…"
            except UpdateError as e:
                return str(e)
        await self.offer(upd)
        return text + " I posted a prompt in the channel."

    async def run_loop(self):
        await asyncio.sleep(30)
        while True:
            wait = self.hours() * 3600
            try:
                text, upd = await self.check()
                if upd is not None:
                    if self.is_busy():
                        wait = 300      # try again soon; don't touch the PC while an installer is being driven
                    elif self.auto() and self._auto_ok(upd.label):
                        try:
                            await self.apply(upd)
                        except UpdateError as e:
                            print(f"update: {e}")
                    elif self.offered != upd.label:
                        self.offered = upd.label
                        await self.offer(upd)
                else:
                    print(f"update: {text}")
            except Exception:
                traceback.print_exc()
            await asyncio.sleep(wait)

    # ---- after an update ----------------------------------------------------------------------------------

    @staticmethod
    def _failed():
        try:
            return set(_failed_path().read_text(encoding="utf-8").split("\n"))
        except OSError:
            return set()

    async def announce_result(self):
        """First thing after start: say how the last update went, if one was in progress."""
        try:
            info = json.loads(_marker_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        try:
            _marker_path().unlink()
        except OSError:
            pass
        if info.get("sha") == BUILD:
            await self._say(f"✅ Updated to {current_label()}.", delete_after=DONE_MESSAGE_S)
        else:
            label = info.get("label", "the new version")
            try:
                with open(_failed_path(), "a", encoding="utf-8") as f:
                    f.write(label + "\n")
            except OSError:
                pass
            await self._say(
                f"⚠️ The update to {label} didn't finish, so I'm still on {current_label()}. I won't retry it "
                f"automatically. Details: `{appconfig.data_dir() / 'update-install.log'}`. You can run `/update` to try again.")
        await self._unsay(info.get("message_id"))     # the "Updating to ..." post; the outcome is posted now
