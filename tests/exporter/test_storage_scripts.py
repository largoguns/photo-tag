"""Mount and health scripts of the «storage» service (docs/spec/drive-storage.md).

They run with a simulated /proc/self/mountinfo (MOUNTINFO), the host folder in a temporary
folder (ARCHIVE_HOST, Drive in its «archive» subfolder) and stand-ins for fusermount and
rclone on PATH that only log how they were called.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

DOCKER = Path(__file__).resolve().parents[2] / "docker"
MOUNT = DOCKER / "storage-mount.sh"
HEALTH = DOCKER / "storage-health.sh"

pytestmark = pytest.mark.skipif(
    not (shutil.which("sh") and shutil.which("awk")), reason="needs sh and awk"
)


def bind_line(host, propagation="shared:1"):
    return (
        f"1372 1335 8:2 /mnt/phototag-archive {host} rw,relatime {propagation}"
        " - ext4 /dev/sda2 rw,errors=remount-ro\n"
    )


def fuse_line(mnt):
    return (
        f"523 1372 0:85 / {mnt} rw,nosuid,nodev,relatime shared:594"
        " - fuse.rclone gcrypt{abc}:archive rw,user_id=0,group_id=0,allow_other\n"
    )


@pytest.fixture
def env(tmp_path):
    """Host folder, mountinfo and fake binaries; returns a helper to run a script."""
    host = tmp_path / "host"
    mnt = host / "archive"
    mnt.mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"
    calls.touch()
    for name in ("fusermount3", "fusermount", "rclone"):
        fake = bin_dir / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n')
        fake.chmod(0o755)
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("1335 1 8:2 / / rw,relatime - overlay overlay rw\n")

    class Env:
        def __init__(self):
            self.host = host
            self.mnt = mnt
            self.mountinfo = mountinfo
            self.calls = calls

        def mounts(self, *lines):
            mountinfo.write_text(mountinfo.read_text() + "".join(lines))

        def run(self, script):
            return subprocess.run(
                ["sh", str(script)],
                env={
                    **os.environ,
                    "PATH": f"{bin_dir}:{os.environ['PATH']}",
                    "MOUNTINFO": str(mountinfo),
                    "ARCHIVE_HOST": str(host),
                },
                capture_output=True,
                text=True,
                timeout=10,
            )

        def logged(self):
            return calls.read_text().splitlines()

    return Env()


def test_with_only_the_host_bind_drive_is_mounted_in_its_subfolder(env):
    env.mounts(bind_line(env.host))

    result = env.run(MOUNT)

    assert result.returncode == 0, result.stderr
    assert not [c for c in env.logged() if c.startswith("fusermount")]
    mounts = [c for c in env.logged() if c.startswith(f"rclone mount gcrypt:archive {env.mnt} ")]
    # The host bind makes the folder a mount point: rclone refuses it without this flag.
    assert mounts and "--allow-non-empty" in mounts[0]
    assert "anterior" not in result.stderr


def test_a_fuse_left_in_the_subfolder_is_unmounted_and_logged(env):
    env.mounts(bind_line(env.host), fuse_line(env.mnt))

    result = env.run(MOUNT)

    assert f"fusermount3 -uz {env.mnt}" in env.logged()
    assert "Había un montaje de Drive anterior" in result.stderr
    # Still mounts again: the bind is there.
    assert [c for c in env.logged() if c.startswith("rclone mount")]


def test_a_fuse_on_another_folder_does_not_count(env):
    env.mounts(bind_line(env.host), fuse_line(env.host))

    env.run(MOUNT)

    assert not [c for c in env.logged() if c.startswith("fusermount")]


def test_without_the_host_bind_drive_is_not_mounted(env):
    result = env.run(MOUNT)

    assert result.returncode != 0
    assert "La carpeta del host no está montada en el contenedor" in result.stderr
    assert not [c for c in env.logged() if c.startswith("rclone")]
    assert not [c for c in env.logged() if c.startswith("fusermount")]


def test_with_only_a_dead_fuse_it_is_unmounted_but_drive_is_not_mounted(env):
    env.mounts(fuse_line(env.mnt))

    result = env.run(MOUNT)

    assert result.returncode != 0
    assert f"fusermount3 -uz {env.mnt}" in env.logged()
    assert not [c for c in env.logged() if c.startswith("rclone")]


@pytest.fixture
def marker(env):
    (env.mnt / ".phototag-archive").write_text("phototag\n")


def test_health_fails_without_the_bind(env, marker):
    env.mounts(fuse_line(env.mnt))

    assert env.run(HEALTH).returncode != 0


def test_health_fails_with_a_private_bind(env, marker):
    env.mounts(bind_line(env.host, propagation="master:1"), fuse_line(env.mnt))

    assert env.run(HEALTH).returncode != 0


def test_health_fails_without_the_fuse(env, marker):
    env.mounts(bind_line(env.host))

    assert env.run(HEALTH).returncode != 0


def test_health_fails_without_the_marker(env):
    env.mounts(bind_line(env.host), fuse_line(env.mnt))

    assert env.run(HEALTH).returncode != 0


def test_health_fails_with_the_fuse_on_the_host_folder_itself(env, marker):
    # The old layout: Drive over the bind, which web and worker would bind dead.
    (env.host / ".phototag-archive").write_text("phototag\n")
    env.mounts(bind_line(env.host), fuse_line(env.host))

    assert env.run(HEALTH).returncode != 0


def test_health_passes_with_a_shared_bind_the_fuse_and_the_marker(env, marker):
    env.mounts(bind_line(env.host), fuse_line(env.mnt))

    result = env.run(HEALTH)

    assert result.returncode == 0, result.stderr
