// JDownloader > Settings > Extensions > Event Scripter: add TWO scripts.
//
// Script 1: trigger "Archive Extraction Finished" (for .rar/.zip/.7z downloads, the exe only exists after extraction)
var folder = archive.getFolder();
callAsync(function () {}, "C:\\Program Files\\JD Installer Bot\\jd-notify.exe", folder);

// Script 2 (optional): trigger "A Download Package finished" (for downloads that are a plain .exe, no archive).
// Safe to use together with script 1: a folder that only holds archives has no exe yet, so the bot stays quiet.
var folder = package.getDownloadFolder();
callAsync(function () {}, "C:\\Program Files\\JD Installer Bot\\jd-notify.exe", folder);
