"""A fake Jamendo API v3 for tests: tracks from a list, downloads from a dict, no network."""

import io
import json
import urllib.error
import urllib.parse

from tests.videos.fake_navidrome import FakeResponse


def track(
    track_id,
    title="Tema",
    artist="Artista",
    tags=("happy",),
    duration=180,
    licence="http://creativecommons.org/licenses/by-sa/3.0/",
    download=True,
    instrumental=False,
):
    return {
        "id": str(track_id),
        "name": title,
        "artist_name": artist,
        "album_name": "Álbum",
        "releasedate": "2015-06-01",
        "duration": duration,
        "license_ccurl": licence,
        "audio": f"https://jamendo.test/stream/{track_id}",
        "audiodownload": f"https://jamendo.test/download/{track_id}" if download else "",
        "audiodownload_allowed": download,
        "shareurl": f"https://jamendo.test/track/{track_id}",
        "musicinfo": {
            "vocalinstrumental": "instrumental" if instrumental else "vocal",
            "tags": {"genres": list(tags), "instruments": [], "vartags": []},
        },
    }


class FakeJamendo:
    """tracks: [track dicts]; files: {track id: bytes}; `cut`: ids whose download breaks."""

    def __init__(self):
        self.tracks = []
        self.files = {}
        self.cut = set()
        self.requests = []

    def handles(self, url):
        return "jamendo" in url

    def urlopen(self, request, timeout=None):
        url = request.full_url if hasattr(request, "full_url") else request
        parsed = urllib.parse.urlparse(url)
        params = dict(urllib.parse.parse_qsl(parsed.query))
        self.requests.append((parsed.path, params))
        if parsed.path.startswith("/download/"):
            track_id = parsed.path.rsplit("/", 1)[-1]
            if track_id in self.cut:
                return _Broken(b"ID3" + b"x" * 1000, "audio/mpeg")
            # Like Jamendo's storage: the MP3 arrives labelled as «text/html».
            data = self.files.get(track_id, b"ID3" + b"m" * 4000)
            return FakeResponse(data, "text/html; charset=UTF-8")
        if not parsed.path.endswith("/tracks/"):
            raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO())
        found = self.tracks
        if params.get("fuzzytags"):
            wanted = set(params["fuzzytags"].split())
            found = [t for t in found if wanted & set(t["musicinfo"]["tags"]["genres"])]
        if params.get("search"):
            found = [t for t in found if params["search"].lower() in t["name"].lower()]
        if params.get("vocalinstrumental") == "instrumental":
            found = [t for t in found if t["musicinfo"]["vocalinstrumental"] == "instrumental"]
        offset, limit = int(params.get("offset", 0)), int(params.get("limit", 50))
        body = {
            "headers": {"status": "success", "code": 0, "results_count": len(found)},
            "results": found[offset : offset + limit],
        }
        return FakeResponse(json.dumps(body).encode())


class _Broken(FakeResponse):
    """A download that stops halfway."""

    def read(self, size=-1):
        if self.tell() > 500:
            raise TimeoutError("connection lost")
        return super().read(min(size, 600) if size and size > 0 else 600)
