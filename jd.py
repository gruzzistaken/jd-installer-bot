"""Async client for JDownloader's local "Deprecated API" (Advanced Settings > RemoteAPI > Deprecated API,
default port 3128). Unlike the my.jdownloader.org route it needs no login or request signing.

Ported from the Playnite extension's JDClient.cs."""
import asyncio
import json
import time

import aiohttp


class JDError(Exception):
    pass


class JDUnavailable(JDError):
    """JDownloader isn't running, or the Deprecated API is switched off."""


def _unwrap(text):
    text = (text or "").strip()
    if not text:
        return None
    data = json.loads(text)
    # The API answers {"data": ...} or sometimes a bare value.
    if isinstance(data, dict) and "data" in data:
        return data["data"]
    return data


class JD:
    def __init__(self, base_url="http://127.0.0.1:3128"):
        self.base = base_url.rstrip("/")
        self._rid = int(time.time() * 1000)
        # Complex (object) params are sent as JSON strings first and as raw objects if that fails;
        # whichever works is remembered. Booleans, numbers, strings and lists are always sent raw.
        self._as_strings = True
        self._session = None

    def _sess(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8))
        return self._session

    async def _post(self, path, args, as_strings):
        params = [json.dumps(a) if (as_strings and isinstance(a, dict)) else a for a in args]
        self._rid += 1
        body = {"params": params, "rid": self._rid, "apiVer": 1}
        try:
            async with self._sess().post(self.base + path, json=body) as resp:
                text = await resp.text()
                if resp.status >= 400:
                    raise JDError(f"HTTP {resp.status}: {text[:200]}")
                return text
        except (aiohttp.ClientConnectionError, asyncio.TimeoutError) as e:
            raise JDUnavailable(
                f"Can't reach JDownloader at {self.base}. Is it running, with the Deprecated API enabled "
                f"(Advanced Settings > RemoteAPI)?"
            ) from e

    async def call(self, path, *args):
        has_complex = any(isinstance(a, dict) for a in args)
        try:
            text = await self._post(path, args, self._as_strings)
        except JDUnavailable:
            raise
        except JDError:
            if not has_complex:
                raise
            text = await self._post(path, args, not self._as_strings)
            self._as_strings = not self._as_strings
        return _unwrap(text)

    # ---- reading --------------------------------------------------------------------

    async def packages(self):
        return await self.call("/downloadsV2/queryPackages", {
            "bytesLoaded": True, "bytesTotal": True, "childCount": True, "enabled": True, "eta": True,
            "finished": True, "running": True, "saveTo": True, "speed": True, "status": True,
            "maxResults": -1, "startAt": 0,
        }) or []

    async def links(self, *package_ids):
        """`advancedStatus` says why a file is waiting and for how long, see downloads.wait_left()."""
        return await self.call("/downloadsV2/queryLinks", {
            "packageUUIDs": list(package_ids), "advancedStatus": True,
            "bytesLoaded": True, "bytesTotal": True, "enabled": True, "eta": True, "finished": True,
            "host": True, "running": True, "skipped": True, "speed": True, "status": True,
            "maxResults": -1, "startAt": 0,
        }) or []

    async def state(self):
        return await self.call("/downloadcontroller/getCurrentState")

    async def speed(self):
        return await self.call("/downloadcontroller/getSpeedInBps") or 0

    # ---- global controls ------------------------------------------------------------

    async def start(self):
        await self.call("/downloadcontroller/start")

    async def stop(self):
        await self.call("/downloadcontroller/stop")

    async def pause(self, value):
        await self.call("/downloadcontroller/pause", bool(value))

    # ---- package controls -----------------------------------------------------------

    async def set_package_enabled(self, package_id, enabled):
        """Disabling a package is how JDownloader 'pauses' it; enabling resumes it."""
        await self.call("/downloadsV2/setEnabled", bool(enabled), [], [package_id])

    async def force_start_package(self, package_id):
        await self.call("/downloadcontroller/forceDownload", [], [package_id])

    async def remove_package(self, package_id):
        """Removes it from JDownloader's list. Files on disk are not deleted."""
        await self.call("/downloadsV2/removeLinks", [], [package_id])

    # ---- adding links ---------------------------------------------------------------

    async def add_links(self, links, autostart=True):
        await self.call("/linkgrabberv2/addLinks", {"autostart": bool(autostart), "links": links})

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
