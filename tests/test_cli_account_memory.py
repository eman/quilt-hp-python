"""The CLI and TUI remember an account and home only once they have worked."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

from quilt_hp.cli import main as cli_main
from quilt_hp.cli import session
from quilt_hp.cli.settings import Settings, SettingsStore
from quilt_hp.cli.tui.boot import BootErrorScreen
from quilt_hp.cli.tui.home import HomeScreen
from quilt_hp.exceptions import QuiltAuthError, QuiltNotFoundError
from tests.tui_harness import load_snapshot

if TYPE_CHECKING:
    from textual.pilot import Pilot

GOOD = ("a@example.com", "A House")


class _Client:
    """Accepts one account with one home."""

    def __init__(self, email: str, *, home: str | None = None, token_store: object = None) -> None:
        self.email, self.home = email, home

    async def __aenter__(self) -> _Client:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def login(self, **_: Any) -> None:
        if self.email == "typo@example.com":
            raise QuiltAuthError("no such user")

    async def get_system_id(self) -> str:
        if self.home not in (None, "A House", "B House"):
            raise QuiltNotFoundError(f"No home matching {self.home!r}")
        return "sys"

    async def get_snapshot(self) -> Any:
        await self.get_system_id()
        return load_snapshot()

    async def list_comfort_settings(self) -> list[Any]:
        await self.get_system_id()
        return []


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SettingsStore:
    store = SettingsStore(tmp_path / "settings.json")
    store.save(Settings(email=GOOD[0], home=GOOD[1], use_fahrenheit=True))
    monkeypatch.setattr(session, "settings", store)
    monkeypatch.setattr(session, "QuiltClient", _Client)
    return store


def _run(*args: str) -> int:
    return CliRunner().invoke(cli_main.app, list(args)).exit_code


@pytest.mark.parametrize("command", ["info", "presets", "login"])
@pytest.mark.parametrize("bad", [("--home", "Typo"), ("--email", "typo@example.com")])
def test_a_mistyped_home_or_email_is_not_saved(
    store: SettingsStore, command: str, bad: tuple[str, str]
) -> None:
    if command == "login" and bad[0] == "--email":
        pytest.skip("login would prompt for a code")
    assert _run(command, *bad) == 1
    assert (store.load().email, store.load().home) == GOOD


@pytest.mark.parametrize("command", ["info", "presets", "login"])
def test_a_home_that_works_is_saved(store: SettingsStore, command: str) -> None:
    assert _run(command, "--home", "B House") == 0
    saved = store.load()
    assert (saved.email, saved.home, saved.use_fahrenheit) == (GOOD[0], "B House", True)


@pytest.mark.parametrize("command", ["info", "presets", "login"])
def test_switching_account_drops_the_other_accounts_home(
    store: SettingsStore, command: str
) -> None:
    assert _run(command, "--email", "b@example.com") == 0
    assert (store.load().email, store.load().home) == ("b@example.com", None)


async def _booted(pilot: Pilot[Any]) -> None:
    """Wait until the app shows its first screen, or the error screen, instead of loading."""
    async with asyncio.timeout(10):
        while not isinstance(pilot.app.screen, HomeScreen | BootErrorScreen):
            await pilot.pause(0.02)


@pytest.mark.parametrize(
    ("email", "home", "saved"),
    [
        (GOOD[0], "B House", (GOOD[0], "B House")),
        (GOOD[0], None, GOOD),
        ("b@example.com", None, ("b@example.com", "Example Home")),  # the home it opened
    ],
)
async def test_tui_saves_the_account_once_started(
    store: SettingsStore, email: str, home: str | None, saved: tuple[str, str]
) -> None:
    from quilt_hp.cli.tui import QuiltApp
    from tests.tui_harness import FakeClient

    app = QuiltApp(email, home, client=FakeClient(), settings_store=store)  # type: ignore[arg-type]
    async with app.run_test() as pilot:
        await _booted(pilot)
        assert (store.load().email, store.load().home) == saved


async def test_tui_saves_nothing_when_it_cannot_start(store: SettingsStore) -> None:
    from quilt_hp.cli.tui import QuiltApp
    from tests.tui_harness import FakeClient

    client = FakeClient()

    async def missing() -> Any:
        raise QuiltNotFoundError("No home matching 'Typo'")

    client.get_snapshot = missing  # type: ignore[method-assign]
    app = QuiltApp(GOOD[0], "Typo", client=client, settings_store=store)  # type: ignore[arg-type]
    async with app.run_test() as pilot:
        await _booted(pilot)
        assert isinstance(app.screen, BootErrorScreen)
    assert (store.load().email, store.load().home) == GOOD


def test_set_refuses_a_setpoint_that_is_not_a_number(
    store: SettingsStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from quilt_hp.services.space_controls import check_setpoint

    async def set_space(_self: object, _room: str, **kw: Any) -> None:
        check_setpoint("heat_setpoint_c", kw["heat_setpoint_c"])

    monkeypatch.setattr(_Client, "set_space", set_space, raising=False)
    result = CliRunner().invoke(
        cli_main.app, ["set", load_snapshot().rooms[0].name, "--heat", "nan"]
    )
    assert result.exit_code != 0  # newer Typer versions refuse it before the library does
    assert "Updated" not in result.output
    assert "heat" in result.output


@pytest.mark.parametrize(("args", "unit_type"), [([], "IndoorUnit"), (["--mode", "cool"], "str")])
def test_set_reuses_what_it_fetched_unless_the_room_changed(
    store: SettingsStore, monkeypatch: pytest.MonkeyPatch, args: list[str], unit_type: str
) -> None:
    written: list[str] = []

    async def write(_self: object, target: object, **_: Any) -> None:
        written.append(type(target).__name__)

    monkeypatch.setattr(_Client, "set_space", write, raising=False)
    monkeypatch.setattr(_Client, "set_indoor_unit", write, raising=False)
    assert _run("set", load_snapshot().rooms[0].name, "--fan", "low", *args) == 0
    assert written == (["Space"] if args else []) + [unit_type]
