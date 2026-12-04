"""Download the models too big for the repository (docs/spec/colorize-engines.md).

Run by the Dockerfile when the image is built, never at run time:

    python scripts/fetch_models.py models/remote.json models/

Each entry of remote.json (name, url, size, sha256) is downloaded to a temporary file and
kept only if its sha256 matches. A failed or wrong download never fails the build: that
engine is simply not available (Administration shows it so). Standard library only.
"""

import hashlib
import json
import sys
import urllib.request
from pathlib import Path

CHUNK = 1 << 20
TIMEOUT = 120  # seconds without data


def fetch(entry, target_dir):
    """Download one model; True if it is there (already or now) with the right sha256."""
    target = Path(target_dir) / entry["name"]
    if target.is_file() and sha256_of(target) == entry["sha256"]:
        print(f"{entry['name']}: already there")
        return True
    partial = target.with_name(f".{target.name}.partial")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(entry["url"], timeout=TIMEOUT) as response:  # noqa: S310
            with partial.open("wb") as out:
                while chunk := response.read(CHUNK):
                    digest.update(chunk)
                    out.write(chunk)
    except (OSError, ValueError) as exc:
        partial.unlink(missing_ok=True)
        print(f"{entry['name']}: not downloaded ({exc}); the engine stays unavailable")
        return False
    if digest.hexdigest() != entry["sha256"]:
        partial.unlink(missing_ok=True)
        print(f"{entry['name']}: wrong sha256 {digest.hexdigest()}; the engine stays unavailable")
        return False
    partial.replace(target)
    print(f"{entry['name']}: downloaded, {target.stat().st_size} bytes")
    return True


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def main(manifest, target_dir):
    try:
        entries = json.loads(Path(manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"{manifest}: unreadable ({exc}); no remote models")
        return []
    Path(target_dir).mkdir(parents=True, exist_ok=True)
    return [fetch(entry, target_dir) for entry in entries]


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "models/remote.json", *sys.argv[2:3] or ["models"])
    sys.exit(0)  # never fails the build
