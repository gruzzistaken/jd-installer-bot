# JD installer bot

After JDownloader finishes a package, the bot posts (and pings you) in a channel of your private server:
"Run `setup.exe`?" (or a dropdown "Pick exe to run" if there are several). Once you pick one,
it launches the installer and mirrors the current wizard page: text, buttons (Next/Install/...),
checkboxes, radio options and text fields (e.g. install path). Click in Discord, the bot clicks
in the installer, and the panel updates to the next page. There's also a Screenshot button
for pages whose controls can't be read.

## Setup (Windows)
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
8. In JDownloader, add `jd_event_script.js` to the Event Scripter extension (fix the paths).

## Install location
On a page with an install-path field you get:
- a ✏️ button showing the current path; click it to type any path you want, and
- a green **📁 Install to C:\Games\<default folder name>** button, which keeps the installer's own
  default folder name (the last part of its suggested path) and moves it under your root.
Change the root with `default_install_root` in `config.json`.

## Safety
- Only the Discord user IDs in `config.json` can click anything. Whoever is listed can run programs
  on this PC, so list only people you trust.
- It never runs anything without you picking it. Keep it that way: downloaded exes can be malware.
- Keep `config.json` (bot token) private. The HTTP endpoint listens on 127.0.0.1 only.

## Known limits
- Installers with custom-drawn UIs may expose few or no controls; use the Screenshot button.
- Inno Setup component lists and some NSIS lists may not expose checkboxes to UI Automation.
- Discord allows 25 options per dropdown and ~10 installer buttons per page here.
