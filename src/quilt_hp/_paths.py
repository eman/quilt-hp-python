"""Platform-appropriate config directory for quilt-hp.

  macOS  → ~/Library/Application Support/quilt-hp/
  Linux  → $XDG_CONFIG_HOME/quilt-hp/  (default ~/.config/quilt-hp/)
  Windows → %APPDATA%\\quilt-hp\\

Files
-----
  tokens.json    Cached Cognito tokens, keyed by email
  settings.json  CLI/TUI user preferences (email, home, use_fahrenheit, dark)
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from platformdirs import user_config_dir

_APP = "quilt-hp"


def app_config_dir() -> Path:
    """Return the platform-appropriate config directory, creating if needed.

    The directory is created user-only (0o700) because it holds cached
    authentication tokens.
    """
    d = Path(user_config_dir(_APP))
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    # ``mkdir(mode=...)`` is ignored for a directory that already exists (e.g.
    # one created by an older release under a 022 umask), and the settings
    # file is written with default permissions. Tighten it on every call.
    if os.name == "posix":
        with contextlib.suppress(OSError):
            if d.stat().st_mode & 0o077:
                d.chmod(0o700)
    return d
