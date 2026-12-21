# JD Installer Bot

Control installers from Discord. When JDownloader finishes a download, the bot pings you in your own private
Discord server: **"Run `setup.exe`?"** (or **"Pick exe to run"** if the download has several). Press the button and it
launches the installer, then shows every wizard page in Discord as buttons, checkboxes, radio options and text
fields. You click in Discord, the bot clicks in the installer, and the message updates to the next page.

## What it does
- **Asks first.** Nothing runs until you press the button. Only the Discord users you list can click anything.
- **Works with archives.** It triggers after JDownloader *extracts* a download, so installers inside rar/zip/7z files are found.
- **Mirrors the installer.** Buttons (Next, Install, ...), checkboxes, radio buttons, component trees and text fields.
  A **Screenshot** button covers pages that can't be read. It shows only the installer, even when other windows cover it.
- **Picks the install folder.** Type any path (✏️), or press **Install to C:\Games\<default folder name>** or
  **Install to C:\Program Files\<default folder name>**.
- **Tracks and controls JDownloader.** `/downloads` opens a live panel with every package's progress, speed and ETA,
  Start / Pause / Stop buttons, per-package Pause, Force start and Remove, and a file list. `/add` (or the panel's
  **Add links** button) adds links. See *Control JDownloader from Discord* below.
- **Cleans up.** The bot deletes its message 15 seconds after the installer finishes, is stopped or is skipped.
- **Moves the download for you.** When the download is a folder, the prompt also has **📁 Move to C:\Games** and **✏️ Move to…**
  buttons. You can still run any exe in it, or move the folder first and then run the exes from its new location.
- **Updates itself.** It checks GitHub for a newer release and installs it for you (stable releases by default, or experimental developer builds if you choose). See *Updates* below.
- **Real Stop.** Installers usually grey out Cancel while installing, so the panel's **⏹ Stop** offers **Kill installer** (force-quits the installer and only the processes it started) or **Stop watching**.
- **Close one window.** Some installers open other programs one after another (runtimes, a console window). When one of those stays open until you close it,
  **✖ Close this window** closes just that one, and the installer carries on. It asks first if that could stop something that is still running.
- **Tray icon.** Shows the connection status, with Edit settings, View log, Restart, Stop and Uninstall.
- **One-file installer.** Python and every library are bundled, so there is nothing else to install.

## Install (Windows)
1. **Create the bot.** Go to <https://discord.com/developers/applications> and choose New Application > Bot.
   Copy the **token**. No privileged intents are needed.
2. **Add it to your server.** In the same page go to OAuth2 > URL Generator, tick the scopes `bot` **and `applications.commands`** (needed for the slash commands), and tick the permissions
   View Channels, Send Messages, Embed Links, Attach Files and Read Message History. Open the generated URL and add the bot to your private server.
3. **Copy two IDs.** In Discord turn on Settings > Advanced > Developer Mode. Right-click the channel you want the bot to use and
   choose Copy ID. Then right-click your own name and choose Copy ID.
4. **Run the installer.** Download `JDInstallerBot-Setup-<version>.exe` from the [Releases](../../releases) page
   (**Latest build** has the newest changes; numbered releases are the stable ones). The wizard asks for the token, channel ID and your
   user ID. Leave **Start the bot now** ticked on the last page. A tray icon appears (bottom right, maybe under the ^ arrow).
5. **Connect JDownloader.** See the next section.
6. **Try it** with the checks under *Test it*.

Windows SmartScreen may warn because the installer is unsigned: choose More info > Run anyway. Programs packaged with
PyInstaller are sometimes flagged by antivirus too. If that worries you, run it from source (below).

## Connect JDownloader
The installer puts a file with the right paths in the Start menu: **JD Installer Bot > JDownloader Event Scripter snippet**.

1. In JDownloader open Settings > Extensions and install or enable **Event Scripter**.
2. Open Event Scripter, add a script, and paste this (the same code works for both triggers):
   ```js
   var folder = null;
   try { folder = String(archive.getFolder()); } catch (e) {}
   if (!folder) { try { folder = String(package.getDownloadFolder()); } catch (e) {} }
   if (folder) { callAsync(function () {}, "C:\\Program Files\\JD Installer Bot\\jd-notify.exe", folder); }
   ```
3. Set that script's trigger to **Archive Extraction Finished** (rar/zip/7z downloads).
4. Optional, for downloads that are a plain `.exe`: add the same script again with the trigger **Package Finished**.
5. Tick **Enabled** on each entry and save. If your version has a setting that allows scripts to run external programs, turn it on.

Using both entries is safe: a folder holding only archives has no exe yet, so the bot stays quiet until extraction finishes.
The bot searches subfolders, but it won't find the exe if you extract to a folder outside the download folder.

## Updates
The installed bot checks GitHub shortly after it starts and then every 6 hours.
- **Stable** (the default) follows the numbered releases (`v0.2.1`, ...).
- **Developer builds (experimental)** follow the rolling **Latest build** release, which is rebuilt on every change to `main`.
  They get fixes first but can break things. Switch with the tray icon > **Updates**, or set `"update_channel": "dev"`.
  Switching back to **Stable** installs the newest numbered release, even if your developer build is newer.

When something newer is found, the bot posts "Updating to ..." in your channel, downloads the installer, checks it against the
SHA-256 published with the release, runs it silently (your settings are kept) and starts the new version. When it's
back it removes that message and posts "Updated to ...", which disappears after a minute. Messages about failed updates stay.
Nothing is installed while an installer session or folder move is in progress; it waits and tries again.

- **Turn off automatic installs:** tray icon > Updates > untick **Install updates automatically** (or `"auto_update": false`).
  You'll then get an **Update now / Later** prompt instead. **Check for updates now** (tray) and `/update` (Discord) check on demand.
- **If an update fails** the bot says so, keeps running the old version, and won't retry that version by itself. Details are in
  `C:\ProgramData\JDInstallerBot\update-install.log`.
- **What this trusts:** the update comes from this project's GitHub releases over HTTPS, and the checksum catches a damaged or swapped
  download. It doesn't protect against the repository or its releases being compromised, so turn automatic installs off if that matters to you.
- Copies run from source never update themselves. Versions before 0.2.x have no updater, so install the first one by hand.

## Moving a downloaded folder
For a download that's a folder (not a lone `.exe`), the first prompt has these buttons next to **Run it** / **Pick exe to run** and **Skip**:
- **📁 Move to C:\Games** moves the whole folder to `C:\Games\<folder name>`. The root is your `default_install_root` setting.
- **✏️ Move to…** asks for any other folder and moves it to `<that folder>\<folder name>`.

The bot shows what will be moved (file count and size) and where, and asks **Yes, move it** / **Cancel** first. After a move the
prompt comes back pointing at the new location, so you can still pick an exe to run. Details:
- It never overwrites: if the target already exists, nothing happens.
- It refuses to move your whole Downloads, Desktop, Documents or user folder (a sign that JDownloader saves everything in one folder), a drive root, or a folder into itself.
- Moving to another drive copies and then deletes, so a big folder can take a while.
- JDownloader won't find the files in their old place afterwards, so it may show the package as missing.
- The buttons also appear for `/install` and the right-click menu when you give a folder, but not for a single `.exe`.

## Use the bot in your DMs
The bot normally posts in your channel. To have everything (prompts, installer pages, the `/downloads` panel, update messages) sent to you as direct messages
instead, use **`/dmmode`** in Discord, tick **Post in my DMs** in the tray menu, or set `"post_to": "dm"`. Switch it off the same way. It applies right away; messages that
are already posted stay where they are.

- The slash commands work in your server and in your DMs with the bot, whichever you choose.
- DMs go to the first user in `user_ids` only.
- You and the bot must share a server, and that server's Privacy Settings must allow direct messages. If Discord refuses a DM, the bot
  posts in the channel instead and tells you.

## Run an installer that's already on your PC
You don't need a JDownloader download. Any of these posts the usual "Run it?" / "Pick exe to run" prompt in your channel:
- **Right-click** a folder or an `.exe` in Explorer > **Install with JD Installer Bot**. (On Windows 11 it's under *Show more options*.
  The setup wizard has a checkbox for this; re-run it to add or remove the menu entry.)
- **`/install path:`** in Discord. Give it an installer `.exe`, or a folder that contains one, for example
  `/install path:D:\Games\Setups\CoolGame`.
- **PowerShell:** `& 'C:\Program Files\JD Installer Bot\jd-notify.exe' --manual 'D:\Games\Setups\CoolGame\setup.exe'`

The bot must be running (tray icon). It still asks before running anything, and the installer's pages then appear in Discord as usual.

## Control JDownloader from Discord
The bot can show your downloads and control them with two slash commands. They're owner-only, like everything else.

One-time setup in JDownloader: Settings > Advanced Settings > search `RemoteAPI` > enable **Deprecated API**
(keep "localhost only" on, since the bot runs on the same PC). The default port is 3128; if you changed it, set
`jd_url` in `config.json`.

- **`/downloads`** posts a live panel in the channel that updates itself every few seconds for 20 minutes
  (press 🔄 to keep it going). It shows each package's progress bar, speed and ETA.
  When JDownloader has to wait before it can go on (a hoster's wait time, a download limit, a site blocking it), the panel shows the
  reason, a countdown and the time it tries again.
  - **Start / Resume, Pause, Stop** control all downloads.
  - **Manage a package...** (dropdown) opens one package: a card for each file with its progress and wait time (8 per page), **Pause/Resume**, **Force start** and
    **Remove** (asks first; it only removes the package from JDownloader's list, never your files).
  - **Add links** opens a box where you paste links, one per line.
  - **✖ Close** deletes the panel (the next `/downloads` makes a fresh one).
- **`/add`** opens the same add-links box. Answer "yes" to start downloading straight away, or "no" to leave the links in JDownloader's link grabber.

If you added the bot to your server before this feature existed, re-invite it with the `applications.commands`
scope ticked (step 2 above), or the slash commands won't appear. Restart the bot afterwards.

## Clear the bot's messages
**`/clear`** deletes every message the bot has posted in the channel or DM you use it in, including old prompts and screenshots. Messages from
people are never touched. If an installer is open or a folder is being moved, that message stays so you can still control it.
Messages are deleted one at a time, so a long history takes a while. The bot needs the **Read Message History** permission.

## Test it
With the bot running, run this in PowerShell (use a folder that contains an exe):
```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/new' -ContentType 'application/json' -Body '{"folder":"C:\\path\\to\\folder"}'
```
A message should appear in your channel. To test the same path JDownloader uses, run
`jd-notify.exe "C:\path\to\folder"`. If it fails, the reason is in `C:\ProgramData\JDInstallerBot\notify.log`.

## Settings
They live in `C:\ProgramData\JDInstallerBot\config.json` (tray icon > Edit settings, or Start menu). Restart the bot after editing.

| Setting | Meaning | Default |
|---|---|---|
| `token` | Your bot token. Keep it private. | |
| `channel_id` | Channel the bot posts in. | |
| `post_to` | `channel` = your channel. `dm` = direct messages to the first user in `user_ids`. | `channel` |
| `user_ids` | Discord users allowed to click. The first one gets the ping. Only list people you trust. | |
| `default_install_root` | Root for the green "Install to" button. The blue one always uses Program Files. | `C:\Games` |
| `delete_when_done` | Delete the bot's message after the installer finishes, is stopped or is skipped. | `true` |
| `delete_delay_seconds` | How long to wait before deleting. | `15` |
| `port` | Local port the notifier talks to. | `8765` |
| `auto_update` | Download and install new versions by itself. `false` only posts an Update now / Later prompt. | `true` |
| `update_channel` | `stable` = numbered releases. `dev` = experimental builds of the newest code from `main`. | `stable` |
| `update_check_hours` | How often to check (at least 1). | `6` |
| `jd_url` | Where JDownloader's Deprecated API listens (for `/downloads` and `/add`). | `http://127.0.0.1:3128` |

In `config.json`, Windows paths need doubled backslashes (`"C:\\Games"`) or forward slashes (`"C:/Games"`).
The bot forgives single backslashes and shows a message box instead of crashing if the file is broken.

## Tray icon
Edit settings, View log, **Restart bot**, **Stop bot** and **Uninstall...**. Stop only lasts until the bot starts again
(next sign-in if you chose auto-start, or when you launch it from the Start menu). The bot runs as administrator so it can
click installers that ask for admin rights. Installers that ask for admin would otherwise show a UAC prompt, which can't be clicked remotely.

## Troubleshooting
- **Nothing appears in Discord:** check the tray icon says connected, the bot was added to the server (step 2), and the channel ID is right. Look at `bot.log`.
- **"Requires elevation" when starting it:** start it from the Start menu, or right-click it and choose Run as administrator.
- **`/downloads` isn't in Discord's slash menu:** re-invite the bot with the `applications.commands` scope ticked, restart it, and check `bot.log` for "Slash commands ready".
- **The panel says it can't reach JDownloader:** JDownloader must be running with the Deprecated API enabled (see above).
- **A page shows no controls:** use the Screenshot button, or the installer uses a custom-drawn UI.
- **"This interaction failed" in Discord:** the message is old (the bot restarted). Trigger a new one.
- **Logs:** `C:\ProgramData\JDInstallerBot\bot.log` and `notify.log`.

## Safety
- Only the Discord user IDs in `config.json` can click anything. Whoever is listed can run programs on this PC.
- It never runs anything without you picking it. Keep it that way: downloaded exes can be malware.
- Keep `config.json` (it has your bot token) private. The local endpoint listens on 127.0.0.1 only.

## Run from source
1. `pip install -r requirements.txt`
2. Copy `config.example.json` to `config.json` and fill it in (it is git-ignored).
3. Run `python bot.py` from an **administrator** terminal.
4. For autostart: Task Scheduler > trigger "At log on" > "Run with highest privileges".

## Known limits
- Installers with custom-drawn UIs may expose few or no controls; use the Screenshot button.
- Some component lists (Inno Setup, some NSIS) may not expose checkboxes.
- Discord allows 25 options per dropdown and about 10 installer buttons per page here.

Licensed under the MIT license.
