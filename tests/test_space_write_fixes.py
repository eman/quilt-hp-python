"""Regression tests for space writes: turning on from Standby, preset handling, DRY, caching."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.client import QuiltClient
from quilt_hp.const import DEFAULT_COOL_SETPOINT_C, DEFAULT_HEAT_SETPOINT_C
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.enums import HVACMode
from quilt_hp.models.space import Space
from quilt_hp.models.system import SystemSnapshot
from quilt_hp.services.hds import HomeDatastoreService
from tests.client_harness import connect


def _space_proto(
    mode: int = hds.HVAC_MODE_STANDBY,
    heat: float = 8.0,
    cool: float = 40.0,
    preset: str = "cs-off",
) -> hds.Space:
    s = hds.Space()
    s.header.object_id = "s1"
    s.header.system_id = "sys"
    s.relationships.parent_space_id = "root"
    s.settings.name = "Dining Room"
    s.controls.hvac_mode = mode
    s.controls.temperature_setpoint_c = heat if mode == hds.HVAC_MODE_HEAT else cool
    s.controls.heating_temperature_setpoint_c = heat
    s.controls.cooling_temperature_setpoint_c = cool
    s.controls.comfort_setting_id_string = preset
    s.controls.comfort_setting_override = hds.COMFORT_SETTING_OVERRIDE_UNTIL_NEXT_SCHEDULE
    return s


def _preset_proto(
    cs_id: str, kind: int, heat: float, cool: float, mode: int = hds.HVAC_MODE_HEAT
) -> hds.ComfortSetting:
    cs = hds.ComfortSetting()
    cs.header.object_id = cs_id
    cs.header.system_id = "sys"
    cs.relationships.space_id = "s1"
    cs.attributes.type = kind  # type: ignore[assignment]
    cs.attributes.hvac_mode = mode
    cs.attributes.heating_temperature_setpoint_c = heat
    cs.attributes.cooling_temperature_setpoint_c = cool
    return cs


def _system(space: hds.Space, *, with_active: bool = True) -> hds.HomeDatastoreSystem:
    presets = [_preset_proto("cs-off", hds.COMFORT_SETTING_TYPE_STANDBY, 8.0, 40.0, 1)]
    if with_active:
        presets.append(_preset_proto("cs-active", hds.COMFORT_SETTING_TYPE_ACTIVE, 18.3, 24.4))
    return hds.HomeDatastoreSystem(spaces=[space], comfort_settings=presets)


def _service() -> tuple[HomeDatastoreService, list[hds.Space]]:
    service = HomeDatastoreService.__new__(HomeDatastoreService)
    service._stub = MagicMock()
    service._schedule_day_lock = asyncio.Lock()
    sent: list[hds.Space] = []

    async def update(request: hds.UpdateSpaceRequest) -> hds.Space:
        sent.append(request.space)
        return request.space

    service._stub.UpdateSpace = update
    return service, sent


def _client(system: hds.HomeDatastoreSystem, ttl: float = 0.0) -> tuple[QuiltClient, list]:
    client = QuiltClient("user@example.com", snapshot_ttl_s=ttl)
    service, sent = _service()
    fetches: list[int] = []

    async def get(_request: object) -> hds.HomeDatastoreSystem:
        fetches.append(1)
        return system

    service._stub.GetHomeDatastoreSystem = get
    connect(client, hds=service)
    client._system_id = "sys"
    return client, [sent, fetches]


def _active_preset() -> ComfortSetting:
    return ComfortSetting.from_proto(
        _preset_proto("cs-active", hds.COMFORT_SETTING_TYPE_ACTIVE, 18.0, 24.0)
    )


# ─── Turning a room on from Standby ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("mode", "target"),
    [(HVACMode.HEAT, 18.0), (HVACMode.COOL, 24.0), (HVACMode.AUTO, 24.0)],
)
async def test_turning_on_from_standby_uses_active_preset(mode: HVACMode, target: float) -> None:
    service, sent = _service()
    await service.update_space(
        Space.from_proto(_space_proto()), mode=mode, active_preset=_active_preset()
    )
    c = sent[-1].controls
    assert (c.heating_temperature_setpoint_c, c.cooling_temperature_setpoint_c) == (18.0, 24.0)
    assert c.temperature_setpoint_c == target
    # Linked to Active only when it has the new mode (it is a Heat preset here).
    assert c.comfort_setting_id_string == ("cs-active" if mode == HVACMode.HEAT else "")


@pytest.mark.parametrize("presets", [None, []])
async def test_turning_on_from_standby_without_preset_uses_defaults(
    presets: list[ComfortSetting] | None,
) -> None:
    service, sent = _service()
    await service.update_space(
        Space.from_proto(_space_proto()), mode=HVACMode.HEAT, presets=presets
    )
    c = sent[-1].controls
    # Off its Off preset even with no presets to choose from, or it would show Off.
    assert c.comfort_setting_id_string == ""
    assert c.heating_temperature_setpoint_c == DEFAULT_HEAT_SETPOINT_C
    assert c.cooling_temperature_setpoint_c == DEFAULT_COOL_SETPOINT_C
    assert c.temperature_setpoint_c == DEFAULT_HEAT_SETPOINT_C


async def test_turning_on_from_standby_keeps_given_setpoint() -> None:
    service, sent = _service()
    await service.update_space(
        Space.from_proto(_space_proto()),
        mode=HVACMode.HEAT,
        heat_setpoint_c=21.5,
        active_preset=_active_preset(),
    )
    c = sent[-1].controls
    assert (c.temperature_setpoint_c, c.cooling_temperature_setpoint_c) == (21.5, 24.0)


async def test_room_already_on_keeps_its_setpoints_and_preset() -> None:
    service, sent = _service()
    space = Space.from_proto(_space_proto(hds.HVAC_MODE_HEAT, 19.0, 25.0, "cs-mine"))
    await service.update_space(space, mode=HVACMode.COOL, active_preset=_active_preset())
    c = sent[-1].controls
    assert (c.heating_temperature_setpoint_c, c.cooling_temperature_setpoint_c) == (19.0, 25.0)
    assert c.comfort_setting_id_string == "cs-mine"


async def test_client_set_space_turns_on_with_rooms_active_preset() -> None:
    client, (sent, _) = _client(_system(_space_proto()))
    await client.set_space("s1", mode=HVACMode.HEAT)
    c = sent[-1].controls
    assert c.temperature_setpoint_c == pytest.approx(18.3)
    assert c.comfort_setting_id_string == "cs-active"


async def test_client_set_space_without_active_preset_uses_defaults() -> None:
    client, (sent, _) = _client(_system(_space_proto(), with_active=False))
    await client.set_space("s1", mode=HVACMode.COOL)
    assert sent[-1].controls.temperature_setpoint_c == DEFAULT_COOL_SETPOINT_C


# ─── The room's preset follows its mode (issue #51) ──────────────────────────


def _presets(active_mode: int = hds.HVAC_MODE_HEAT) -> list[ComfortSetting]:
    return [
        ComfortSetting.from_proto(p)
        for p in (
            _preset_proto("cs-off", hds.COMFORT_SETTING_TYPE_STANDBY, 8.0, 40.0, 1),
            _preset_proto("cs-active", hds.COMFORT_SETTING_TYPE_ACTIVE, 21.0, 23.0, active_mode),
            _preset_proto(
                "cs-away", hds.COMFORT_SETTING_TYPE_AWAY, 16.0, 24.0, hds.HVAC_MODE_AUTO
            ),
        )
    ]


@pytest.mark.parametrize(
    ("linked", "mode", "active_mode", "expected"),
    [
        # Heat -> Cool on a Heat preset: the room leaves it rather than cool "on Heat".
        ("cs-active", HVACMode.COOL, hds.HVAC_MODE_HEAT, ""),
        # The linked preset already has the mode: kept.
        ("cs-active", HVACMode.HEAT, hds.HVAC_MODE_HEAT, "cs-active"),
        ("cs-away", HVACMode.AUTO, hds.HVAC_MODE_HEAT, "cs-away"),
        # Off a preset with another mode: to Active when Active has the mode.
        ("cs-away", HVACMode.HEAT, hds.HVAC_MODE_HEAT, "cs-active"),
        ("", HVACMode.HEAT, hds.HVAC_MODE_HEAT, "cs-active"),
        ("", HVACMode.COOL, hds.HVAC_MODE_HEAT, ""),
        # A preset the room's list doesn't hold is left alone.
        ("cs-mine", HVACMode.COOL, hds.HVAC_MODE_HEAT, "cs-mine"),
    ],
)
async def test_mode_change_keeps_room_on_preset_with_that_mode(
    linked: str, mode: HVACMode, active_mode: int, expected: str
) -> None:
    service, sent = _service()
    space = Space.from_proto(_space_proto(hds.HVAC_MODE_HEAT, 20.0, 24.0, linked))
    await service.update_space(space, mode=mode, presets=_presets(active_mode))
    c = sent[-1].controls
    assert c.comfort_setting_id_string == expected
    assert (c.heating_temperature_setpoint_c, c.cooling_temperature_setpoint_c) == (20.0, 24.0)


@pytest.mark.parametrize(
    ("mode", "active_mode", "expected"),
    [
        (HVACMode.HEAT, hds.HVAC_MODE_HEAT, "cs-active"),
        # Active is a Fan preset: Heat must not show as Fan (or Off).
        (HVACMode.HEAT, hds.HVAC_MODE_FAN, ""),
        (HVACMode.COOL, hds.HVAC_MODE_COOL, "cs-active"),
    ],
)
async def test_turning_on_from_off_preset_follows_mode(
    mode: HVACMode, active_mode: int, expected: str
) -> None:
    """The reported case: a room turned off in the app is on its Off preset."""
    service, sent = _service()
    await service.update_space(
        Space.from_proto(_space_proto()), mode=mode, presets=_presets(active_mode)
    )
    c = sent[-1].controls
    assert c.comfort_setting_id_string == expected
    assert (c.heating_temperature_setpoint_c, c.cooling_temperature_setpoint_c) == (21.0, 23.0)


async def test_setpoint_only_change_keeps_preset() -> None:
    service, sent = _service()
    space = Space.from_proto(_space_proto(hds.HVAC_MODE_COOL, 20.0, 24.0, "cs-active"))
    await service.update_space(space, cool_setpoint_c=23.0, presets=_presets())
    assert sent[-1].controls.comfort_setting_id_string == "cs-active"


async def test_client_set_space_mode_change_on_running_room_checks_presets() -> None:
    """A room that is already on is looked up too, so Heat -> Cool leaves the Heat preset."""
    space = _space_proto(hds.HVAC_MODE_HEAT, 20.0, 24.0, "cs-active")
    client, (sent, fetches) = _client(_system(space))
    await client.set_space(Space.from_proto(space), mode=HVACMode.COOL)
    assert fetches
    assert sent[-1].controls.comfort_setting_id_string == ""


# ─── Standby, presets and DRY ────────────────────────────────────────────────


async def test_setpoint_edit_in_standby_keeps_preset() -> None:
    """Only an explicit STANDBY request clears the room's comfort setting (e.g. Away)."""
    service, sent = _service()
    space = Space.from_proto(_space_proto(hds.HVAC_MODE_STANDBY, 17.0, 25.0, "cs-away"))
    await service.update_space(space, heat_setpoint_c=16.0)
    c = sent[-1].controls
    assert c.comfort_setting_id_string == "cs-away"
    assert c.comfort_setting_override == hds.COMFORT_SETTING_OVERRIDE_UNTIL_NEXT_SCHEDULE


async def test_explicit_standby_still_clears_preset() -> None:
    service, sent = _service()
    space = Space.from_proto(_space_proto(hds.HVAC_MODE_HEAT, 20.0, 24.0, "cs-away"))
    await service.update_space(space, mode=HVACMode.STANDBY)
    assert sent[-1].controls.comfort_setting_id_string == ""
    assert sent[-1].controls.comfort_setting_override == hds.COMFORT_SETTING_OVERRIDE_NONE


@pytest.mark.parametrize("kwargs", [{"heat_setpoint_c": 22.0}, {"cool_setpoint_c": 22.0}])
async def test_setpoint_in_dry_mode_is_refused(kwargs: dict[str, float]) -> None:
    service, sent = _service()
    space = Space.from_proto(_space_proto(hds.HVAC_MODE_DRY, 20.0, 24.0, "cs"))
    with pytest.raises(ValueError, match="Dry mode has no setpoint"):
        await service.update_space(space, **kwargs)
    with pytest.raises(ValueError, match="Dry mode has no setpoint"):
        await service.update_space(
            Space.from_proto(_space_proto(hds.HVAC_MODE_HEAT, 20.0, 24.0)),
            mode=HVACMode.DRY,
            **kwargs,
        )
    assert sent == []


# ─── Snapshot cache ──────────────────────────────────────────────────────────


async def test_second_write_by_id_sees_the_first() -> None:
    """With caching on, a write must not be undone by the next one resolving a stale room."""
    system = _system(_space_proto(hds.HVAC_MODE_HEAT, 20.0, 25.0, "cs"))
    client, (sent, fetches) = _client(system, ttl=300)

    async def update(request: hds.UpdateSpaceRequest) -> hds.Space:
        sent.append(request.space)
        system.spaces[0].controls.MergeFrom(request.space.controls)
        return request.space

    client._connected().hds._stub.UpdateSpace = update
    await client.set_space("s1", mode=HVACMode.COOL)
    await client.set_space("s1", cool_setpoint_c=23.0)
    assert sent[1].controls.hvac_mode == hds.HVAC_MODE_COOL
    assert len(fetches) == 2


async def test_invalidate_during_fetch_is_not_undone() -> None:
    client = QuiltClient("user@example.com", snapshot_ttl_s=300)
    client._system_id = "sys"
    release = asyncio.Event()
    fetches: list[int] = []

    async def get_system(_system_id: str) -> SystemSnapshot:
        fetches.append(1)
        await release.wait()
        return SystemSnapshot.from_proto(_system(_space_proto()))

    connect(client, hds=MagicMock(get_system=get_system))
    first = asyncio.create_task(client.get_snapshot())
    await asyncio.sleep(0)
    client.invalidate_snapshot()
    release.set()
    await first
    await client.get_snapshot()
    assert len(fetches) == 2


async def test_turning_on_a_room_in_another_home_uses_that_homes_presets() -> None:
    other = _system(_space_proto())
    other.spaces[0].header.system_id = "other-home"
    client, (sent, _) = _client(_system(_space_proto(), with_active=False))
    asked: list[str | None] = []
    real_get = client.get_snapshot

    async def get_snapshot(system_id: str | None = None) -> SystemSnapshot:
        asked.append(system_id)
        if system_id == "other-home":
            return SystemSnapshot.from_proto(other)
        return await real_get(system_id)

    client.get_snapshot = get_snapshot  # type: ignore[method-assign]
    room = Space.from_proto(other.spaces[0])
    await client.set_space(room, mode=HVACMode.HEAT)
    assert asked == ["other-home"]
    assert sent[-1].controls.comfort_setting_id_string == "cs-active"
    assert sent[-1].controls.temperature_setpoint_c == pytest.approx(18.3)
