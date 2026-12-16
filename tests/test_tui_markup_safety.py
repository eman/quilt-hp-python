"""Room/device names and error text must render literally in the TUI, never as markup."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Static

from quilt_hp.cli.tui.app import QuiltApp
from quilt_hp.cli.tui.boot import BootErrorScreen, OtpScreen
from quilt_hp.cli.tui.dialogs import ConfirmScreen, RoomSettingsScreen, TextDialog, ValueDialog

if TYPE_CHECKING:
    from textual.screen import Screen

HOSTILE = "Den [/] [bold]x [ red] [$primary] a\\[b] x\\"


class _Host(App[None]):
    def __init__(self, screen: Screen[Any]) -> None:
        super().__init__()
        self._screen = screen

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self._screen)


def _rendered_text(screen: Screen[Any]) -> str:
    return "\n".join(str(w.render()) for w in screen.query("Static, Label"))


@pytest.mark.parametrize(
    "screen",
    [
        BootErrorScreen(HOSTILE, hint=HOSTILE),
        OtpScreen(HOSTILE),
        ConfirmScreen(HOSTILE, HOSTILE, "OK"),
        ValueDialog(HOSTILE, 20.0, 8.0, 32.0, "°C"),
        TextDialog(HOSTILE, "dial"),
        RoomSettingsScreen(HOSTILE, []),
    ],
    ids=lambda s: type(s).__name__,
)
async def test_screens_show_markup_like_text_literally(screen: Screen[Any]) -> None:
    app = _Host(screen)
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        assert HOSTILE in _rendered_text(app.screen)


async def test_quilt_app_notifications_are_plain_text(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    def _record(self: App[None], message: str, **kwargs: Any) -> None:
        seen.append(kwargs["markup"])

    monkeypatch.setattr(App, "notify", _record)
    app = QuiltApp.__new__(QuiltApp)
    app.notify(HOSTILE, severity="error")
    app.notify(HOSTILE, markup=True)
    assert seen == [False, False]
