"""Large models, fetched by the one-off «models» service on each deployment into the NAS
folder of models (docs/spec/restore-ai.md, «Cuándo se descargan»)."""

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


def test_a_file_with_another_sha256_is_downloaded_again(tmp_path):
    data = b"new version"
    path = manifest(tmp_path, data, hashlib.sha256(data).hexdigest())
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "model.onnx").write_bytes(b"old version")

    assert fetch_models.main(path, tmp_path / "models") == [True]
    assert (tmp_path / "models" / "model.onnx").read_bytes() == data
    assert not list((tmp_path / "models").glob("*.part"))


def test_a_correct_file_is_not_downloaded_again(tmp_path):
    data = b"onnx bytes"
    path = manifest(tmp_path, data, hashlib.sha256(data).hexdigest())
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "model.onnx").write_bytes(data)
    (tmp_path / "source.onnx").unlink()  # a download would fail now

    assert fetch_models.main(path, tmp_path / "models") == [True]


def test_only_onnx_files_are_fetched(tmp_path):
    source = tmp_path / "weights.pth"
    source.write_bytes(b"pickle")
    entries = [
        {"name": "weights.pth", "url": source.as_uri(), "sha256": "0" * 64},
        {"name": "../escape.onnx", "url": source.as_uri(), "sha256": "0" * 64},
    ]
    path = tmp_path / "remote.json"
    path.write_text(json.dumps(entries))

    assert fetch_models.main(path, tmp_path / "models") == [False, False]
    assert not list((tmp_path / "models").iterdir())
    assert not (tmp_path / "escape.onnx").exists()


def test_files_no_longer_listed_are_listed_but_kept(tmp_path, capsys):
    data = b"onnx bytes"
    path = manifest(tmp_path, data, hashlib.sha256(data).hexdigest())
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "old.onnx").write_bytes(b"old")

    fetch_models.main(path, tmp_path / "models")

    assert "old.onnx: no longer used" in capsys.readouterr().out
    assert (tmp_path / "models" / "old.onnx").exists()


def test_the_manifest_of_the_repository_is_valid():
    root = Path(__file__).resolve().parents[1]
    entries = json.loads((root / "models" / "remote.json").read_text())
    names = {entry["name"] for entry in entries}
    assert {
        "colorization_deoldify.onnx",
        "colorization_ddcolor_large.onnx",
        "restore_lama.onnx",
        "restore_real_esrgan_x2.onnx",
        "restore_codeformer.onnx",
        "restore_gfpgan_1.4.onnx",
    } <= names
    for entry in entries:
        assert entry["name"].endswith(".onnx") and len(entry["sha256"]) == 64
        assert entry["url"].startswith(("https://github.com/", "https://huggingface.co/"))
        # A fixed revision, never a moving one.
        assert "/main/" not in entry["url"] and "/latest/" not in entry["url"]
        assert entry["license"] and entry["source_revision"]
        assert entry["size"] > 10_000_000  # only what does not fit in the repository
