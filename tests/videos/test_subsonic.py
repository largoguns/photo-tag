import hashlib
import json
import urllib.error

import pytest

from tests.videos.fake_navidrome import FakeNavidrome, FakeResponse, song
from videos.services import subsonic

PASSWORD = "s3cret-pass"


@pytest.fixture
def navidrome(monkeypatch):
    fake = FakeNavidrome(
        playlists={"PhotoTag": [song("1", "Uno"), song("2", "Dos", duration=95.5)]},
        files={"1": b"ID3" + b"x" * 5000},
    )
    monkeypatch.setattr(subsonic.urllib.request, "urlopen", fake.urlopen)
    return fake


@pytest.fixture
def client():
    return subsonic.Client("http://192.0.2.10:4533/", "phototag", PASSWORD, timeout=10)


def test_token_authentication_with_a_fresh_salt(navidrome, client):
    client.ping()
    client.ping()
    (_, first), (_, second) = navidrome.requests
    for params in (first, second):
        assert params["u"] == "phototag"
        assert params["t"] == hashlib.md5((PASSWORD + params["s"]).encode()).hexdigest()
        assert (params["v"], params["c"], params["f"]) == ("1.16.1", "phototag", "json")
        assert "p" not in params  # the password itself never travels
    assert first["s"] != second["s"]


def test_playlists_and_songs(navidrome, client):
    (playlist,) = client.playlists()
    assert playlist["name"] == "PhotoTag"
    songs = client.playlist(playlist["id"])
    assert [(s.id, s.title, s.duration) for s in songs] == [("1", "Uno", 180.0), ("2", "Dos", 95.5)]


def test_download_with_a_size_limit(navidrome, client, tmp_path):
    target = tmp_path / "song.mp3"
    assert client.download("1", target, max_bytes=10_000) == 5003
    assert target.read_bytes().startswith(b"ID3")
    with pytest.raises(subsonic.SubsonicError, match="too big"):
        client.download("1", tmp_path / "big.mp3", max_bytes=1000)
    with pytest.raises(subsonic.SubsonicError):
        client.download("missing", tmp_path / "missing.mp3", max_bytes=10_000)


def test_preview_reads_only_the_first_seconds(navidrome, client):
    navidrome.files["1"] = b"m" * 1_000_000
    data = client.preview("1", seconds=15, bitrate=128)
    assert len(data) == 15 * 128 * 1000 // 8
    endpoint, params = navidrome.requests[-1]
    assert endpoint == "stream" and params["format"] == "mp3" and params["maxBitRate"] == "128"


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError(ConnectionRefusedError()),
        urllib.error.HTTPError("http://x/?t=secret", 401, "Unauthorized", {}, None),
        TimeoutError(),
    ],
)
def test_network_errors_never_show_the_signed_url(monkeypatch, client, failure):
    def fail(request, timeout=None):
        raise failure

    monkeypatch.setattr(subsonic.urllib.request, "urlopen", fail)
    with pytest.raises(subsonic.SubsonicError) as error:
        client.ping()
    message = str(error.value)
    assert "192.0.2.10" not in message and PASSWORD not in message and "t=" not in message


def test_failed_status_and_broken_json(monkeypatch, client):
    answers = iter(
        [
            FakeResponse(
                json.dumps(
                    {
                        "subsonic-response": {
                            "status": "failed",
                            "error": {"code": 40, "message": "Wrong username or password"},
                        }
                    }
                ).encode()
            ),
            FakeResponse(b"<html>not json</html>"),
        ]
    )
    monkeypatch.setattr(subsonic.urllib.request, "urlopen", lambda r, timeout=None: next(answers))
    with pytest.raises(subsonic.SubsonicError, match="40 Wrong username"):
        client.ping()
    with pytest.raises(subsonic.SubsonicError, match="invalid response"):
        client.ping()


def test_not_configured():
    assert not subsonic.Client("", "", "").configured
    with pytest.raises(subsonic.SubsonicError):
        subsonic.Client("", "", "").ping()
