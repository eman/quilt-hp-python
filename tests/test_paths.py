"""Tests for quilt_hp._paths."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from quilt_hp import _paths


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_app_config_dir_tightens_existing_permissive_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "quilt-hp"
    target.mkdir(mode=0o755)
    target.chmod(0o755)
    monkeypatch.setattr(_paths, "user_config_dir", lambda _app: str(target))

    assert _paths.app_config_dir() == target
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
