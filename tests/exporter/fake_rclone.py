"""Fake `rclone` for the tests: installed on the PATH by the `rclone` fixture.

A remote is a folder (FAKE_RCLONE_ROOT/<remote name>/<path>) and every call is logged, one
JSON list per line, to FAKE_RCLONE_LOG. FAKE_RCLONE_MODE simulates failures:

- fail: every upload fails (with the token in the message, as a careless tool could do)
- fail-once: the first upload fails, the retry works
- short: the uploaded dump arrives one byte short
- revoked: the Google token was revoked
- offline: no connection
- fail-delete: deleting old copies fails

The archive in Drive (drive-storage.md) adds copy, cryptcheck, about and recursive lsf:
gcrypt is "encrypted" with the identity, so cryptcheck compares the contents. FAKE_RCLONE_ABOUT
is the JSON answer of `about`.
"""

import fnmatch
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

VALUED = {"--combined", "--exclude", "--stats"}
flags, positional, excludes, combined = set(), [], [], None
index = 0
while index < len(rest):
    arg = rest[index]
    if arg in VALUED:
        value = rest[index + 1]
        if arg == "--exclude":
            excludes.append(value)
        elif arg == "--combined":
            combined = value
        index += 2
        continue
    if arg.startswith("-"):
        flags.add(arg)
    else:
        positional.append(arg)
    index += 1


def excluded(relative):
    for pattern in excludes:
        if pattern.startswith("/"):
            if fnmatch.fnmatch(relative, pattern[1:]) or fnmatch.fnmatch(
                relative, pattern[1:].rstrip("*").rstrip("/") + "/*"
            ):
                return True
        elif fnmatch.fnmatch(Path(relative).name, pattern):
            return True
    return False


def tree(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return {}
    return {
        p.relative_to(folder).as_posix(): p
        for p in sorted(folder.rglob("*"))
        if p.is_file() and not excluded(p.relative_to(folder).as_posix())
    }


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


def place(arg):
    """A remote (name:path) or a local path."""
    return local(arg) if ":" in arg and not arg.startswith("/") else Path(arg)


if command == "copyto":
    source, target = place(positional[0]), place(positional[1])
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
elif command == "lsf" and "-R" in flags:
    folder = local(positional[-1])
    if not folder.is_dir():
        die(f"error listing: directory not found: {positional[-1]}")
    print("\n".join(tree(folder)))
elif command == "copy":
    source, target = place(positional[0]), place(positional[1])
    if not source.is_dir():
        die(f"error reading source directory: directory not found: {positional[0]}")
    for relative, path in tree(source).items():
        destination = target / relative
        if "--ignore-existing" in flags and destination.exists():
            continue
        if "--dry-run" in flags:
            sys.stderr.write(f"NOTICE: {relative}: Skipped copy as --dry-run is set\n")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(path.read_bytes())
elif command == "cryptcheck":
    source, target = tree(place(positional[0])), tree(place(positional[1]))
    lines = []
    for relative, path in source.items():
        if relative not in target:
            lines.append(f"- {relative}")
        elif target[relative].read_bytes() != path.read_bytes():
            lines.append(f"* {relative}")
        else:
            lines.append(f"= {relative}")
    if "--one-way" not in flags:
        lines += [f"+ {relative}" for relative in target if relative not in source]
    if combined:
        Path(combined).write_text("\n".join(lines) + "\n")
    differences = sum(1 for line in lines if not line.startswith("="))
    if differences:
        die(f"ERROR : {differences} differences found")
elif command == "about":
    local(positional[0])
    print(os.environ.get("FAKE_RCLONE_ABOUT", '{"total": 16106127360, "free": 12884901888}'))
elif command in ("lsjson", "lsf"):
    folder = local(positional[-1])
    if not folder.is_dir():
        if command == "lsf" and local(positional[-1]).is_file():
            print(local(positional[-1]).name)
            sys.exit(0)
        die(f"error listing: directory not found: {positional[-1]}")
    files = sorted(p for p in folder.iterdir() if p.is_file())
    if command == "lsjson":
        entries = [{"Path": p.name, "Name": p.name, "Size": p.stat().st_size} for p in files]
        print(json.dumps(entries))
    else:
        print("\n".join(p.name for p in files))
elif command == "deletefile":
    if mode == "fail-delete":
        die("Failed to delete: googleapi: Error 403: insufficientPermissions")
    local(positional[0]).unlink()
elif command == "cat":
    sys.stdout.write(local(positional[0]).read_text())
else:
    die(f"unknown command {command}")
