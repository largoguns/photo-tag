"""Jamendo API v3 client for the music importer (docs/spec/music-tags.md).

Only what the importer needs: search tracks (by tags or text) and download a file. The
Client ID goes in every request URL, so URLs are never logged nor put in errors.
"""

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from django.conf import settings

logger = logging.getLogger("videos")

CHUNK = 64 * 1024
PAGE = 50


class JamendoError(Exception):
    """Jamendo did not answer as expected. The message never contains the Client ID."""


@dataclass(frozen=True)
class Licence:
    code: str  # "cc0", "by", "by-sa", "by-nc", "by-nc-sa", "by-nd"…
    name: str  # «CC BY-SA 3.0»
    url: str

    @classmethod
    def from_url(cls, url):
        url = (url or "").strip()
        lowered = url.lower()
        if "publicdomain/zero" in lowered:
            version = re.search(r"zero/([\d.]+)", lowered)
            return cls("cc0", f"CC0 {version.group(1)}" if version else "CC0", url)
        match = re.search(r"licenses/([a-z-]+)(?:/([\d.]+))?", lowered)
        if not match:
            return cls("", "", url)
        code, version = match.group(1), match.group(2)
        name = f"CC {code.upper()}" + (f" {version}" if version else "")
        return cls(code, name, url)

    @property
    def derivatives(self):
        """False for ND («sin obras derivadas»): putting music to images is a derivative."""
        return "nd" not in self.code.split("-")


@dataclass(frozen=True)
class Track:
    id: str
    title: str
    artist: str
    album: str
    year: int | None
    duration: float
    licence: Licence
    download_url: str
    download_allowed: bool
    audio_url: str
    page_url: str
    instrumental: bool
    tags: tuple = field(default_factory=tuple)  # genres, instruments and free tags, lower

    @classmethod
    def from_json(cls, data):
        info = data.get("musicinfo") or {}
        tags = info.get("tags") or {}
        words = []
        for group in ("genres", "instruments", "vartags"):
            for tag in tags.get(group) or []:
                tag = str(tag).strip().lower()
                if tag and tag not in words:
                    words.append(tag)
        year = re.match(r"(\d{4})", str(data.get("releasedate") or ""))
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("name") or ""),
            artist=str(data.get("artist_name") or ""),
            album=str(data.get("album_name") or ""),
            year=int(year.group(1)) if year else None,
            duration=float(data.get("duration") or 0),
            licence=Licence.from_url(data.get("license_ccurl")),
            download_url=str(data.get("audiodownload") or ""),
            download_allowed=bool(data.get("audiodownload_allowed")),
            audio_url=str(data.get("audio") or ""),
            page_url=str(data.get("shareurl") or ""),
            instrumental=info.get("vocalinstrumental") == "instrumental",
            tags=tuple(words),
        )


def looks_like_a_page(data):
    """True when a download is an HTML or JSON answer (an error page) instead of audio.

    Judged by the content, not by Content-Type: Jamendo's storage sends its MP3 files as
    «text/html».
    """
    start = data.lstrip()[:20].lower()
    return start.startswith((b"<", b"{", b"[")) and not data.startswith(b"ID3")


class Client:
    def __init__(self, client_id, url=None, timeout=20):
        self.client_id = client_id or ""
        self.url = (url or settings.JAMENDO_API_URL).rstrip("/")
        self.timeout = timeout

    @classmethod
    def from_settings(cls):
        return cls(
            settings.JAMENDO_CLIENT_ID, settings.JAMENDO_API_URL, settings.JAMENDO_TIMEOUT_SECONDS
        )

    @property
    def configured(self):
        return bool(self.client_id)

    def _open(self, url, what):
        try:
            return urllib.request.urlopen(url, timeout=self.timeout)  # noqa: S310 (https)
        except urllib.error.HTTPError as exc:
            raise JamendoError(f"{what}: HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise JamendoError(f"{what}: {type(reason).__name__}") from None

    def tracks(self, *, tags=(), search="", instrumental=False, offset=0, limit=PAGE):
        """([Track], more): the most listened tracks with any of `tags` (fuzzytags) or
        matching `search`, downloadable as MP3 (mp32)."""
        if not self.configured:
            raise JamendoError("JAMENDO_CLIENT_ID is not set")
        params = {
            "client_id": self.client_id,
            "format": "json",
            "limit": limit,
            "offset": offset,
            "order": "popularity_total",
            "include": "musicinfo licenses",
            "audiodlformat": "mp32",
        }
        if tags:
            params["fuzzytags"] = " ".join(tags)  # «+»-separated: any of them
        if search:
            params["search"] = search
        if instrumental:
            params["vocalinstrumental"] = "instrumental"
        url = f"{self.url}/tracks/?{urllib.parse.urlencode(params)}"
        with self._open(url, "tracks") as response:
            try:
                data = json.loads(response.read().decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise JamendoError("tracks: invalid response") from None
        headers = data.get("headers") or {}
        if headers.get("status") != "success":
            message = str(headers.get("error_message") or headers.get("code") or "error")
            raise JamendoError(f"tracks: {message.replace(self.client_id, '***')}")
        results = [Track.from_json(item) for item in data.get("results") or []]
        return results, len(results) == limit

    def download(self, url, path, max_bytes):
        """Save a track to `path`. Returns its size; raises JamendoError if it would go
        over `max_bytes` or comes empty."""
        written = 0
        with self._open(url, "download") as response, open(path, "wb") as output:
            first = True
            while block := response.read(CHUNK):
                if first and looks_like_a_page(block):
                    raise JamendoError("download: the server answered with an error")
                first = False
                written += len(block)
                if written > max_bytes:
                    raise JamendoError("download: no room left for the music")
                output.write(block)
        if not written:
            raise JamendoError("download: empty file")
        return written
