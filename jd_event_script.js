// JDownloader > Settings > Extensions > Event Scripter. Add this ONE script, then add it a second time
// (or copy it) so you have one entry per trigger:
//   1. trigger "Archive Extraction Finished"  (rar/zip/7z downloads: the exe only exists after extraction)
//   2. trigger "A Download Package finished"  (optional: downloads that are a plain .exe)
// The same code works for both triggers.
var folder = null;
try { folder = String(archive.getFolder()); } catch (e) {}
if (!folder) { try { folder = String(package.getDownloadFolder()); } catch (e) {} }
if (folder) { callAsync(function () {}, "C:\\Program Files\\JD Installer Bot\\jd-notify.exe", folder); }
