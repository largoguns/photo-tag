"""Subsonic (OpenSubsonic) client for Navidrome (docs/spec/videos.md, 10.1).

It reads the library and, for the tagged music (docs/spec/music-tags.md), manages
PhotoTag's own playlists: any Subsonic user may create and change the playlists it owns.

Token authentication on every request: u, s (a fresh random salt), t = md5(password +
salt), v, c=phototag and f=json. Signed URLs carry the token, so they are never logged
nor put in error messages.
"""

import hashlib
import json
import logging
import secrets
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from django.conf import settings

logger = logging.getLogger("videos")

API_VERSION = "1.16.1"
CLIENT_NAME = "phototag"
CHUNK = 64 * 1024


class SubsonicError(Exception):
    """Navidrome did not answer as expected. The message never contains credentials."""


def _read(response, size):
    """A block of a download; a read that times out is a SubsonicError too."""
    try:
        return response.read(size)
    except OSError as exc:  # TimeoutError included
        raise SubsonicError(f"download: {type(exc).__name__}") from None


@dataclass(frozen=True)
class Song:
    id: str
    title: str
    artist: str
    duration: float  # seconds
    suffix: str = ""

    @classmethod
    def from_json(cls, data):
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("title") or ""),
            artist=str(data.get("artist") or ""),
            duration=float(data.get("duration") or 0),
            suffix=str(data.get("suffix") or ""),
        )

    def to_json(self):
        return {
            "id": self.id,
            "title": self.title,
            "artist": self.artist,
            "duration": self.duration,
            "suffix": self.suffix,
        }


class Client:
    def __init__(self, url, user, password, timeout=10, download_timeout=None):
        self.url = (url or "").rstrip("/")
        self.user = user or ""
        self.password = password or ""
        self.timeout = timeout
        # Downloading a whole song may wait for a sleeping disk: its own, longer timeout,
        # for the connection and every read (docs/spec/videos.md, 10.5).
        self.download_timeout = download_timeout or timeout

    @classmethod
    def from_settings(cls):
        return cls(
            settings.NAVIDROME_URL,
            settings.NAVIDROME_USER,
            settings.NAVIDROME_PASSWORD,
            settings.NAVIDROME_TIMEOUT_SECONDS,
            settings.NAVIDROME_DOWNLOAD_TIMEOUT_SECONDS,
        )

    @property
    def configured(self):
        return bool(self.url and self.user and self.password)

    def auth_params(self, salt=None):
        salt = salt or secrets.token_hex(6)
        token = hashlib.md5((self.password + salt).encode()).hexdigest()  # noqa: S324 (API)
        return {
            "u": self.user,
            "s": salt,
            "t": token,
            "v": API_VERSION,
            "c": CLIENT_NAME,
            "f": "json",
        }

    def _url(self, endpoint, **params):
        # Lists repeat the parameter (songIdToAdd=1&songIdToAdd=2).
        query = urllib.parse.urlencode({**self.auth_params(), **params}, doseq=True)
        return f"{self.url}/rest/{endpoint}.view?{query}"

    def _open(self, endpoint, _timeout=None, **params):
        if not self.configured:
            raise SubsonicError("Navidrome is not configured")
        request = urllib.request.Request(self._url(endpoint, **params))
        try:
            return urllib.request.urlopen(request, timeout=_timeout or self.timeout)  # noqa: S310
        except urllib.error.HTTPError as exc:
            raise SubsonicError(f"{endpoint}: HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise SubsonicError(f"{endpoint}: {type(reason).__name__}") from None

    def _get(self, endpoint, **params):
        with self._open(endpoint, **params) as response:
            try:
                data = json.loads(response.read().decode("utf-8"))
                body = data["subsonic-response"]
            except (ValueError, KeyError, UnicodeDecodeError):
                raise SubsonicError(f"{endpoint}: invalid response") from None
        if body.get("status") != "ok":
            error = body.get("error") or {}
            raise SubsonicError(
                f"{endpoint}: error {error.get('code', '?')} {error.get('message', '')}".strip()
            )
        return body

    def ping(self):
        self._get("ping")
        return True

    def playlists(self):
        """[{"id", "name", "songCount", "duration"}] visible to the user."""
        body = self._get("getPlaylists")
        return list((body.get("playlists") or {}).get("playlist") or [])

    def playlist(self, playlist_id):
        """Songs of a playlist, in order."""
        body = self._get("getPlaylist", id=playlist_id)
        entries = (body.get("playlist") or {}).get("entry") or []
        return [Song.from_json(entry) for entry in entries if entry.get("id")]

    # --- Playlists of PhotoTag's user (tagged music) ------------------------------------

    def create_playlist(self, name, song_ids=()):
        """Create a playlist and return its id."""
        body = self._get("createPlaylist", name=name, songId=list(song_ids))
        playlist = body.get("playlist") or {}
        if playlist.get("id"):
            return str(playlist["id"])
        # Subsonic 1.16 servers may answer without the playlist: look it up by name.
        for item in self.playlists():
            if item.get("name") == name:
                return str(item["id"])
        raise SubsonicError("createPlaylist: the playlist was not created")

    def update_playlist(self, playlist_id, name=None, public=None, add=(), remove_indexes=()):
        params = {"playlistId": playlist_id}
        if name is not None:
            params["name"] = name
        if public is not None:
            params["public"] = "true" if public else "false"
        if add:
            params["songIdToAdd"] = list(add)
        if remove_indexes:
            params["songIndexToRemove"] = [str(index) for index in remove_indexes]
        self._get("updatePlaylist", **params)

    def search_songs(self, query, count=20):
        """Songs matching `query` (search3)."""
        body = self._get("search3", query=query, songCount=count, artistCount=0, albumCount=0)
        entries = (body.get("searchResult3") or {}).get("song") or []
        return [Song.from_json(entry) for entry in entries if entry.get("id")]

    def start_scan(self):
        """Ask Navidrome to scan its library (only allowed to administrators)."""
        self._get("startScan")

    def download(self, song_id, path, max_bytes):
        """Save the original file of a song to `path`. Returns its size."""
        written = 0
        with (
            self._open("download", _timeout=self.download_timeout, id=song_id) as response,
            open(path, "wb") as output,
        ):
            content_type = response.headers.get("Content-Type", "")
            if content_type.startswith(("application/json", "text/xml", "application/xml")):
                raise SubsonicError("download: the server answered with an error")
            while block := _read(response, CHUNK):
                written += len(block)
                if written > max_bytes:
                    raise SubsonicError("download: the song is too big")
                output.write(block)
        if not written:
            raise SubsonicError("download: empty file")
        return written

    def preview(self, song_id, seconds=15, bitrate=128):
        """First `seconds` of a song as MP3 at `bitrate` kbps (transcoded by Navidrome)."""
        limit = seconds * bitrate * 1000 // 8
        with self._open("stream", id=song_id, format="mp3", maxBitRate=bitrate) as response:
            content_type = response.headers.get("Content-Type", "")
            if content_type.startswith(("application/json", "text/xml", "application/xml")):
                raise SubsonicError("stream: the server answered with an error")
            data = response.read(limit)
        if not data:
            raise SubsonicError("stream: empty answer")
        return data
