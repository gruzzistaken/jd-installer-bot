// JDownloader > Settings > Extensions > Event Scripter > add a script.
// Pick the trigger for a finished download package (wording varies by version,
// e.g. "A Download Package finished"), and paste this in.
// Adjust the two paths to where you put the bot.
var folder = package.getDownloadFolder();
callAsync(function () {}, "C:\\Python312\\pythonw.exe", "C:\\jd-installer-bot\\notify.py", folder);
