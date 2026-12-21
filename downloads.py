"""Discord slash commands that show and control JDownloader: /downloads (live panel) and /add (add links).

The panel is a normal channel message (not an interaction reply) so it can keep updating past Discord's
15-minute interaction-token limit. It refreshes itself every few seconds for a while, then asks you to
press Refresh."""
import asyncio
import json
import os
import time
import traceback

import discord

import jd as jdapi

REFRESH_SECONDS = 5
AUTO_REFRESH_MINUTES = 20
LIST_LINES = 10          # packages shown in the overview text
FILES_PER_PAGE = 8       # files shown at once in a package's detail view (Discord allows 10 embeds in a message)

_active = None           # the one live panel; opening a new one removes the old


# ---- formatting ---------------------------------------------------------------------

def size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def eta(seconds):
    s = int(seconds or 0)
    if s <= 0:
        return ""
    if s >= 3600:
        return f"{s // 3600}h {s % 3600 // 60}m"
    if s >= 60:
        return f"{s // 60}m {s % 60}s"
    return f"{s}s"


def fraction(item):
    if item.get("finished"):
        return 1.0
    total = item.get("bytesTotal") or 0
    return min(1.0, (item.get("bytesLoaded") or 0) / total) if total > 0 else 0.0


def bar(frac, width=10):
    filled = int(round(frac * width))
    return "▰" * filled + "▱" * (width - filled)


def clip(s, n):
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def clip_middle(s, n):
    """Shorten a file name but keep its end: ".part12.rar" is what tells the files of a package apart."""
    s = s or ""
    tail = min(20, n // 2)
    return s if len(s) <= n else s[: n - 1 - tail] + "…" + s[-tail:]


def plain(name):
    """Show a name as it is: Discord would turn "_--_." into italics and hide the underscores."""
    return discord.utils.escape_markdown(name)


def wait_left(link):
    """Seconds until JDownloader goes on with a file it is holding back (hoster wait time, download limit, site
    block...), or 0 if it isn't waiting or doesn't know for how long. JDownloader counts in milliseconds."""
    adv = link.get("advancedStatus") or {}
    progress, reason = adv.get("PluginProgress") or {}, adv.get("ConditionalSkipReason") or {}
    ms = progress.get("current") if progress.get("id") == "WAIT" else reason.get("timeout")
    return max(0, ms / 1000) if isinstance(ms, (int, float)) else 0


def wait_line(seconds, live=True):
    """Countdown. Discord shows <t:...> in the reader's own time zone, and keeps the relative form (:R) counting by
    itself, which is what's left once the panel stops updating."""
    at = int(time.time() + seconds)
    return f"⏱️ **{eta(max(1, seconds))}** left, tries again at <t:{at}:T>" if live else f"⏱️ Tries again <t:{at}:R>"


def icon(item):
    if item.get("finished"):
        return "✅"
    if item.get("enabled") is False:
        return "⏸"
    if wait_left(item):
        return "⏱️"
    if item.get("running") or (item.get("speed") or 0) > 0:
        return "⬇️"
    return "⏳"


def detail_line(item, status_len=40):
    bits = [f"{bar(fraction(item))} {fraction(item) * 100:.0f}%"]
    total = item.get("bytesTotal") or 0
    if total:
        bits.append(f"{size(item.get('bytesLoaded'))}/{size(total)}")
    if (item.get("speed") or 0) > 0:
        bits.append(f"{size(item['speed'])}/s")
        e = eta(item.get("eta"))
        if e:
            bits.append(f"ETA {e}")
    status = item.get("status")
    if status and not item.get("finished"):
        bits.append(clip(status, status_len))
    return " · ".join(bits)


def short_names(names):
    """Leave out the start that all files of a package share ("Some_Game.part1.rar" -> "part1.rar"). It's the package's
    name again, and on a phone it pushes the part that differs out of sight."""
    start = os.path.commonprefix(names) if len(set(names)) > 1 else ""
    cut = max((start.rfind(c) for c in " _-.[("), default=-1) + 1
    if cut < 8 or any("." not in n[cut:].strip(" _-.") for n in names):     # never leave just "rar"
        return list(names)
    return [n[cut:].lstrip(" _-.") for n in names]


def reason_of(link):
    """Why an unfinished file isn't downloading, as JDownloader puts it, or ""."""
    return "" if link.get("finished") or (link.get("speed") or 0) > 0 else link.get("status") or ""


def file_card(link, name, shared_reason="", live=True):
    """One embed per file: its own box, with a coloured edge that shows its state."""
    left = 0 if link.get("finished") or link.get("enabled") is False else wait_left(link)
    colour = {"✅": discord.Colour.green(), "⏸": discord.Colour.light_grey(), "⬇️": discord.Colour.blurple(),
              "⏱️": discord.Colour.orange()}.get(icon(link), discord.Colour.dark_grey())
    # The reason is left out when the box at the top already gives it for all files.
    lines = [detail_line({**link, "status": None} if shared_reason or left else link, 100)]
    if left:
        if not shared_reason:
            lines.append(clip(reason_of(link), 150))
        lines.append(wait_line(left, live))
    return discord.Embed(title=f"{icon(link)} {plain(clip_middle(name, 60))}",
                         description="\n".join(l for l in lines if l), colour=colour)


def sort_packages(pkgs):
    # Unfinished first, running ones at the top.
    return sorted(pkgs, key=lambda p: (bool(p.get("finished")), not (p.get("running") or (p.get("speed") or 0) > 0)))


# ---- views --------------------------------------------------------------------------

class OwnerView(discord.ui.View):
    def __init__(self, ctl):
        super().__init__(timeout=None)
        self.ctl = ctl

    async def interaction_check(self, interaction):
        if interaction.user.id not in self.ctl.user_ids:
            await interaction.response.send_message("This isn't yours.", ephemeral=True)
            return False
        return True

    async def on_error(self, interaction, error, item):
        traceback.print_exception(type(error), error, error.__traceback__)
        text = f"Something went wrong: {type(error).__name__}: {clip(str(error), 300)}"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except Exception:
            pass


def _button(view, label, callback, style=discord.ButtonStyle.secondary, row=None, disabled=False):
    b = discord.ui.Button(label=label, style=style, row=row, disabled=disabled)
    b.callback = callback
    view.add_item(b)
    return b


class AddModal(discord.ui.Modal):
    def __init__(self, ctl_or_jd):
        super().__init__(title="Add links to JDownloader")
        self.ctl = ctl_or_jd if isinstance(ctl_or_jd, Controller) else None
        self.jd = ctl_or_jd.jd if self.ctl else ctl_or_jd
        self.links = discord.ui.TextInput(
            label="Links (one per line)", style=discord.TextStyle.paragraph, required=True, max_length=4000)
        self.start = discord.ui.TextInput(
            label="Start downloading right away? (yes/no)", default="yes", required=False, max_length=5)
        self.add_item(self.links)
        self.add_item(self.start)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True)
        text = "\n".join(ln.strip() for ln in self.links.value.splitlines() if ln.strip())
        count = len(text.splitlines())
        if not count:
            await interaction.followup.send("Nothing to add.", ephemeral=True)
            return
        autostart = (self.start.value or "yes").strip().lower() not in ("n", "no", "false", "0")
        try:
            await self.jd.add_links(text, autostart)
        except jdapi.JDError as e:
            await interaction.followup.send(f"Couldn't add links: {e}", ephemeral=True)
            return
        note = "They'll appear in the list in a few seconds." if autostart else "They're in JDownloader's link grabber."
        await interaction.followup.send(f"Sent {count} line(s) to JDownloader. {note}", ephemeral=True)
        if self.ctl:
            self.ctl.restart_auto()
            await asyncio.sleep(2)
            await self.ctl.refresh(force=True)

    async def on_error(self, interaction, error):
        traceback.print_exception(type(error), error, error.__traceback__)
        try:
            msg = f"Something went wrong: {type(error).__name__}: {clip(str(error), 300)}"
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            pass


class Controller:
    """One live panel message: an overview of all packages, a package detail page, or a remove confirmation."""

    def __init__(self, jd, user_ids):
        self.jd, self.user_ids = jd, user_ids
        self.message = None
        self.view = None
        self.mode = "list"          # list | detail | confirm
        self.pkg_id = None
        self.page = 0               # of the files in the detail page
        self.sig = None
        self.lock = asyncio.Lock()
        self.task = None
        self.auto = True
        self.closed = False
        self.errors = 0

    # ---- building ---------------------------------------------------------------

    async def build(self):
        """Returns (list of embeds, view)."""
        try:
            if self.mode == "list":
                return await self._build_list()
            return await self._build_detail()
        except jdapi.JDUnavailable as e:
            embed = discord.Embed(title="JDownloader", description=f"⚠️ {e}", colour=discord.Colour.orange())
            view = OwnerView(self)
            _button(view, "🔄", self.on_refresh)
            _button(view, "✖ Close", self.on_close)
            return [embed], view

    def _footer(self, embed):
        embed.set_footer(text="Updates automatically" if self.auto else "Auto-update paused: press 🔄")
        return embed

    async def _build_list(self):
        state, speed, pkgs = await asyncio.gather(self.jd.state(), self.jd.speed(), self.jd.packages())
        pkgs = sort_packages(pkgs)
        active = [p for p in pkgs if not p.get("finished")]
        total = sum(p.get("bytesTotal") or 0 for p in active)
        loaded = sum(p.get("bytesLoaded") or 0 for p in active)
        head = f"**{state or 'UNKNOWN'}** · {size(speed)}/s"
        if total:
            head += f" · {len(active)} active · {size(loaded)}/{size(total)} ({loaded / total * 100:.0f}%)"
        lines = [head, ""]
        waits = await self._package_waits(pkgs[:LIST_LINES])
        for p in pkgs[:LIST_LINES]:
            left = waits.get(p["uuid"])
            lines.append(f"{'⏱️' if left else icon(p)} **{plain(clip(p.get('name'), 60))}**\n{detail_line(p)}"
                         + (f"\n{wait_line(left, self.auto)}" if left else ""))
        if len(pkgs) > LIST_LINES:
            lines.append(f"…and {len(pkgs) - LIST_LINES} more")
        if not pkgs:
            lines.append("Nothing in the download list.")
        embed = discord.Embed(title="JDownloader downloads", description=clip("\n".join(lines), 4000),
                              colour=discord.Colour.blurple())
        self._footer(embed)

        view = OwnerView(self)
        running = state == "RUNNING"
        paused = state == "PAUSE"
        _button(view, "▶ Resume" if paused else "▶ Start", self.on_start,
                discord.ButtonStyle.success, row=0, disabled=running)
        _button(view, "⏸ Pause", self.on_pause, row=0, disabled=not running)
        _button(view, "⏹ Stop", self.on_stop, discord.ButtonStyle.danger, row=0,
                disabled=state in ("STOPPED", "STOPPING", "IDLE"))
        _button(view, "➕ Add links", self.on_add, discord.ButtonStyle.primary, row=0)
        _button(view, "🔄", self.on_refresh, row=0)
        if pkgs:
            # No progress in here: a changed option means a new dropdown, and that closes the one you have open.
            # The text above the buttons shows the progress.
            options = [
                discord.SelectOption(label=clip(p.get("name") or "?", 100), value=str(p["uuid"]),
                                     description="Paused" if p.get("enabled") is False else None)
                for p in pkgs[:25]
            ]
            sel = discord.ui.Select(placeholder="Manage a package…", options=options, row=1)
            sel.callback = self.on_pick
            view.add_item(sel)
        _button(view, "✖ Close", self.on_close, row=2)
        return [embed], view

    async def _package_waits(self, pkgs):
        """{package id: seconds until its first waiting file goes on}, for packages where nothing is downloading."""
        ids = [p["uuid"] for p in pkgs
               if not p.get("finished") and p.get("enabled") is not False and not (p.get("speed") or 0) > 0]
        waits = {}
        for l in (await self.jd.links(*ids) if ids else []):
            left = 0 if l.get("finished") or l.get("enabled") is False else wait_left(l)
            if left:
                pid = l.get("packageUUID")
                waits[pid] = min(left, waits.get(pid, left))
        return waits

    async def _build_detail(self):
        pkgs = await self.jd.packages()
        pkg = next((p for p in pkgs if p["uuid"] == self.pkg_id), None)
        if pkg is None:          # finished and removed, or removed elsewhere
            self.mode, self.pkg_id = "list", None
            return await self._build_list()
        if self.mode == "confirm":
            embed = discord.Embed(
                title="Remove this package?",
                description=f"**{clip(pkg.get('name'), 100)}**\nIt's removed from JDownloader's list. "
                            f"Files already on disk are kept.",
                colour=discord.Colour.red())
            view = OwnerView(self)
            _button(view, "Yes, remove", self.on_remove_yes, discord.ButtonStyle.danger)
            _button(view, "Cancel", self.on_back)
            return [embed], view

        links = await self.jd.links(self.pkg_id)
        links.sort(key=lambda l: (bool(l.get("finished")), not l.get("running")))
        waiting = [wait_left(l) for l in links if not l.get("finished") and l.get("enabled") is not False and wait_left(l)]
        reasons = {reason_of(l) for l in links if not l.get("finished")}
        shared = reasons.pop() if len(reasons) == 1 else ""
        hosts = sorted({l["host"] for l in links if l.get("host")})
        done = sum(bool(l.get("finished")) for l in links)
        pages = max(1, -(-len(links) // FILES_PER_PAGE))
        self.page = min(self.page, pages - 1)
        first = self.page * FILES_PER_PAGE
        shown = links[first:first + FILES_PER_PAGE]

        lines = [detail_line({**pkg, "status": None} if shared else pkg),
                 f"{done} of {len(links)} files done" + (f" · {clip(', '.join(hosts), 80)}" if hosts else "")]
        if shared:
            lines.append(f"**{clip(shared, 150)}**")
        if waiting and shared:
            lines.append(wait_line(min(waiting), self.auto))
        lines.append(f"`{clip(pkg.get('saveTo') or '', 120)}`")
        head = discord.Embed(title=clip(f"{'⏱️' if waiting and shared else icon(pkg)} {plain(pkg.get('name') or '?')}", 250),
                             description="\n".join(lines), colour=discord.Colour.blurple())
        names = short_names([l.get("name") or "?" for l in links])[first:first + FILES_PER_PAGE]
        embeds = [head] + [file_card(l, n, shared, self.auto) for l, n in zip(shown, names)]
        if pages > 1:
            head.description += f"\nFiles {first + 1}-{first + len(shown)} of {len(links)}"
        self._footer(embeds[-1])
        view = OwnerView(self)
        paused = pkg.get("enabled") is False
        _button(view, "▶ Resume" if paused else "⏸ Pause", self.on_toggle_pkg, row=0)
        _button(view, "⚡ Force start", self.on_force, row=0)
        _button(view, "🗑 Remove", self.on_remove, discord.ButtonStyle.danger, row=0)
        _button(view, "⬅ Back", self.on_back, row=0)
        _button(view, "🔄", self.on_refresh, row=0)
        if pages > 1:
            _button(view, "◀ Files", self.on_page_back, row=1, disabled=self.page == 0)
            _button(view, "Files ▶", self.on_page_next, row=1, disabled=self.page == pages - 1)
        _button(view, "✖ Close", self.on_close, row=1)
        return embeds, view

    # ---- updating the message ------------------------------------------------------

    @staticmethod
    def _view_sig(view):
        out = []
        for c in view.children:
            # Sorted: packages change places when one starts or finishes, which isn't worth a new dropdown either.
            opts = tuple(sorted((o.value, o.label, o.description or "") for o in getattr(c, "options", []) or []))
            out.append((c.type.value, getattr(c, "label", None), c.disabled, opts))
        return tuple(out)

    async def refresh(self, force=False):
        async with self.lock:
            if self.closed or self.message is None:
                return
            embeds, view = await self.build()
            sig = (json.dumps([e.to_dict() for e in embeds], sort_keys=True), self._view_sig(view))
            if sig == self.sig and not force:
                view.stop()
                return
            same_buttons = self.sig is not None and self.sig[1] == sig[1]
            self.sig = sig
            if same_buttons and not force:
                # Only the text changed. New buttons would close a dropdown you have open, every few seconds.
                view.stop()
                await self.message.edit(embeds=embeds)
                return
            old, self.view = self.view, view
            await self.message.edit(embeds=embeds, view=view)
            if old:
                old.stop()

    def attach(self, message, view):
        self.message, self.view = message, view
        self.sig = (None, self._view_sig(view))
        self.restart_auto()

    def restart_auto(self):
        self.auto = True
        if self.task and not self.task.done():
            self.task.cancel()
        self.task = asyncio.create_task(self._auto_loop())

    async def _auto_loop(self):
        end = time.time() + AUTO_REFRESH_MINUTES * 60
        while time.time() < end and not self.closed:
            await asyncio.sleep(REFRESH_SECONDS)
            try:
                await self.refresh()
            except discord.NotFound:
                self.closed = True
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.errors += 1
                if self.errors <= 3:
                    print(f"downloads panel refresh failed: {type(e).__name__}: {e}")
        if not self.closed:
            self.auto = False
            try:
                await self.refresh(force=True)
            except Exception:
                pass

    async def close(self):
        self.closed = True
        if self.task and not self.task.done():
            self.task.cancel()
        try:
            if self.message:
                await self.message.delete()
        except Exception:
            pass

    # ---- button handlers -----------------------------------------------------------

    async def _do(self, interaction, fn, *args):
        await interaction.response.defer()
        try:
            await fn(*args)
        except jdapi.JDError as e:
            await interaction.followup.send(f"JDownloader said no: {e}", ephemeral=True)
        self.restart_auto()
        await asyncio.sleep(0.4)       # give JDownloader a moment to apply the change
        await self.refresh(force=True)

    async def on_start(self, interaction):
        async def go():
            if await self.jd.state() == "PAUSE":
                await self.jd.pause(False)
            else:
                await self.jd.start()

        await self._do(interaction, go)

    async def on_pause(self, interaction):
        await self._do(interaction, self.jd.pause, True)

    async def on_stop(self, interaction):
        await self._do(interaction, self.jd.stop)

    async def on_refresh(self, interaction):
        await self._do(interaction, asyncio.sleep, 0)

    async def on_close(self, interaction):
        global _active
        await interaction.response.defer()
        if _active is self:
            _active = None
        await self.close()

    async def on_add(self, interaction):
        await interaction.response.send_modal(AddModal(self))

    async def on_pick(self, interaction):
        self.pkg_id = int(interaction.data["values"][0])
        self.mode, self.page = "detail", 0
        await self._do(interaction, asyncio.sleep, 0)

    async def on_back(self, interaction):
        self.mode, self.pkg_id = "list", None
        await self._do(interaction, asyncio.sleep, 0)

    async def on_page_back(self, interaction):
        self.page = max(0, self.page - 1)
        await self._do(interaction, asyncio.sleep, 0)

    async def on_page_next(self, interaction):
        self.page += 1      # _build_detail keeps it in range
        await self._do(interaction, asyncio.sleep, 0)

    async def on_toggle_pkg(self, interaction):
        async def go():
            pkgs = await self.jd.packages()
            pkg = next((p for p in pkgs if p["uuid"] == self.pkg_id), None)
            paused = pkg is not None and pkg.get("enabled") is False
            await self.jd.set_package_enabled(self.pkg_id, paused)      # paused -> enable, running -> disable

        await self._do(interaction, go)

    async def on_force(self, interaction):
        await self._do(interaction, self.jd.force_start_package, self.pkg_id)

    async def on_remove(self, interaction):
        self.mode = "confirm"
        await self._do(interaction, asyncio.sleep, 0)

    async def on_remove_yes(self, interaction):
        pid = self.pkg_id
        self.mode, self.pkg_id = "list", None
        await self._do(interaction, self.jd.remove_package, pid)


# ---- slash commands -----------------------------------------------------------------

def register(tree, jd, user_ids, elsewhere=lambda: None):
    """`elsewhere()` returns a send function if the panel belongs somewhere else than where the command is used
    (the bot is set to post in DMs), otherwise None."""
    @tree.command(name="downloads", description="Show and control your JDownloader downloads")
    async def downloads(interaction: discord.Interaction):
        global _active
        send = elsewhere() if interaction.guild_id is not None else None
        await interaction.response.send_message("Opening the downloads panel…", ephemeral=True)
        if _active is not None:
            await _active.close()
        ctl = Controller(jd, user_ids)
        embeds, view = await ctl.build()
        msg = await (send or interaction.channel.send)(embeds=embeds, view=view)
        ctl.attach(msg, view)
        _active = ctl
        try:
            if send:
                await interaction.edit_original_response(content=f"The downloads panel is here: {msg.jump_url}")
            else:
                await interaction.delete_original_response()
        except Exception:
            pass

    @tree.command(name="add", description="Add links to JDownloader")
    async def add(interaction: discord.Interaction):
        await interaction.response.send_modal(AddModal(jd))
