"""Regression tests: home selection, CLI JSON, saved account settings, louver label."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from quilt_hp.cli import output, session
from quilt_hp.cli.settings import Settings, SettingsStore
from quilt_hp.client import QuiltClient
from quilt_hp.models.system import SystemInfo
from tests.client_harness import connect


@pytest.mark.parametrize(
    ("wanted", "chosen"),
    [("Home", "Home"), ("home", "Home"), ("beach", "Beach Home"), ("Beach Home", "Beach Home")],
)
async def test_exact_home_name_wins_over_substring(wanted: str, chosen: str) -> None:
    client = QuiltClient("user@example.com", home=wanted)
    connect(client)
    client._connected().sysinfo.list_systems = AsyncMock(
        return_value=[SystemInfo("1", "Beach Home", ""), SystemInfo("2", "Home", "")]
    )
    await client.get_system_id()
    assert client.system_name == chosen


def test_json_output_has_no_nan(capsys: pytest.CaptureFixture[str]) -> None:
    output.print_json({"a": float("nan"), "b": [1.5, float("inf")], "c": {"d": 2}})
    assert json.loads(capsys.readouterr().out) == {"a": None, "b": [1.5, None], "c": {"d": 2}}


def test_switching_account_drops_saved_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SettingsStore(tmp_path / "settings.json")
    store.save(Settings(email="a@example.com", home="A House"))
    monkeypatch.setattr(session, "settings", store)

    assert session.resolve(None, None) == ("a@example.com", "A House")
    assert session.resolve("b@example.com", None) == ("b@example.com", None)
    # Naming a home with the new account works too.
    assert session.resolve("c@example.com", "C Flat") == ("c@example.com", "C Flat")
    # Nothing is saved until it has worked.
    assert (store.load().email, store.load().home) == ("a@example.com", "A House")
    store.remember_account("b@example.com", None)
    assert (store.load().email, store.load().home) == ("b@example.com", None)


@pytest.mark.parametrize(("position", "label"), [(0.6, "Down"), (0.2, "Horizontal")])
def test_louver_fixed_position_shows_position_name(position: float, label: str) -> None:
    """The fixed position is a 0.20–1.00 fraction; it used to show as "1°" or "0°"."""
    from quilt_hp.cli.tui.room_panels import RoomPanels
    from quilt_hp.models.enums import LouverMode

    idu = SimpleNamespace(
        controls=SimpleNamespace(louver_mode=LouverMode.FIXED, louver_fixed_position=position)
    )
    space = SimpleNamespace(controls=SimpleNamespace(hvac_mode=None))
    text = RoomPanels._control_prompt(SimpleNamespace(idu=idu), "louver", space).plain  # type: ignore[arg-type]
    assert text.endswith(f"Fixed · {label}")
    assert "°" not in text


async def test_tui_refresh_fetches_fresh_snapshot() -> None:
    """``r`` must reach the server even while the 30 s snapshot cache is fresh."""
    from quilt_hp._proto import quilt_hds_pb2 as hds
    from quilt_hp.cli.tui.home import HomeScreen
    from quilt_hp.models.system import SystemSnapshot

    client = QuiltClient("user@example.com", snapshot_ttl_s=30)
    client._system_id = "sys"
    connect(client)
    client._connected().hds.get_system = AsyncMock(
        side_effect=lambda _sid: SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    )
    await client.get_snapshot()
    screen = HomeScreen.__new__(HomeScreen)
    screen._client = client
    screen._adopt = MagicMock()  # type: ignore[method-assign]
    screen._fetch_energy = MagicMock()  # type: ignore[method-assign]
    screen.notify = MagicMock()  # type: ignore[method-assign]
    await HomeScreen.action_refresh.__wrapped__(screen)  # type: ignore[attr-defined]
    assert client._connected().hds.get_system.await_count == 2
