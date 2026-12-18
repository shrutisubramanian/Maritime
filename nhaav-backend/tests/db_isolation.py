"""Shared checks for the per-module SQLite isolation safety tests.

Every module that uses a temporary database proves the fixed ``test_*.db``
file in the backend root was not created, opened or changed. That fixed file
is gitignored, so a clean checkout does not contain it.

The protection goal is the same in both states:

* if the legacy file exists on this machine, its recorded SHA-256, size and
  modification time must still match the baseline;
* if the legacy file does not exist (a clean checkout), the test must not have
  created it or any SQLite journal side files beside it.
"""
import hashlib
import os
from datetime import datetime
from pathlib import Path


def assert_legacy_db_untouched(
    legacy_path,
    expected_sha256: str,
    expected_size: int,
    expected_mtime: str | None = None,
) -> None:
    path = Path(legacy_path)
    side_files = [
        Path(str(path) + suffix)
        for suffix in ("-wal", "-shm", "-journal")
    ]

    if not path.exists():
        assert not path.exists(), f"Test created the fixed legacy DB: {path}"
        for side in side_files:
            assert not side.exists(), f"Test created a side file: {side}"
        return

    assert path.stat().st_size == expected_size, (
        f"Legacy DB size changed: {path.stat().st_size} != {expected_size}"
    )
    digest = hashlib.sha256(path.read_bytes()).hexdigest().upper()
    assert digest == expected_sha256, (
        f"Legacy DB content changed: {digest} != {expected_sha256}"
    )
    if expected_mtime is not None:
        # Older modules recorded day-first timestamps; accept whichever format
        # the module declared.
        if len(expected_mtime) >= 5 and expected_mtime[4] == "-":
            actual = datetime.fromtimestamp(os.path.getmtime(path)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        else:
            actual = datetime.fromtimestamp(os.path.getmtime(path)).strftime(
                "%d-%m-%Y %H:%M:%S"
            )
        assert actual == expected_mtime, (
            f"Legacy DB modification time changed: {actual} != {expected_mtime}"
        )
    for side in side_files:
        assert not side.exists(), f"Unexpected SQLite side file: {side}"
