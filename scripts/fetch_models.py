"""Download the models too big for the repository (docs/spec/restore-ai.md).

Run by the one-off «models» service on every deployment, never by the application:

    python scripts/fetch_models.py models/remote.json /data/models

Each entry of remote.json (name, url, size, sha256, license, source_revision) is fetched
only when it is missing or its sha256 does not match: it is written to «name.part» and
renamed when complete and checked, so a half file is never left behind. Only ONNX files
and the plain-text vocabularies some of them need (the «tokens.txt» of the dictation
model): PyTorch weights (.pth, .pt, .ckpt, .bin) are pickles that can run code when opened.
A failed download never fails the deployment: that step or engine is simply not
available (Administration shows it so). Nothing is deleted: files no longer listed are
printed for the administrator to remove by hand. Standard library only.
"""

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

CHUNK = 1 << 20
TIMEOUT = 120  # seconds without data
ALLOWED = (".onnx", ".txt")


def fetch(entry, target_dir):
    """Download one model; True if it is there (already or now) with the right sha256."""
    name = entry["name"]
    if Path(name).name != name or not name.endswith(ALLOWED):
        print(f"{name}: refused, only ONNX files (and their .txt vocabularies) are fetched")
        return False
    target = Path(target_dir) / name
    if target.is_file() and sha256_of(target) == entry["sha256"]:
        print(f"{name}: already there")
        return True
    partial = target.with_name(f"{name}.part")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(entry["url"], timeout=TIMEOUT) as response:  # noqa: S310
            with partial.open("wb") as out:
                while chunk := response.read(CHUNK):
                    digest.update(chunk)
                    out.write(chunk)
    except (OSError, ValueError) as exc:
        partial.unlink(missing_ok=True)
        print(f"{name}: not downloaded ({exc}); it stays unavailable")
        return False
    if digest.hexdigest() != entry["sha256"]:
        partial.unlink(missing_ok=True)
        print(f"{name}: wrong sha256 {digest.hexdigest()}; it stays unavailable")
        return False
    partial.replace(target)
    print(f"{name}: downloaded, {target.stat().st_size} bytes")
    return True


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def leftovers(entries, target_dir):
    """Files of the folder that remote.json no longer lists (never deleted here)."""
    listed = {entry.get("name") for entry in entries}
    folder = Path(target_dir)
    return sorted(
        path.name
        for path in folder.iterdir()
        if path.is_file() and path.name not in listed and path.name.endswith(ALLOWED)
    )


def main(manifest, target_dir):
    try:
        entries = json.loads(Path(manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"{manifest}: unreadable ({exc}); no remote models")
        return []
    try:
        Path(target_dir).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"{target_dir}: cannot be used ({exc}); no remote models")
        return [False for _entry in entries]
    results = [fetch(entry, target_dir) for entry in entries]
    for name in leftovers(entries, target_dir):
        print(f"{name}: no longer used; you can delete it from the models folder")
    return results


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "models/remote.json", *sys.argv[2:3] or ["models"])
    sys.exit(0)  # never fails the deployment
