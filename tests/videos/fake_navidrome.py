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
    """playlists: {name: [song dicts]}; files: {song id: bytes} for download/stream.

    For the tagged music: `library` (song dicts search3 finds), playlists created and
    changed by PhotoTag (`public` names), and `admin` (startScan is only for admins).
    """

    def __init__(self, playlists=None, files=None, down=False):
        self.playlists = playlists or {}
        self.files = files or {}
        self.down = down
        self.requests = []
        self.library = []
        self.public = set()
        self.admin = False
        self.scans = 0

    def _failed(self, code, message=""):
        data = {
            "subsonic-response": {"status": "failed", "error": {"code": code, "message": message}}
        }
        return FakeResponse(json.dumps(data).encode())

    def _song(self, song_id):
        found = next((s for s in self.library if s["id"] == song_id), None)
        return found or {"id": song_id}

    def _name(self, playlist_id):
        return list(self.playlists)[int(playlist_id[2:])]

    def _ok(self, **body):
        data = {"subsonic-response": {"status": "ok", "version": "1.16.1", **body}}
        return FakeResponse(json.dumps(data).encode())

    def urlopen(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        parsed = urllib.parse.urlparse(url)
        lists = urllib.parse.parse_qs(parsed.query)
        params = {key: values[-1] for key, values in lists.items()}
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
        if endpoint == "createPlaylist":
            name = params["name"]
            self.playlists[name] = [self._song(i) for i in lists.get("songId", [])]
            playlist_id = f"pl{list(self.playlists).index(name)}"
            return self._ok(playlist={"id": playlist_id, "name": name})
        if endpoint == "updatePlaylist":
            name = self._name(params["playlistId"])
            entries = self.playlists[name]
            drop = {int(i) for i in lists.get("songIndexToRemove", [])}
            entries = [entry for index, entry in enumerate(entries) if index not in drop]
            entries += [self._song(i) for i in lists.get("songIdToAdd", [])]
            self.playlists[name] = entries
            if params.get("public") == "true":
                self.public.add(name)
            if "name" in params and params["name"] != name:
                self.playlists = {
                    (params["name"] if key == name else key): value
                    for key, value in self.playlists.items()
                }
            return self._ok()
        if endpoint == "search3":
            words = params.get("query", "").casefold()
            songs = [s for s in self.library if words in s.get("title", "").casefold()]
            return self._ok(searchResult3={"song": songs})
        if endpoint == "startScan":
            if not self.admin:
                return self._failed(50, "not authorized")
            self.scans += 1
            return self._ok(scanStatus={"scanning": True})
        if endpoint in ("download", "stream"):
            data = self.files.get(params.get("id"))
            if data is None:
                failed = {"subsonic-response": {"status": "failed", "error": {"code": 70}}}
                return FakeResponse(json.dumps(failed).encode())
            return FakeResponse(data, "audio/mpeg")
        raise AssertionError(f"unexpected endpoint {endpoint}")


def song(song_id, title="Canción", artist="Artista", duration=180, suffix="mp3"):
    return {"id": song_id, "title": title, "artist": artist, "duration": duration, "suffix": suffix}
