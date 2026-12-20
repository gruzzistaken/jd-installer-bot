# JD installer bot

After JDownloader finishes a package, the bot posts (and pings you) in a channel of your private server:
"Run `setup.exe`?" (or a dropdown "Pick exe to run" if there are several). Once you pick one,
it launches the installer and mirrors the current wizard page: text, buttons (Next/Install/...),
checkboxes, radio options and text fields (e.g. install path). Click in Discord, the bot clicks
in the installer, and the panel updates to the next page. There's also a Screenshot button
for pages whose controls can't be read.

## Easiest: the Windows installer
Download `JDInstallerBot-Setup-<version>.exe` from the [Releases](../../releases) page and run it.
Python and every library the bot needs are bundled inside, so there is nothing else to install.
The wizard asks for your bot token, channel ID and Discord user ID (steps 1-3 below show where to get
them), writes the settings file, and can register the bot to start at sign-in with admin rights.
It also puts a ready-to-paste JDownloader Event Scripter snippet (with the right path) in the install
folder and Start menu.

- A tray icon (bottom-right, maybe under the ^ arrow) shows the connection status and has **Edit settings**,
  **View log**, **Restart bot**, **Stop bot** and **Uninstall...**. Stop only lasts until the bot starts
  again (next sign-in if you chose auto-start, or when you launch it).
- Start it from the Start menu (**JD Installer Bot**); it asks for admin rights so it can drive installers.
- In `config.json`, Windows paths need doubled backslashes (`"C:\\Games"`) or forward slashes (`"C:/Games"`).
  The bot forgives single backslashes, and shows a message box instead of crashing if the file is broken.
- Settings live in `C:\ProgramData\JDInstallerBot\config.json` (Start menu > Edit bot settings);
  the log is `bot.log` next to it. Restart the bot after editing.
- The installer is unsigned, so Windows SmartScreen may warn: click More info > Run anyway. Programs packaged
  with PyInstaller are also sometimes flagged by antivirus; if that worries you, run it from source below.

## Setup from source (Windows)
1. https://discord.com/developers/applications > New Application > Bot > copy the token.
   No privileged intents are needed.
2. OAuth2 > URL Generator: scope `bot`; permissions View Channels, Send Messages,
   Embed Links, Attach Files. Open the URL and add the bot to your private server.
3. Discord > Settings > Advanced > Developer Mode on. Right-click the channel and your own
   name > Copy ID.
4. Copy `config.example.json` to `config.json` and fill it in. Put your own bot token and
   Discord user ID in it (`user_ids` can list several people who may click). Everyone who uses
   this runs their own bot; never share or commit your token. `config.json` is git-ignored.
5. `pip install -r requirements.txt`
6. **Run the bot as administrator** (`python bot.py` from an admin terminal). Installers that
   ask for admin would otherwise show a UAC prompt, which can't be clicked remotely.
   For autostart: Task Scheduler > trigger "At log on" > "Run with highest privileges".
7. Test without JDownloader: `python notify.py "D:\Downloads\SomeFolderWithAnExe"`
8. In JDownloader, add the two scripts from `jd_event_script.js` to the Event Scripter extension (fix the paths): one on **Archive Extraction Finished** (rar/zip downloads), and optionally one on **A Download Package finished** (plain .exe downloads).

## Install location
On a page with an install-path field you get:
- a ✏️ button showing the current path; click it to type any path you want, and
- a green **📁 Install to C:\Games\<default folder name>** button, which keeps the installer's own
  default folder name (the last part of its suggested path) and moves it under your root.
Change the root with `default_install_root` in `config.json`.

The bot deletes its message from the channel 15 seconds after the installer finishes, is stopped or is skipped, so the channel stays tidy. Set `"delete_when_done": false` to keep them, or change `delete_delay_seconds`.

## Safety
- Only the Discord user IDs in `config.json` can click anything. Whoever is listed can run programs
  on this PC, so list only people you trust.
- It never runs anything without you picking it. Keep it that way: downloaded exes can be malware.
- Keep `config.json` (bot token) private. The HTTP endpoint listens on 127.0.0.1 only.

## Known limits
- Installers with custom-drawn UIs may expose few or no controls; use the Screenshot button.
- Inno Setup component lists and some NSIS lists may not expose checkboxes to UI Automation.
- Discord allows 25 options per dropdown and ~10 installer buttons per page here.
