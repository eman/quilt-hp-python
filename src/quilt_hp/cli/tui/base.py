"""What screens share, and need from the running app, without importing it (an import cycle)."""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from textual.screen import Screen

if TYPE_CHECKING:
    from quilt_hp.client import QuiltClient
    from quilt_hp.models.system import SystemSnapshot


@runtime_checkable
class SnapshotHost(Protocol):
    """The app as screens see it: the shared snapshot and the unit preference."""

    use_f: bool

    @property
    def snapshot(self) -> SystemSnapshot | None: ...

    def update_snapshot(self, snap: SystemSnapshot) -> None: ...


class SnapshotScreen(Screen[None]):
    """A screen that shows the app's shared snapshot."""

    def __init__(self, snapshot: SystemSnapshot, client: QuiltClient) -> None:
        super().__init__()
        self._snapshot = snapshot  # fallback when not attached to a QuiltApp
        self._client = client

    @property
    def snapshot(self) -> SystemSnapshot:
        with contextlib.suppress(Exception):
            app = self.app
            if isinstance(app, SnapshotHost) and app.snapshot is not None:
                return app.snapshot
        return self._snapshot

    @property
    def use_f(self) -> bool:
        with contextlib.suppress(Exception):
            app = self.app
            if isinstance(app, SnapshotHost):
                return app.use_f
        return False

    def render_all(self) -> None:
        """Rebuild every part of the screen from the current snapshot."""
        raise NotImplementedError

    def _adopt(self, snap: SystemSnapshot) -> None:
        """Show a freshly fetched snapshot, here and on the other screens."""
        self._snapshot = snap
        app = self.app
        if isinstance(app, SnapshotHost):
            app.update_snapshot(snap)
        self.render_all()

    def action_back(self) -> None:
        self.app.pop_screen()

    def action_toggle_units(self) -> None:
        app = self.app
        if isinstance(app, SnapshotHost):
            app.use_f = not app.use_f


class LiveScreen(SnapshotScreen):
    """A screen that also follows live updates."""

    def catch_up(self) -> None:
        """Show what changed in the snapshot. Override this, not ``on_screen_resume``: Textual
        runs that handler for every class that defines it."""
        self.render_all()

    def snapshot_changed(self, _kind: str, _entity: object) -> None:
        """Called by the app after it merges a stream update into the snapshot."""
        self.catch_up()

    def on_screen_resume(self) -> None:
        # While a dialog (e.g. help) is on top, live updates go to it, not to this screen.
        self.catch_up()

    def refresh_units(self) -> None:
        """Called by the app when °C/°F changes, or stream recovery adopts a new snapshot."""
        self.render_all()
