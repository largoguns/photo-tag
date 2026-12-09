"""Daily database dump (docs/spec/remote-backup.md)."""

import os
import time

import pytest

from exporter.services import backup

pytestmark = pytest.mark.django_db


def test_backup_pruning(tmp_path):
    old = tmp_path / "phototag-20200101-030000.dump"
    new = tmp_path / "phototag-20990101-030000.dump"
    other = tmp_path / "keep.txt"
    for path in (old, new, other):
        path.write_text("x")
    stale = time.time() - 15 * 86400
    os.utime(old, (stale, stale))
    os.utime(other, (stale, stale))

    deleted = backup.prune_backups(tmp_path, retention_days=14)

    assert deleted == [old]
    assert new.exists() and other.exists()


def test_backup_skips_non_postgres():
    assert backup.backup_database() is None
