"""Discord bot: asks which installer to run after a JDownloader download, then mirrors the
installer's buttons / checkboxes / text fields as Discord components so you can click through it."""
import asyncio
import io
import os
import ntpath
import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import discord
from aiohttp import web
from discord import app_commands

import appconfig
import downloads
import jd as jdapi
import installer_ui as ui
import mover
import updater

appconfig.setup_logging()
try:
    CFG = appconfig.load_config()
except Exception as e:
    appconfig.fatal(f"Couldn't read the settings file.\n\n{e}")
TOKEN = CFG["token"]
CHANNEL_ID = int(CFG["channel_id"])
# Only these Discord users can click anything. The first one gets the @ping.
USER_IDS = [int(x) for x in (CFG.get("user_ids") or [CFG["user_id"]])]
USER_ID = USER_IDS[0]
PORT = int(CFG.get("port", 8765))
# "Install to ..." button puts the installer's default folder name under this root.
INSTALL_ROOT = ntpath.normpath(CFG.get("default_install_root") or "C:\\Games")
# A second button offers the same folder under Program Files. ProgramW6432 is the 64-bit one in any process.
PROGRAM_FILES = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles") or "C:\\Program Files"
# Remove the bot's message from the channel a little while after the installer finishes (or is skipped/stopped).
DELETE_WHEN_DONE = bool(CFG.get("delete_when_done", True))
DELETE_DELAY = float(CFG.get("delete_delay_seconds", 15))
# Where JDownloader's local "Deprecated API" listens (for the /downloads and /add commands).
JD_URL = CFG.get("jd_url") or "http://127.0.0.1:3128"
PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")  # looks like C:\... or \\server\...

# pywinauto/COM must stay on a single thread.
pool = ThreadPoolExecutor(max_workers=1)


def in_dms():
    """Post in the first user's DMs instead of the channel? Read each time, so the tray switch applies right away."""
    return str(appconfig.get_setting("post_to", "channel")).strip().lower() == "dm"


def ping():
    """A DM notifies you by itself, so only posts in the channel start with an @mention."""
    return "" if in_dms() else f"<@{USER_ID}> "


async def run(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(pool, lambda: fn(*args))


def short(s, n):
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


class OwnerView(discord.ui.View):
    async def interaction_check(self, interaction):
        if interaction.user.id not in USER_IDS:
            await interaction.response.send_message("This isn't yours.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction, error, item):
        # Without this, an exception in a button handler only shows Discord's generic
        # "This interaction failed" and a line in the log.
        traceback.print_exception(type(error), error, error.__traceback__)
        text = f"Something went wrong: {type(error).__name__}: {short(str(error), 300)}"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------------------
# Step 1: "Run installer.exe?" / "Pick exe to run"
# ---------------------------------------------------------------------------------------

JUNK = re.compile(r"unins|uninstall", re.I)


def find_exes(folder: Path):
    exes = [p for p in folder.rglob("*.exe") if not JUNK.search(p.name)]
    exes.sort(key=lambda p: (len(p.relative_to(folder).parts), str(p).lower()))
    return exes[:25]


class PickView(OwnerView):
    """The first prompt: run an exe, or (for a folder) move the folder somewhere first."""

    def __init__(self, exes, root, key=None, source=None, text=None):
        super().__init__(timeout=None)
        self.exes, self.root, self.key = exes, root, key
        self.source = source          # the folder, when this isn't just a single .exe
        self.text = text              # the message text, kept so Cancel can put the prompt back
        self.msg = None

        if len(exes) == 1:
            run_btn = discord.ui.Button(label="Run it", style=discord.ButtonStyle.success)

            async def on_run(interaction):
                await interaction.response.defer()
                mark_answered(self.key)
                await start_installer(interaction.message, exes[0])

            run_btn.callback = on_run
            self.add_item(run_btn)
        else:
            sel = discord.ui.Select(
                placeholder="Pick exe to run",
                options=[
                    discord.SelectOption(label=short(str(p.relative_to(root)), 100), value=str(i))
                    for i, p in enumerate(exes)
                ],
            )

            async def on_pick(interaction):
                await interaction.response.defer()
                mark_answered(self.key)
                await start_installer(interaction.message, exes[int(sel.values[0])])

            sel.callback = on_pick
            self.add_item(sel)

        if source is not None:
            move_btn = discord.ui.Button(label=short(f"📁 Move to {INSTALL_ROOT}", 80),
                                         style=discord.ButtonStyle.primary)

            async def on_move_default(interaction):
                await self.ask_move(interaction, INSTALL_ROOT)

            move_btn.callback = on_move_default
            self.add_item(move_btn)

            custom = discord.ui.Button(label="✏️ Move to…", style=discord.ButtonStyle.secondary)

            async def on_move_custom(interaction):
                await interaction.response.send_modal(MoveModal(self))

            custom.callback = on_move_custom
            self.add_item(custom)

        skip = discord.ui.Button(label="Skip", style=discord.ButtonStyle.secondary)

        async def on_skip(interaction):
            mark_answered(self.key)
            await interaction.response.edit_message(content="Skipped.", view=None)
            schedule_cleanup(interaction.message)

        skip.callback = on_skip
        self.add_item(skip)

    # ---- moving the folder -------------------------------------------------------------

    async def ask_move(self, interaction, dest_root):
        """Check the move, then ask for a final yes (it shows what will be moved and where)."""
        dest_root = os.path.normpath(str(dest_root).strip().strip('"')) if dest_root else ""
        message = interaction.message
        if not interaction.response.is_done():
            await interaction.response.defer()
        problem = mover.problem(self.source, dest_root)
        if problem:
            await interaction.followup.send(problem, ephemeral=True)
            return
        loop = asyncio.get_running_loop()
        count, total, capped = await loop.run_in_executor(None, mover.folder_stats, self.source)
        size = f"{total / 1024 ** 3:.1f} GB" if total >= 1024 ** 3 else f"{total / 1024 ** 2:.0f} MB"
        more = "+" if capped else ""
        target = mover.target_for(self.source, dest_root)
        await message.edit(
            content=(f"Move `{self.source}`\n({count}{more} files, {size})\nto `{target}`?\n"
                     f"The download folder is removed from its old place; JDownloader will no longer find the files there."),
            view=ConfirmMove(self, message, dest_root))

    async def do_move(self, message, dest_root):
        global _moving
        loop = asyncio.get_running_loop()
        await message.edit(content=f"Moving `{self.source.name}` to `{dest_root}`…", view=None)
        _moving += 1
        _working.add(message.id)
        try:
            new_path = await loop.run_in_executor(None, mover.move, self.source, dest_root)
        except Exception as e:
            traceback.print_exc()
            await message.edit(content=f"{self.text}\n\n⚠️ Couldn't move it: {short(str(e), 300)}", view=self)
            return
        finally:
            _moving -= 1
            _working.discard(message.id)
        print(f"move: {self.source} -> {new_path}")
        mark_answered(self.key)
        exes = await loop.run_in_executor(None, find_exes, new_path)
        head = f"✅ Moved to `{new_path}`"
        if not exes:
            await message.edit(content=f"{head}\nNo installer found in it.", view=None)
            schedule_cleanup(message)
            return
        text = f"{ping()}{head}\n" + (
            f"Run `{exes[0].name}`?" if len(exes) == 1 else f"Found {len(exes)} exes. Pick exe to run:")
        await message.edit(content=text, view=PickView(exes, new_path, None, source=None, text=text))


class ConfirmMove(OwnerView):
    def __init__(self, pick, message, dest_root):
        super().__init__(timeout=None)
        self.pick, self.message, self.dest_root = pick, message, dest_root
        self.busy = False

    @discord.ui.button(label="Yes, move it", style=discord.ButtonStyle.success)
    async def yes(self, interaction, button):
        # A double click would run the move twice: the second fails ("isn't a folder any more") and its error
        # message would replace the success message. Only the first click counts.
        if self.busy:
            await interaction.response.defer()
            return
        self.busy = True
        await interaction.response.defer()
        await self.pick.do_move(self.message, self.dest_root)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if self.busy:
            await interaction.response.defer()
            return
        await interaction.response.edit_message(content=self.pick.text, view=self.pick)


class MoveModal(discord.ui.Modal):
    def __init__(self, pick):
        super().__init__(title="Move this folder into…")
        self.pick = pick
        self.dest = discord.ui.TextInput(label="Folder to move it into", default=INSTALL_ROOT, max_length=250)
        self.add_item(self.dest)

    async def on_submit(self, interaction):
        await self.pick.ask_move(interaction, self.dest.value)



def schedule_cleanup(message):
    """Delete the message after a short delay so the final status can still be read."""
    if not DELETE_WHEN_DONE:
        return

    async def _go():
        await asyncio.sleep(DELETE_DELAY)
        try:
            await message.delete()
        except Exception as e:
            print(f"cleanup: couldn't delete message: {type(e).__name__}: {e}")

    asyncio.create_task(_go())


# JDownloader can notify more than once for the same download (one per archive, plus "package finished").
# A repeat is ignored while the first prompt is still unanswered (for up to 30 minutes), or within a minute of it.
# Once you've answered a prompt, the same download can be announced again (e.g. when you re-download to test).
_announced = {}   # (folder, exes) -> [time asked, answered?]
BURST_SECONDS = 60
UNANSWERED_SECONDS = 1800


def mark_answered(key):
    if key in _announced:
        _announced[key][1] = True


def is_repeat(key, now):
    for k in [k for k, (t, _) in _announced.items() if now - t > UNANSWERED_SECONDS]:
        del _announced[k]
    if key not in _announced:
        return False
    asked, answered = _announced[key]
    return (now - asked) < BURST_SECONDS or not answered


async def announce(folder: Path, manual=False):
    """Ask in the channel which installer to run. `folder` may also be a single .exe.
    Returns "posted", "none" (no exe found) or "repeat" (already asked)."""
    if folder.is_file():
        exes, root = [folder], folder.parent
    else:
        exes = await asyncio.get_running_loop().run_in_executor(None, find_exes, folder)
        root = folder
    if not exes:
        return "none"
    now = time.time()
    key = (str(folder).lower(), tuple(str(e).lower() for e in exes))
    if is_repeat(key, now):
        print(f"announce: ignoring repeat notification for {folder}")
        return "repeat"
    _announced[key] = [now, False]
    what = "Install requested" if manual else "Download finished"
    if len(exes) == 1:
        text = f"{ping()}{what}: `{folder.name}`\nRun `{exes[0].name}`?"
    else:
        text = f"{ping()}{what}: `{folder.name}`\nFound {len(exes)} exes. Pick exe to run:"
    source = None if folder.is_file() else folder
    await bot.post(text, view=PickView(exes, root, key, source=source, text=text))
    return "posted"


# ---------------------------------------------------------------------------------------
# Step 2: mirror the installer UI
# ---------------------------------------------------------------------------------------

def signature(snap, items):
    return (
        snap["title"],
        tuple(snap["texts"]),
        round(snap["progress"] or -1),
        tuple((i.kind, i.text, i.enabled, i.checked, i.value) for i in items),
    )


def build_embed(name, snap):
    desc = short("\n".join(snap["texts"]), 3500) or "*(no text read from this page)*"
    e = discord.Embed(title=short(snap["title"] or name, 250), description=desc, color=0x5865F2)
    if snap["progress"] is not None:
        e.add_field(name="Progress", value=f"{snap['progress']:.0f}%")
    e.set_footer(text=time.strftime("Updated %H:%M:%S"))
    return e


class TextModal(discord.ui.Modal):
    def __init__(self, ctl, idx, current):
        super().__init__(title="Edit field")
        self.ctl, self.idx = ctl, idx
        self.input = discord.ui.TextInput(
            label="Value", default=short(current, 4000), required=False, max_length=4000
        )
        self.add_item(self.input)

    async def on_submit(self, interaction):
        await self.ctl.act(interaction, self.ctl.session.set_text, self.idx, self.input.value)


def install_targets(value):
    """Folders to offer as "Install to ..." buttons for an install-path field: the installer's own default folder
    name under the games folder and under Program Files. Leaves out duplicates and the path that's already set."""
    if not PATH_RE.match(value or ""):
        return []
    current = value.rstrip("\\/")
    name = ntpath.basename(current)
    if not name or name.endswith(":"):
        return []
    out, seen = [], {current.lower()}
    for root in (INSTALL_ROOT, PROGRAM_FILES):
        target = ntpath.join(root, name)
        if target.lower() not in seen:
            seen.add(target.lower())
            out.append(target)
    return out


class Panel(OwnerView):
    def __init__(self, ctl):
        super().__init__(timeout=None)
        s = ctl.session

        checks = [(i, it) for i, it in enumerate(s.items) if it.kind == "check"][:25]
        radios = [(i, it) for i, it in enumerate(s.items) if it.kind == "radio"][:25]
        edits = [(i, it) for i, it in enumerate(s.items) if it.kind == "edit"][:5]
        buttons = [(i, it) for i, it in enumerate(s.items) if it.kind == "button"]

        if checks:
            sel = discord.ui.Select(
                placeholder="Checkboxes (highlighted = ticked)",
                min_values=0,
                max_values=len(checks),
                options=[
                    discord.SelectOption(
                        label=short(it.text or f"Checkbox {n + 1}", 100), value=str(i), default=it.checked
                    )
                    for n, (i, it) in enumerate(checks)
                ],
            )

            async def on_checks(interaction):
                chosen = {int(v) for v in sel.values}
                wanted = {i: (i in chosen) for i, _ in checks}
                await ctl.act(interaction, s.set_checks, wanted)

            sel.callback = on_checks
            self._add(sel)

        if radios:
            rsel = discord.ui.Select(
                placeholder="Options",
                min_values=1,
                max_values=1,
                options=[
                    discord.SelectOption(
                        label=short(it.text or f"Option {n + 1}", 100), value=str(i), default=it.checked
                    )
                    for n, (i, it) in enumerate(radios)
                ],
            )

            async def on_radio(interaction):
                await ctl.act(interaction, s.choose_radio, int(rsel.values[0]))

            rsel.callback = on_radio
            self._add(rsel)

        path_done = False
        for n, (i, it) in enumerate(edits):
            b = discord.ui.Button(
                label=short(f"✏️ {n + 1}: {it.value or '(empty)'}", 80),
                style=discord.ButtonStyle.secondary,
            )

            async def on_edit(interaction, i=i, value=it.value):
                await interaction.response.send_modal(TextModal(ctl, i, value))

            b.callback = on_edit
            self._add(b)

            # Path chooser: quick picks for the first path field on the page.
            if not path_done and PATH_RE.match(it.value or ""):
                path_done = True
                for target in install_targets(it.value):
                    in_games = target.lower().startswith(INSTALL_ROOT.rstrip("\\").lower() + "\\")
                    pb = discord.ui.Button(
                        label=short(f"📁 Install to {target}", 80),
                        style=discord.ButtonStyle.success if in_games else discord.ButtonStyle.primary,
                    )

                    async def on_target(interaction, i=i, target=target):
                        await ctl.act(interaction, s.set_text, i, target)

                    pb.callback = on_target
                    self._add(pb)

        for i, it in buttons[:10]:
            label = it.text or "(button)"
            if re.match(r"(cancel|quit|exit|no\b)", label, re.I):
                style = discord.ButtonStyle.danger
            elif re.match(r"(next|install|finish|agree|accept|yes|ok|continue|run)", label, re.I):
                style = discord.ButtonStyle.primary
            else:
                style = discord.ButtonStyle.secondary
            b = discord.ui.Button(label=short(label, 80), style=style, disabled=not it.enabled)

            async def on_button(interaction, i=i):
                await ctl.act(interaction, s.press, i)

            b.callback = on_button
            self._add(b)

        # Fixed control row
        controls = [("🔄", ctl.on_refresh), ("📸 Screenshot", ctl.on_screenshot)]
        extra = s.extra_window()
        if extra:
            async def on_close_window(interaction):
                await ctl.on_close_window(interaction, extra)

            controls.append(("✖ Close this window", on_close_window))
        controls.append(("⏹ Stop", ctl.on_stop))
        for label, handler in controls:
            b = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, row=4)
            b.callback = handler
            self._add(b)

    def _add(self, item):
        try:
            self.add_item(item)
        except ValueError:
            pass  # out of Discord component slots; drop the overflow


_controllers = []     # installer sessions (a finished one has .done set)
_moving = 0            # folder moves in progress
_working = set()        # ids of messages showing a launch or a move in progress: /clear leaves them alone


def installer_busy():
    """True while an installer is being driven or a folder is being moved: updates wait for that to finish."""
    _controllers[:] = [c for c in _controllers if not c.done]
    return bool(_controllers) or _moving > 0


def messages_in_use():
    """Ids of messages /clear must keep: deleting an open installer's panel would leave no way to control it."""
    return _working | {c.message.id for c in _controllers if not c.done}


class Controller:
    def __init__(self, session, message, name):
        self.session, self.message, self.name = session, message, name
        _controllers.append(self)
        self.view = None
        self.sig = None
        self.done = False
        self.more_until = 0         # after closing one window: wait this long for the setup to show the next
        self.lock = asyncio.Lock()

    async def show(self, snap):
        async with self.lock:
            if self.done:
                return
            new_view = Panel(self)
            old, self.view = self.view, new_view
            self.sig = signature(snap, self.session.items)
            print(f"page: {snap['title']!r} progress={snap['progress']} items="
                  f"{[(i.kind, i.text, i.enabled, i.checked) + ((i.raw,) if i.raw is not None else ()) for i in self.session.items]}")
            await self.message.edit(content=None, embed=build_embed(self.name, snap), view=new_view)
            if old:
                old.stop()

    async def finish(self, text):
        async with self.lock:
            first = not self.done
            self.done = True
            if self.view:
                self.view.stop()
            await self.message.edit(content=text, embed=None, view=None)
        if first:
            schedule_cleanup(self.message)

    async def no_window(self):
        """The installer has no window right now: the end, unless one was just closed and the setup is still running."""
        if time.time() < self.more_until and await run(self.session.setup_running):
            snap = {"title": self.name, "texts": ["That window is closed. Waiting for the installer's next one…"], "progress": None}
            if signature(snap, self.session.items) != self.sig:
                await self.show(snap)
        else:
            await self.finish("Installer window closed — probably finished ✅")

    async def on_close_window(self, interaction, target):
        """Close only the extra window on screen. Asks first when that could stop more than the window."""
        await interaction.response.defer()
        busy = await run(self.session.running_under, target[1])
        why = None
        if busy:
            why = f"It's still running **{short(', '.join(sorted(set(busy))), 200)}**, which would stop too."
        elif self.session.items:
            why = "It has buttons of its own, so it may not be finished."
        if why:
            await interaction.followup.send(f"Close this window? {why}", view=CloseChoice(self, target), ephemeral=True)
        else:
            await self.close_window(interaction, target)

    async def close_window(self, interaction, target, force=False):
        result = await run(self.session.close_window, target, force)
        print(f"close window: {result} (force={force})")
        if result == "gone":
            await interaction.followup.send("The installer already moved on from that window.", ephemeral=True)
        elif result == "open":
            if force:
                await interaction.followup.send("I couldn't close that window.", ephemeral=True)
            else:
                await interaction.followup.send(
                    "That window didn't close when asked. **Force it** ends that one program, and anything it started. "
                    "The installer itself keeps running.", view=CloseChoice(self, target, force=True), ephemeral=True)
        else:
            self.more_until = time.time() + 120
        snap = await run(self.session.settle)
        if snap is None:
            await self.no_window()
        else:
            await self.show(snap)

    async def act(self, interaction, fn, *args):
        await interaction.response.defer()
        try:
            print(f"action: {getattr(fn, '__name__', fn)} args={args!r}")
            await run(fn, *args)
        except IndexError:
            # A stale click (double-click, or the page already moved on): the control isn't there any more.
            print("action: stale click, that control is no longer on the page")
            await interaction.followup.send(
                "That button isn't on the page any more (the installer already moved on).", ephemeral=True)
        except Exception as e:
            traceback.print_exc()
            await interaction.followup.send(
                f"Action failed: {type(e).__name__}: {short(str(e), 300)}", ephemeral=True)
        snap = await run(self.session.settle)
        if snap is None:
            await self.no_window()
        else:
            await self.show(snap)

    async def on_refresh(self, interaction):
        await interaction.response.defer()
        snap = await run(self.session.refresh)
        if snap is None:
            await self.no_window()
        else:
            await self.show(snap)

    async def on_screenshot(self, interaction):
        await interaction.response.defer()
        try:
            data = await run(self.session.screenshot)
            await interaction.followup.send(file=discord.File(io.BytesIO(data), "installer.png"))
        except Exception as e:
            await interaction.followup.send(f"Screenshot failed: {short(str(e), 300)}", ephemeral=True)

    async def on_stop(self, interaction):
        # Installers usually grey out Cancel while installing, so offer a real kill as well.
        await interaction.response.send_message(
            "Stop what?\n**Kill installer** force-quits it right now (a half-finished install may be left behind).\n"
            "**Stop watching** leaves it running and just closes this panel.",
            view=StopChoice(self), ephemeral=True)

    async def kill_installer(self):
        n = await run(self.session.kill)
        print(f"kill: terminated {n} process(es)")
        await self.finish("Installer killed ⛔")

    async def stop_watching(self):
        await self.finish("Session ended (the installer was left running).")

    async def autorefresh(self):
        """Keeps the panel current during progress pages without you pressing refresh."""
        misses = 0
        fails = 0
        while not self.done:
            await asyncio.sleep(5)
            if self.done:
                return
            try:
                snap = await run(self.session.refresh)
            except Exception:
                fails += 1
                if fails <= 3:  # don't flood the log every 5 s
                    print("autorefresh: reading the installer failed")
                    traceback.print_exc()
                continue
            if snap is None:
                misses += 1
                if misses >= 3:
                    try:
                        await self.no_window()      # ends the loop unless it's still waiting for the next window
                    except Exception:
                        print("autorefresh: couldn't update the Discord panel")
                        traceback.print_exc()
                continue
            misses = 0
            if signature(snap, self.session.items) != self.sig:
                try:
                    await self.show(snap)
                except Exception:
                    print("autorefresh: couldn't update the Discord panel")
                    traceback.print_exc()


class CloseChoice(OwnerView):
    """Confirms closing one window, or offers to force it."""

    def __init__(self, ctl, target, force=False):
        super().__init__(timeout=120)
        self.ctl, self.target, self.force = ctl, target, force
        self.go.label = "Force it" if force else "Close it"

    @discord.ui.button(label="Close it", style=discord.ButtonStyle.danger)
    async def go(self, interaction, button):
        await interaction.response.edit_message(content="Closing that window…", view=None)
        await self.ctl.close_window(interaction, self.target, self.force)
        await interaction.edit_original_response(content="Done.")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(content="OK, nothing changed.", view=None)


class StopChoice(OwnerView):
    def __init__(self, ctl):
        super().__init__(timeout=120)
        self.ctl = ctl

    @discord.ui.button(label="Kill installer", style=discord.ButtonStyle.danger)
    async def kill(self, interaction, button):
        await interaction.response.edit_message(content="Killing the installer…", view=None)
        await self.ctl.kill_installer()
        await interaction.edit_original_response(content="Installer killed.")

    @discord.ui.button(label="Stop watching", style=discord.ButtonStyle.secondary)
    async def watch(self, interaction, button):
        await interaction.response.edit_message(content="Stopped watching.", view=None)
        await self.ctl.stop_watching()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        await interaction.response.edit_message(content="OK, nothing changed.", view=None)


async def start_installer(message, exe: Path):
    _working.add(message.id)
    try:
        await _start_installer(message, exe)
    finally:
        _working.discard(message.id)     # from here on its Controller, if any, protects it


async def _start_installer(message, exe: Path):
    session = ui.InstallerSession(str(exe))
    await message.edit(content=f"Launching `{exe.name}`…", embed=None, view=None)
    try:
        await run(session.launch)
        snap = await run(session.wait_for_window, 45)
    except Exception as e:
        traceback.print_exc()
        await message.edit(content=f"Couldn't start `{exe.name}`: {type(e).__name__}: {short(str(e), 500)}")
        return
    if snap is None:
        await message.edit(
            content=f"Started `{exe.name}` but no window appeared (UAC prompt? silent installer?)."
        )
        return
    ctl = Controller(session, message, exe.name)
    await ctl.show(snap)
    asyncio.create_task(ctl.autorefresh())


# ---------------------------------------------------------------------------------------
# Local HTTP endpoint that notify.py (called by JDownloader) posts to
# ---------------------------------------------------------------------------------------

async def handle_new(request):
    data = await request.json()
    folder = Path(data["folder"])
    if not (folder.is_dir() or (folder.is_file() and folder.suffix.lower() == ".exe")):
        return web.json_response({"ok": False, "error": "not a folder or an .exe"}, status=400)
    asyncio.create_task(announce(folder, manual=bool(data.get("manual"))))
    return web.json_response({"ok": True})


class UpdateOffer(OwnerView):
    """'Update available' with Update now / Later (also used for the ephemeral reply to /update)."""

    def __init__(self, manager, upd):
        super().__init__(timeout=None)
        self.manager, self.upd = manager, upd

    @discord.ui.button(label="Update now", style=discord.ButtonStyle.success)
    async def now(self, interaction, button):
        await interaction.response.defer()
        try:
            await self.manager.apply(self.upd)
        except updater.UpdateError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return
        for action in (interaction.message.delete(), interaction.edit_original_response(content="Updating…", view=None)):
            try:
                await action
            except Exception:
                pass

    @discord.ui.button(label="Later", style=discord.ButtonStyle.secondary)
    async def later(self, interaction, button):
        await interaction.response.defer()
        try:
            await interaction.message.delete()
        except Exception:
            await interaction.edit_original_response(content="OK.", view=None)


class OwnerTree(app_commands.CommandTree):
    """Slash commands are owner-only too."""

    async def interaction_check(self, interaction):
        # Logged so that "The application did not respond" can be told apart: did the command get here at all, and how late?
        late = (discord.utils.utcnow() - interaction.created_at).total_seconds()
        print(f"command: /{(interaction.data or {}).get('name')} in {'the server' if interaction.guild_id else 'a DM'}, "
              f"{late:.1f}s after it was sent")
        if interaction.user.id not in USER_IDS:
            await interaction.response.send_message("This isn't yours.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction, error):
        traceback.print_exception(type(error), error, error.__traceback__)
        text = f"Something went wrong: {type(error).__name__}: {short(str(error), 300)}"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except Exception:
            pass


class InstallerBot(discord.Client):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Say outright where the commands work (the server and DMs with the bot) instead of relying on Discord's defaults.
        self.tree = OwnerTree(
            self, allowed_installs=app_commands.AppInstallationType(guild=True, user=False),
            allowed_contexts=app_commands.AppCommandContext(guild=True, dm_channel=True, private_channel=False))
        self.jd = jdapi.JD(JD_URL)
        downloads.register(self.tree, self.jd, USER_IDS, lambda: self.post if in_dms() else None)
        self._synced = False
        self._started = False
        self._clearing = False
        self.updater = updater.UpdateManager(self._say, self._unsay, self._offer_update, installer_busy)

        @self.tree.command(name="update", description="Check for a new version of the bot")
        async def update_cmd(interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            text, upd = await self.updater.check()
            kwargs = {"view": UpdateOffer(self.updater, upd)} if upd else {}
            await interaction.followup.send(text, ephemeral=True, **kwargs)

        @self.tree.command(name="install", description="Run an installer that's already on this PC")
        @app_commands.describe(path="Path to an installer .exe, or a folder that contains one")
        async def install(interaction: discord.Interaction, path: str):
            # Answer first: Discord gives up after 3 seconds, and looking through a big folder can take longer.
            await interaction.response.defer(ephemeral=True)
            p = Path(path.strip().strip('"').strip("'"))
            if not (p.is_dir() or (p.is_file() and p.suffix.lower() == ".exe")):
                await interaction.followup.send(
                    f"I can't find an .exe or a folder at `{short(str(p), 200)}`.", ephemeral=True)
                return
            result = await announce(p, manual=True)
            msg = {"posted": "Posted in your DMs: pick it there." if in_dms() else "Posted in the channel: pick it there.",
                   "none": "I couldn't find an installer .exe in that folder.",
                   "repeat": "I'm already asking about that one, scroll up to the existing prompt."}[result]
            await interaction.followup.send(msg, ephemeral=True)

        @self.tree.command(name="clear", description="Delete all of the bot's messages in this channel or DM")
        async def clear(interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            await interaction.followup.send(await self._clear(interaction), ephemeral=True)

        @self.tree.command(name="dmmode", description="Choose where the bot posts: your DMs or the channel")
        @app_commands.describe(mode="On: everything goes to your DMs. Off: everything goes to the channel.")
        @app_commands.choices(mode=[app_commands.Choice(name="On", value="on"), app_commands.Choice(name="Off", value="off")])
        async def dmmode(interaction: discord.Interaction, mode: str):
            await interaction.response.defer(ephemeral=True)
            await interaction.followup.send(await self._set_dm_mode(mode == "on"), ephemeral=True)

    async def _set_dm_mode(self, on):
        """Same switch as "Post in my DMs" in the tray. Returns what to tell the user."""
        try:
            appconfig.update_config(post_to="dm" if on else "channel")
        except Exception as e:
            print(f"dmmode: couldn't save the setting: {type(e).__name__}: {e}")
            return f"I couldn't save the setting: {short(str(e), 300)}"
        try:
            import tray
            tray.refresh()      # its checkmark
        except Exception as e:  # the bot also works without a tray icon
            print(f"dmmode: couldn't update the tray menu: {type(e).__name__}: {e}")
        print(f"dmmode: posting in {'DMs' if on else 'the channel'}")
        msg = await self.show_destination()
        if not on:
            return f"DM mode is off. I'll post in <#{CHANNEL_ID}>."
        if msg.channel.id == CHANNEL_ID:
            return ("DM mode is on, but Discord didn't let me DM you, so I'm still posting in the channel. Allow direct messages "
                    "in this server's Privacy Settings.")
        return "DM mode is on. I'll post in your DMs." if len(USER_IDS) == 1 else f"DM mode is on. I'll post in <@{USER_ID}>'s DMs."

    async def _channel(self):
        return self.get_channel(CHANNEL_ID) or await self.fetch_channel(CHANNEL_ID)

    async def _dm(self):
        user = self.get_user(USER_ID) or await self.fetch_user(USER_ID)
        return user.dm_channel or await user.create_dm()

    async def post(self, content=None, **kwargs):
        """Send a message to wherever the settings say: the channel, or the first user's DMs. If Discord refuses the DM,
        it goes to the channel with a note, so nothing gets lost."""
        if in_dms():
            try:
                return await (await self._dm()).send(content, **kwargs)
            except (discord.Forbidden, discord.NotFound) as e:
                print(f"dm: Discord refused it, using the channel instead: {type(e).__name__}: {e}")
                note = ("⚠️ Discord didn't let me DM you, so I'm posting here. In this server's Privacy Settings, "
                        "allow direct messages.")
                content = f"<@{USER_ID}> {content or ''}\n{note}"
        return await (await self._channel()).send(content, **kwargs)

    async def show_destination(self):
        """Posted after the switch (tray or /dmmode), to show where messages go from now on (and that DMs get through)."""
        return await self.post(f"{ping()}I'll post here from now on.", delete_after=60)

    async def _say(self, text, delete_after=None):
        return await self.post(text, delete_after=delete_after)

    async def _unsay(self, message_id):
        # The setting may have changed since it was posted, or the DM was refused: look in both places.
        places = [self._dm, self._channel] if in_dms() else [self._channel, self._dm]
        for n, place in enumerate(places):
            try:
                await (await place()).get_partial_message(message_id).delete()
                return
            except discord.HTTPException:
                if n == len(places) - 1:
                    raise

    async def _clear(self, interaction):
        """Delete this bot's messages that were in the channel when /clear was used. Returns what to tell the user."""
        # Without this permission Discord returns an empty history instead of an error.
        if interaction.guild_id is not None and not interaction.app_permissions.read_message_history:
            return "I need the **Read Message History** permission in this channel to find my messages."
        if self._clearing:
            return "I'm already clearing messages."
        self._clearing = True
        deleted = kept = failed = 0
        started = time.time()
        try:
            async for m in interaction.channel.history(limit=None, before=interaction.created_at):
                if m.author.id != self.user.id:
                    continue
                if m.id in messages_in_use():
                    kept += 1
                    continue
                try:
                    await m.delete()
                    deleted += 1
                except discord.NotFound:
                    pass        # something else removed it first
                except discord.HTTPException as e:
                    failed += 1
                    print(f"clear: couldn't delete a message: {type(e).__name__}: {e}")
        except discord.Forbidden:
            return "Discord doesn't let me read this channel."
        finally:
            self._clearing = False
        if interaction.guild_id is None or interaction.channel_id == CHANNEL_ID:
            # Those prompts are gone, so the same download may be announced again.
            for entry in _announced.values():
                if entry[0] < started:
                    entry[1] = True
        print(f"clear: deleted {deleted}, kept {kept}, failed {failed}")
        text = f"Deleted {deleted} message{'' if deleted == 1 else 's'}." if deleted else "There was nothing to delete."
        if kept:
            text += " I kept what belongs to an installer or move that's still running."
        if failed:
            text += f" I couldn't delete {failed}; details are in the log."
        return text

    async def _offer_update(self, upd):
        await self.post(
            f"{ping()}Update available: **{upd.label}** (you have {updater.current_label()}).",
            view=UpdateOffer(self.updater, upd))

    async def on_ready(self):
        # Global commands work both in the server and in DMs. Older versions registered them in the server instead;
        # those copies are removed, or every command would be listed twice.
        if not self._synced:
            try:
                synced = await self.tree.sync()
                self._synced = True
                app = self.application
                print(f"Connected as {self.user}, application {app and app.id}, {len(synced)} commands registered for the server and DMs")
                if app and app.interactions_endpoint_url:
                    print("WARNING: this application has an Interactions Endpoint URL, so Discord sends commands there and "
                          "not to this bot. Clear it in the Developer Portal under General Information.")
                print("Slash commands ready: /downloads, /add, /install, /update, /clear, /dmmode")
                guild = (await self._channel()).guild
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
            except discord.Forbidden:
                print("Slash commands may be missing in your server: the bot needs the 'applications.commands' scope. "
                      "Re-invite it with that scope ticked (README, step 2).")
            except Exception as e:
                print(f"Couldn't register slash commands: {type(e).__name__}: {e}")
        if not self._started:        # on_ready also fires after every reconnect; start the updater once
            self._started = True
            print(f"JD Installer Bot {updater.current_label()}")
            await self.updater.announce_result()
            asyncio.create_task(self.updater.run_loop())

    async def setup_hook(self):
        app = web.Application()
        app.add_routes([web.post("/new", handle_new)])
        runner = web.AppRunner(app)
        await runner.setup()
        # Localhost only. Retry briefly so a "Restart bot" from the tray can take over the port
        # from the copy that is still shutting down.
        for attempt in range(15):
            try:
                await web.TCPSite(runner, "127.0.0.1", PORT).start()
                break
            except OSError:
                if attempt == 14:
                    raise
                await asyncio.sleep(1)


bot = InstallerBot(intents=discord.Intents.default())

if __name__ == "__main__":
    try:
        import tray

        tray.start(bot)
    except Exception as e:  # the bot works fine without a tray icon
        print("Tray icon unavailable:", e)
    bot.run(TOKEN)
