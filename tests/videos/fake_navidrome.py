"""A fake Navidrome for tests: answers Subsonic requests from a dict, no network."""

import io
import json
import urllib.error
import urllib.parse


class FakeResponse(io.BytesIO):
    def __init__(self, data, content_type="application/json"):
        super().__init__(data)
        self.headers = {"Content-Type": content_type}


class FakeNavidrome:
    """playlists: {name: [song dicts]}; files: {song id: bytes} for download/stream."""

    def __init__(self, playlists=None, files=None, down=False):
        self.playlists = playlists or {}
        self.files = files or {}
        self.down = down
        self.requests = []

    def _ok(self, **body):
        data = {"subsonic-response": {"status": "ok", "version": "1.16.1", **body}}
        return FakeResponse(json.dumps(data).encode())

    def urlopen(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        parsed = urllib.parse.urlparse(url)
        params = dict(urllib.parse.parse_qsl(parsed.query))
        endpoint = parsed.path.rsplit("/", 1)[-1].removesuffix(".view")
        self.requests.append((endpoint, params))
        if self.down:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        if endpoint == "ping":
            return self._ok()
        names = list(self.playlists)
        if endpoint == "getPlaylists":
            items = [{"id": f"pl{i}", "name": name} for i, name in enumerate(names)]
            return self._ok(playlists={"playlist": items})
        if endpoint == "getPlaylist":
            name = names[int(params["id"][2:])]
            return self._ok(
                playlist={"id": params["id"], "name": name, "entry": self.playlists[name]}
            )
        if endpoint in ("download", "stream"):
            data = self.files.get(params.get("id"))
            if data is None:
                failed = {"subsonic-response": {"status": "failed", "error": {"code": 70}}}
                return FakeResponse(json.dumps(failed).encode())
            return FakeResponse(data, "audio/mpeg")
        raise AssertionError(f"unexpected endpoint {endpoint}")


def song(song_id, title="Canción", artist="Artista", duration=180, suffix="mp3"):
    return {"id": song_id, "title": title, "artist": artist, "duration": duration, "suffix": suffix}
