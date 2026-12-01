"""A minimal fake Navidrome (Subsonic API) to try the video music without a real server.

Each subfolder of MUSIC_DIR is a playlist (its name is the folder name) and each audio
file in it a song; title, artist and duration come from ffprobe. Every request must
carry a valid token for the user and password below, as with the real server.

Usage (the Docker test image has ffmpeg):
    python scripts/agents/fake_navidrome.py MUSIC_DIR [--port 4533]
    # user "phototag", password from FAKE_NAVIDROME_PASSWORD (default "demo-password")
Then point PhotoTag at it: NAVIDROME_URL=http://127.0.0.1:4533 NAVIDROME_USER=phototag
NAVIDROME_PASSWORD=demo-password.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

USER = "phototag"
PASSWORD = os.environ.get("FAKE_NAVIDROME_PASSWORD", "demo-password")
AUDIO = {".mp3", ".ogg", ".flac", ".m4a", ".wav", ".opus"}


def probe(path):
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:format_tags=title,artist",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    fmt = json.loads(result.stdout or "{}").get("format", {})
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    return {
        "title": tags.get("title") or path.stem,
        "artist": tags.get("artist") or "",
        "duration": round(float(fmt.get("duration") or 0)),
    }


def load(folder):
    playlists, songs = [], {}
    for index, directory in enumerate(sorted(p for p in Path(folder).iterdir() if p.is_dir())):
        entries = []
        for path in sorted(directory.iterdir()):
            if path.suffix.lower() not in AUDIO:
                continue
            song_id = hashlib.sha1(str(path).encode()).hexdigest()[:12]
            info = probe(path)
            songs[song_id] = path
            entries.append({"id": song_id, "suffix": path.suffix[1:], **info})
        playlists.append(
            {
                "id": f"pl{index}",
                "name": directory.name,
                "entry": entries,
                "songCount": len(entries),
            }
        )
    return playlists, songs


class Handler(BaseHTTPRequestHandler):
    playlists, songs = [], {}

    def _json(self, body, status="ok"):
        data = json.dumps({"subsonic-response": {"status": status, "version": "1.16.1", **body}})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data.encode())

    def do_GET(self):  # noqa: N802 (http.server API)
        url = urllib.parse.urlparse(self.path)
        params = dict(urllib.parse.parse_qsl(url.query))
        endpoint = url.path.rsplit("/", 1)[-1].removesuffix(".view")
        token = hashlib.md5((PASSWORD + params.get("s", "")).encode()).hexdigest()  # noqa: S324
        if params.get("u") != USER or params.get("t") != token:
            return self._json(
                {"error": {"code": 40, "message": "Wrong username or password"}}, "failed"
            )
        if endpoint == "ping":
            return self._json({})
        if endpoint == "getPlaylists":
            items = [{k: v for k, v in p.items() if k != "entry"} for p in self.playlists]
            return self._json({"playlists": {"playlist": items}})
        if endpoint == "getPlaylist":
            found = next((p for p in self.playlists if p["id"] == params.get("id")), None)
            if found is None:
                return self._json({"error": {"code": 70, "message": "Not found"}}, "failed")
            return self._json({"playlist": found})
        if endpoint in ("download", "stream"):
            path = self.songs.get(params.get("id"))
            if path is None:
                return self._json({"error": {"code": 70, "message": "Not found"}}, "failed")
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(path.stat().st_size))
            self.end_headers()
            self.wfile.write(path.read_bytes())
            return None
        return self._json({"error": {"code": 0, "message": f"Unknown {endpoint}"}}, "failed")

    def log_message(self, fmt, *args):
        endpoint = urllib.parse.urlparse(self.path).path  # never the query (token)
        sys.stderr.write(f"fake-navidrome {endpoint} {args[1] if len(args) > 1 else ''}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("music_dir")
    parser.add_argument("--port", type=int, default=4533)
    args = parser.parse_args()
    Handler.playlists, Handler.songs = load(args.music_dir)
    for playlist in Handler.playlists:
        print(f"playlist «{playlist['name']}»: {playlist['songCount']} songs", flush=True)
    ThreadingHTTPServer(("0.0.0.0", args.port), Handler).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
