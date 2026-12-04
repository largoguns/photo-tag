"""Models from the Release, fetched when the image is built (colorize-engines.md)."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_models  # noqa: E402


def manifest(tmp_path, data, sha256):
    source = tmp_path / "source.onnx"
    source.write_bytes(data)
    entries = [{"name": "model.onnx", "url": source.as_uri(), "size": len(data), "sha256": sha256}]
    path = tmp_path / "remote.json"
    path.write_text(json.dumps(entries))
    return path


def test_a_good_download_is_kept(tmp_path):
    data = b"onnx bytes"
    path = manifest(tmp_path, data, hashlib.sha256(data).hexdigest())

    assert fetch_models.main(path, tmp_path / "models") == [True]
    assert (tmp_path / "models" / "model.onnx").read_bytes() == data
    assert fetch_models.main(path, tmp_path / "models") == [True]  # already there


def test_a_wrong_sha256_leaves_the_engine_unavailable_without_failing(tmp_path):
    path = manifest(tmp_path, b"tampered", "0" * 64)
    script = Path(fetch_models.__file__)

    done = subprocess.run(
        [sys.executable, str(script), str(path), str(tmp_path / "models")],
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0 and "wrong sha256" in done.stdout
    assert not list((tmp_path / "models").iterdir())  # no file, no partial


def test_an_unreachable_url_or_manifest_never_fails(tmp_path):
    entries = [{"name": "x.onnx", "url": (tmp_path / "missing").as_uri(), "sha256": "0" * 64}]
    path = tmp_path / "remote.json"
    path.write_text(json.dumps(entries))
    assert fetch_models.main(path, tmp_path / "models") == [False]
    assert fetch_models.main(tmp_path / "nothing.json", tmp_path / "models") == []


def test_the_manifest_of_the_repository_is_valid():
    root = Path(__file__).resolve().parents[1]
    entries = json.loads((root / "models" / "remote.json").read_text())
    for entry in entries:
        assert entry["url"].startswith("https://github.com/") and len(entry["sha256"]) == 64
        assert entry["size"] > 100_000_000  # only what does not fit in the repository
