"""Fake `rclone` for the tests: installed on the PATH by the `rclone` fixture.

A remote is a folder (FAKE_RCLONE_ROOT/<remote name>/<path>) and every call is logged, one
JSON list per line, to FAKE_RCLONE_LOG. FAKE_RCLONE_MODE simulates failures:

- fail: every upload fails (with the token in the message, as a careless tool could do)
- fail-once: the first upload fails, the retry works
- short: the uploaded dump arrives one byte short
- revoked: the Google token was revoked
- offline: no connection
- fail-delete: deleting old copies fails
"""

import json
import os
import sys
from pathlib import Path

root = Path(os.environ["FAKE_RCLONE_ROOT"])
log = Path(os.environ["FAKE_RCLONE_LOG"])
mode = os.environ.get("FAKE_RCLONE_MODE", "")
token = os.environ.get("RCLONE_CONFIG_GDRIVE_TOKEN", "")
args = sys.argv[1:]
with log.open("a") as out:
    out.write(json.dumps(args) + "\n")


def die(message):
    sys.stderr.write(message + "\n")
    sys.exit(1)


if args[:2] != ["--config", "/dev/null"]:
    die("expected --config /dev/null first")
command, rest = args[2], args[3:]


def local(remote):
    name, _, path = remote.partition(":")
    if not os.environ.get(f"RCLONE_CONFIG_{name.upper()}_TYPE"):
        die(f'Failed to create file system for "{remote}": didn\'t find section in config file')
    return root / name / path.lstrip("/")


if mode == "revoked":
    die(
        "Failed to create file system: couldn't fetch token: oauth2: cannot fetch token: "
        '400 Bad Request Response: {"error": "invalid_grant", '
        '"error_description": "Token has been expired or revoked."} ' + token
    )
if mode == "offline":
    die('Get "https://www.googleapis.com/drive/v3/files": dial tcp: lookup x: no such host')

if command == "copyto":
    source, target = Path(rest[0]), local(rest[1])
    if mode == "fail":
        die(f"Failed to copy: googleapi: Error 500: backendError, using token {token}")
    if mode == "fail-once":
        marker = root / ".failed-once"
        if not marker.exists():
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("x")
            die("Failed to copy: googleapi: Error 503: try again later")
    target.parent.mkdir(parents=True, exist_ok=True)
    data = source.read_bytes()
    if mode == "short" and target.name.endswith(".dump"):
        data = data[:-1]
    target.write_bytes(data)
elif command in ("lsjson", "lsf"):
    folder = local(rest[-1])
    if not folder.is_dir():
        die(f"error listing: directory not found: {rest[-1]}")
    files = sorted(p for p in folder.iterdir() if p.is_file())
    if command == "lsjson":
        entries = [{"Path": p.name, "Name": p.name, "Size": p.stat().st_size} for p in files]
        print(json.dumps(entries))
    else:
        print("\n".join(p.name for p in files))
elif command == "deletefile":
    if mode == "fail-delete":
        die("Failed to delete: googleapi: Error 403: insufficientPermissions")
    local(rest[0]).unlink()
elif command == "cat":
    sys.stdout.write(local(rest[0]).read_text())
else:
    die(f"unknown command {command}")
