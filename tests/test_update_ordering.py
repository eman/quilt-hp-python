"""Older data must not replace newer."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
import time_machine

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.client import QuiltClient
from quilt_hp.models.controller import Controller
from quilt_hp.models.enums import ComfortSettingType, WifiConnectionState
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.qsm import QuiltSmartModule
from quilt_hp.models.schedule import ScheduleDay
from quilt_hp.models.sensor import RemoteSensor
from quilt_hp.models.software_update import SoftwareUpdateInfo
from quilt_hp.models.space import Space
from quilt_hp.models.system import _SNAPSHOT_LISTS, SystemSnapshot
from quilt_hp.services.hds import _now_ts
from tests.client_harness import connect

if TYPE_CHECKING:
    from collections.abc import Callable


T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
DAY = timedelta(days=1)
LATER = T0 + timedelta(milliseconds=400)  # same second: whole seconds can't order these


def _linked(p: hds.HomeDatastoreSystem) -> tuple[Any, ...]:
    """The lists of objects whose links to others are merged by date."""
    return (
        p.spaces,
        p.indoor_units,
        p.outdoor_units,
        p.controllers,
        p.quilt_smart_modules,
        p.remote_sensors,
        p.controller_remote_sensors,
    )


def _date_blocks(p: hds.HomeDatastoreSystem, at: datetime) -> None:
    """Give each part of the configuration its own date, whatever their header says."""
    space, idu, dial, qsm = (
        p.spaces[0],
        p.indoor_units[0],
        p.controllers[0],
        p.quilt_smart_modules[0],
    )
    for block in (
        space.controls,
        space.settings,
        idu.controls,
        idu.settings,
        dial.controls,
        dial.settings,
        qsm.controls,
        p.remote_sensors[0].controls,
        p.controller_remote_sensors[0].controls,
        *(kind[0].relationships for kind in _linked(p)),
        p.comfort_settings[0].attributes,
        p.schedule_days[0].attributes,
        p.schedule_weeks[0].days[0],
        p.locations[0].attributes,
        p.locations[0].controls,
        p.software_update_infos[0].attributes,
    ):
        block.updated_ts.FromDatetime(at)


def _system(n: int, config_at: datetime, report_at: datetime) -> hds.HomeDatastoreSystem:
    """A system whose every value is derived from ``n``."""
    p = hds.HomeDatastoreSystem()
    for kind in (
        p.spaces,
        p.indoor_units,
        p.outdoor_units,
        p.controllers,
        p.quilt_smart_modules,
        p.remote_sensors,
        p.controller_remote_sensors,
        p.comfort_settings,
        p.schedule_days,
        p.schedule_weeks,
        p.locations,
        p.software_update_infos,
    ):
        kind.add().header.object_id = "x"
        kind[0].header.updated_ts.FromDatetime(config_at)
    for msg in (
        p.spaces[0].state,
        p.spaces[0].occupancy,
        p.indoor_units[0].state,
        p.outdoor_units[0].state,
        p.outdoor_units[0].performance_data,
        p.controllers[0].state,
        p.quilt_smart_modules[0].state,
        p.remote_sensors[0].state,
        p.controller_remote_sensors[0].state,
        p.controllers[0].hosted_wifi_state,
        p.controllers[0].ap_wifi_state,
        p.controllers[0].p2p_wifi_state,
        p.controllers[0].local_comms_health,
        p.quilt_smart_modules[0].hosted_wifi_state,
        p.quilt_smart_modules[0].ap_wifi_state,
        p.quilt_smart_modules[0].p2p_wifi_state,
        p.quilt_smart_modules[0].local_comms_health,
    ):
        msg.updated_ts.FromDatetime(report_at)
    space, idu, dial = p.spaces[0], p.indoor_units[0], p.controllers[0]
    space.settings.name = f"Room {n}"
    space.controls.hvac_mode = n  # type: ignore[assignment]
    space.controls.heating_temperature_setpoint_c = n
    space.state.ambient_temperature_c = n
    space.occupancy.occupancy_state = n  # type: ignore[assignment]
    idu.settings.name = f"Unit {n}"
    idu.controls.led_color_code = n
    idu.state.ambient_temperature_c = n
    p.outdoor_units[0].state.hvac_state = n  # type: ignore[assignment]
    p.outdoor_units[0].performance_data.compressor_frequency_hz = n
    dial.settings.name = f"Dial {n}"
    dial.controls.remote_sensor_control_mode = n  # type: ignore[assignment]
    dial.state.calculated_ambient_temperature_c = n
    p.quilt_smart_modules[0].controls.led_color_code = n
    p.quilt_smart_modules[0].state.als_illuminance_raw = n
    for sensor in (p.remote_sensors[0], p.controller_remote_sensors[0]):
        sensor.controls.control_mode = n  # type: ignore[assignment]
    space.relationships.parent_space_id = f"floor {n}"
    idu.relationships.space_id = p.outdoor_units[0].relationships.space_id = f"room {n}"
    idu.relationships.outdoor_unit_id = f"outdoor {n}"
    idu.relationships.hardware_id = f"hardware {n}"
    idu.relationships.quilt_smart_module_id = f"module {n}"
    dial.relationships.space_id = f"room {n}"
    p.quilt_smart_modules[0].relationships.software_update_info_id = f"update {n}"
    p.remote_sensors[0].relationships.indoor_unit_id = f"unit {n}"
    p.controller_remote_sensors[0].relationships.controller_id = f"dial {n}"
    p.remote_sensors[0].state.ambient_temperature_c = n
    p.controller_remote_sensors[0].state.ambient_temperature_c = n
    for device in (dial, p.quilt_smart_modules[0]):
        for wifi in (device.hosted_wifi_state, device.ap_wifi_state, device.p2p_wifi_state):
            wifi.ssid = wifi.bssid = f"net {n}"
        device.local_comms_health.visible_devices_count = n
    p.comfort_settings[0].attributes.name = f"Preset {n}"
    p.schedule_days[0].attributes.name = f"Day {n}"
    p.schedule_weeks[0].days.add(weekday=n)  # type: ignore[arg-type]
    p.locations[0].attributes.name = f"Home {n}"
    p.locations[0].attributes.tz_identifier = f"Zone/{n}"
    p.software_update_infos[0].attributes.target_version = f"v{n}"
    _date_blocks(p, config_at)
    return p


def _snapshot(n: int, config_at: datetime, report_at: datetime) -> SystemSnapshot:
    return SystemSnapshot.from_proto(_system(n, config_at, report_at))


CONFIG: dict[str, Callable[[SystemSnapshot], Any]] = {
    "room name": lambda s: s.spaces[0].name[-1],
    "mode": lambda s: s.spaces[0].controls.hvac_mode,
    "setpoint": lambda s: s.spaces[0].controls.heating_setpoint_c,
    "unit name": lambda s: s.indoor_units[0].settings.name[-1],
    "led": lambda s: s.indoor_units[0].controls.led_color_code,
    "dial name": lambda s: s.controllers[0].name[-1],
    "dial mode": lambda s: s.controllers[0].remote_sensor_mode,
    "comfort setting name": lambda s: s.comfort_settings[0].name[-1],
    "day name": lambda s: s.schedule_days[0].name[-1],
    "week name": lambda s: s.schedule_weeks[0].days[0].weekday,
    "timezone name": lambda s: s.timezone[-1],  # type: ignore[index]
    "home name": lambda s: s.locations[0].name[-1],
    "update name": lambda s: s.software_update_infos[0].target_version[-1],
    "module led": lambda s: s.quilt_smart_modules[0].led_color_code,
    "sensor mode": lambda s: s.remote_sensors[0].control_mode,
    "dial sensor mode": lambda s: s.controller_remote_sensors[0].control_mode,
    "room's floor": lambda s: s.spaces[0].parent_space_id[-1],  # type: ignore[index]
    "unit's room": lambda s: s.indoor_units[0].space_id[-1],
    "unit's outdoor unit": lambda s: s.indoor_units[0].outdoor_unit_id[-1],  # type: ignore[index]
    "unit's hardware": lambda s: s.indoor_units[0].hardware_id[-1],  # type: ignore[index]
    "unit's module": lambda s: s.indoor_units[0].qsm_id[-1],  # type: ignore[index]
    "outdoor unit's room": lambda s: s.outdoor_units[0].space_id[-1],
    "dial's room": lambda s: s.controllers[0].space_id[-1],
    "module's update": lambda s: s.quilt_smart_modules[0].software_update_info_id[-1],  # type: ignore[index]
    "sensor's unit": lambda s: s.remote_sensors[0].indoor_unit_id[-1],
    "dial sensor's dial": lambda s: s.controller_remote_sensors[0].controller_id[-1],
}
# Objects that are sent whole: the last to arrive wins, and a fetch replaces them.
WHOLE = {
    name: CONFIG[name]
    for name in (
        "comfort setting name",
        "day name",
        "week name",
        "timezone name",
        "home name",
        "update name",
    )
}
DATED = {name: get for name, get in CONFIG.items() if name not in WHOLE}
REPORTS: dict[str, Callable[[SystemSnapshot], Any]] = {
    "room temp": lambda s: s.spaces[0].state.ambient_temperature_c,
    "occupancy": lambda s: s.spaces[0].occupancy_state,
    "unit temp": lambda s: s.indoor_units[0].state.ambient_temperature_c,
    "outdoor state": lambda s: s.outdoor_units[0].hvac_state,
    "compressor": lambda s: s.outdoor_units[0].performance_data.compressor_frequency_hz,  # type: ignore[union-attr]
    "dial temp": lambda s: s.controllers[0].ambient_temperature_c,
    "light": lambda s: s.quilt_smart_modules[0].sensors.als_illuminance_raw,  # type: ignore[union-attr]
    "dial ssid": lambda s: s.controllers[0].wifi_ssid[-1],  # type: ignore[index]
    "dial bssid": lambda s: s.controllers[0].wifi_bssid[-1],  # type: ignore[index]
    "dial wifi": lambda s: s.controllers[0].hosted_wifi.ssid[-1],  # type: ignore[union-attr,index]
    "dial ap": lambda s: s.controllers[0].ap_wifi.ssid[-1],  # type: ignore[union-attr,index]
    "dial mesh": lambda s: s.controllers[0].local_comms_visible_devices,
    "module wifi": lambda s: s.quilt_smart_modules[0].hosted_wifi.ssid[-1],  # type: ignore[union-attr,index]
    "module p2p": lambda s: s.quilt_smart_modules[0].p2p_wifi.ssid[-1],  # type: ignore[union-attr,index]
    "module mesh": lambda s: s.quilt_smart_modules[0].local_comms_visible_devices,
    "sensor temp": lambda s: s.remote_sensors[0].ambient_temperature_c,
    "dial sensor temp": lambda s: s.controller_remote_sensors[0].ambient_temperature_c,
}


def _values(s: SystemSnapshot, fields: dict[str, Callable[[SystemSnapshot], Any]]) -> set[int]:
    return {int(get(s)) for get in fields.values()}


def _apply_all(target: SystemSnapshot, source: SystemSnapshot) -> None:
    target.apply_space(source.spaces[0])
    target.apply_indoor_unit(source.indoor_units[0])
    target.apply_outdoor_unit(source.outdoor_units[0])
    target.apply_controller(source.controllers[0])
    target.apply_qsm(source.quilt_smart_modules[0])
    target.apply_remote_sensor(source.remote_sensors[0])
    target.apply_controller_remote_sensor(source.controller_remote_sensors[0])
    target.apply_software_update_info(source.software_update_infos[0])
    target.apply_comfort_setting(source.comfort_settings[0])
    target.apply_schedule_day(source.schedule_days[0])
    target.apply_schedule_week(source.schedule_weeks[0])
    target.apply_location(source.locations[0])


async def _refetch(
    current: SystemSnapshot,
    reply: SystemSnapshot,
    during: Callable[[], object] = lambda: None,
) -> SystemSnapshot:
    """Fetch ``current``, then ``reply``; ``during`` runs while the second fetch is in flight."""
    client = QuiltClient("user@example.com")
    client._system_id = "sys-1"
    service = AsyncMock()
    connect(client, hds=service)
    service.get_system.return_value = current
    live = await client.get_snapshot()

    async def answer(_system_id: str) -> SystemSnapshot:
        during()
        return reply

    service.get_system.side_effect = answer
    fresh = await client.get_snapshot()
    assert live is current
    return fresh


async def test_updates_during_a_fetch_are_kept() -> None:
    current = _snapshot(1, T0, T0)
    update = _snapshot(2, LATER, LATER)
    fresh = await _refetch(
        current, _snapshot(1, T0, T0), during=lambda: _apply_all(current, update)
    )
    assert _values(fresh, DATED | REPORTS) == {2}
    assert _values(fresh, WHOLE) == {1}


async def test_update_during_a_fetch_loses_to_a_later_fetched_version() -> None:
    current = _snapshot(1, T0, T0)
    update = _snapshot(2, LATER, LATER)
    reply = _snapshot(1, LATER + timedelta(seconds=5), LATER + timedelta(seconds=5))
    fresh = await _refetch(current, reply, during=lambda: _apply_all(current, update))
    assert _values(fresh, CONFIG | REPORTS) == {1}


async def test_fetch_replaces_configuration_from_before_it_began() -> None:
    """So a copy with a wrong date can't last. Device reports still go by their dates."""
    current = _snapshot(1, T0, T0)
    _apply_all(current, _snapshot(2, LATER, LATER))
    fresh = await _refetch(current, _snapshot(1, T0, T0))
    assert _values(fresh, CONFIG) == {1}
    assert _values(fresh, REPORTS) == {2}


async def test_only_the_blocks_changed_during_a_fetch_are_kept() -> None:
    current = _snapshot(1, LATER, T0)
    diff = hds.Space(header=hds.EntityMetadata(object_id="x"))
    diff.controls.CopyFrom(_system(2, LATER, T0).spaces[0].controls)
    fresh = await _refetch(
        current,
        _snapshot(3, T0, T0),
        during=lambda: current.apply_space(Space.from_proto(diff)),
    )
    assert fresh.spaces[0].controls.heating_setpoint_c == 2
    assert fresh.spaces[0].name == "Room 3"


async def test_an_ignored_update_does_not_protect_the_held_copy() -> None:
    current = _snapshot(1, LATER, T0)
    late = _snapshot(1, T0 - timedelta(hours=1), T0)
    fresh = await _refetch(current, _snapshot(2, T0, T0), during=lambda: _apply_all(current, late))
    assert _values(fresh, DATED) == {2}


async def test_an_earlier_fetch_that_ends_last_does_not_undo_a_later_one() -> None:
    client = QuiltClient("user@example.com")
    client._system_id = "sys-1"
    service = AsyncMock()
    connect(client, hds=service)
    release = asyncio.Event()

    async def slow(_system_id: str) -> SystemSnapshot:
        await release.wait()
        return _snapshot(1, T0, T0)

    service.get_system.side_effect = slow
    first = asyncio.create_task(client.get_snapshot())
    await asyncio.sleep(0)
    service.get_system.side_effect = None
    service.get_system.return_value = _snapshot(2, LATER, LATER)
    second = await client.get_snapshot()
    release.set()
    assert _values(await first, DATED | REPORTS) == {2}
    assert _values(second, CONFIG | REPORTS) == {2}


async def test_changes_kept_by_one_fetch_are_kept_by_an_overlapping_one() -> None:
    """A second fetch, begun before the change, must not undo it once only the first is held."""
    held = _snapshot(1, T0, T0)
    first, second = _snapshot(1, T0, T0), _snapshot(1, T0, T0)
    held._fetch_started = time.monotonic()
    first._fetch_started = time.monotonic()
    second._fetch_started = time.monotonic()
    _apply_all(held, _snapshot(2, LATER, LATER))
    first.keep_newer_reports(held)
    second.keep_newer_reports(first)
    assert _values(second, DATED | REPORTS) == {2}


def test_snapshots_from_elsewhere_are_compared_by_date() -> None:
    fresh = _snapshot(1, T0, T0)
    fresh.keep_newer_reports(_snapshot(2, LATER, LATER))
    assert _values(fresh, DATED | REPORTS) == {2}
    assert _values(fresh, WHOLE) == {1}


async def test_newer_refetch_wins() -> None:
    fresh = await _refetch(_snapshot(1, T0, T0), _snapshot(2, LATER, T0 + timedelta(seconds=5)))
    assert _values(fresh, CONFIG | REPORTS) == {2}


def test_late_stream_update_is_ignored() -> None:
    current = _snapshot(2, LATER, LATER)
    _apply_all(current, _snapshot(1, T0, T0))
    assert _values(current, DATED | REPORTS) == {2}
    assert _values(current, WHOLE) == {1}


async def test_a_fast_client_clock_cannot_pin_a_setpoint() -> None:
    old, new = _system(1, T0, T0), _system(2, LATER, T0)
    old.spaces[0].controls.updated_ts.FromDatetime(T0 + timedelta(hours=1))  # written by a
    new.spaces[0].controls.updated_ts.FromDatetime(LATER)  # phone an hour ahead
    fresh = await _refetch(SystemSnapshot.from_proto(old), SystemSnapshot.from_proto(new))
    assert fresh.spaces[0].controls.heating_setpoint_c == 2


def test_settings_update_does_not_block_an_earlier_controls_update() -> None:
    current = _snapshot(1, T0, T0)

    def partial(at: datetime) -> hds.Space:
        diff = hds.Space(header=hds.EntityMetadata(object_id="x"))
        diff.header.updated_ts.FromDatetime(at)
        return diff

    rename = partial(T0 + timedelta(seconds=2))
    rename.settings.name = "Renamed"
    rename.settings.updated_ts.FromDatetime(T0 + timedelta(seconds=2))
    current.apply_space(Space.from_proto(rename))
    change = partial(T0 + timedelta(seconds=1))
    change.settings.name = "Room 1"
    change.settings.updated_ts.FromDatetime(T0)
    change.controls.updated_ts.FromDatetime(T0 + timedelta(seconds=1))
    change.controls.hvac_mode = hds.HVAC_MODE_HEAT
    change.controls.heating_temperature_setpoint_c = 23
    merged = current.apply_space(Space.from_proto(change))
    assert merged.controls.heating_setpoint_c == 23
    assert merged.name == "Renamed"


async def test_telemetry_update_does_not_date_the_settings() -> None:
    """A state-only diff repeats the header, but says nothing about the controls."""
    current = _snapshot(1, T0, T0)
    diff = hds.Space(header=hds.EntityMetadata(object_id="x"))
    diff.header.updated_ts.FromDatetime(LATER)
    diff.state.ambient_temperature_c = 1
    current.apply_space(Space.from_proto(diff))
    assert current.spaces[0].controls_written_at == T0


def _own_dates(n: int, header_at: datetime, at: datetime) -> SystemSnapshot:
    """Configuration changed at ``at``, under a header dated ``header_at``."""
    p = _system(n, header_at, T0)
    _date_blocks(p, at)
    return SystemSnapshot.from_proto(p)


HEADERS = (T0 - timedelta(days=365), T0 - timedelta(hours=1), T0, T0 + timedelta(days=1))


@pytest.mark.parametrize("header_at", HEADERS)
async def test_header_date_does_not_order_updates(header_at: datetime) -> None:
    """Returning from Away can bring back an old header date; other writes advance it."""
    newer = _own_dates(2, header_at, T0 + timedelta(hours=6))
    assert _values(await _refetch(_own_dates(1, T0, T0), newer), DATED) == {2}
    streamed = _own_dates(1, T0, T0)
    _apply_all(streamed, newer)
    assert _values(streamed, DATED) == {2}
    _apply_all(streamed, _own_dates(1, T0, T0))  # a late push
    assert _values(streamed, DATED) == {2}


@pytest.mark.parametrize("header_at", HEADERS)
async def test_header_date_does_not_order_a_fetch_overlapping_an_update(
    header_at: datetime,
) -> None:
    current, away = _own_dates(1, T0, T0), _own_dates(1, T0, T0)
    newer = _own_dates(2, header_at, T0 + timedelta(hours=6))
    fresh = await _refetch(current, away, during=lambda: _apply_all(current, newer))
    assert _values(fresh, DATED) == {2}


def test_equally_dated_update_wins() -> None:
    streamed = _own_dates(1, T0, T0)
    _apply_all(streamed, _own_dates(2, T0, T0))
    assert _values(streamed, CONFIG) == {2}


async def test_date_in_the_future_does_not_outrank_later_changes() -> None:
    ahead = datetime.now(UTC) + timedelta(hours=1)
    streamed = _own_dates(1, T0, ahead)
    _apply_all(streamed, _own_dates(2, T0, datetime.now(UTC) + timedelta(minutes=1)))
    assert _values(streamed, CONFIG) == {2}


async def test_fetch_corrects_a_wrong_date_after_it_has_passed() -> None:
    """A clock an hour fast dated the held copy; a real change was missed; the hour is over."""
    held = _own_dates(1, T0 - timedelta(days=365), T0 + timedelta(hours=1))
    changed = _own_dates(2, T0 + timedelta(minutes=30), T0 + timedelta(minutes=30))
    assert _values(await _refetch(held, changed), CONFIG) == {2}


def test_module_led_can_be_set_to_zero() -> None:
    snapshot = _snapshot(1, T0, T0)
    off = hds.QuiltSmartModule(header=hds.EntityMetadata(object_id="x"))
    off.controls.SetInParent()  # no dates at all
    assert snapshot.apply_qsm(QuiltSmartModule.from_proto(off)).led_color_code == 0


def test_dial_update_without_wifi_keeps_the_whole_link() -> None:
    snapshot = _snapshot(1, T0, T0)
    bare = Controller.from_proto(hds.Controller(header=hds.EntityMetadata(object_id="x")))
    merged = snapshot.apply_controller(bare)
    assert (merged.wifi_ssid, merged.wifi_bssid) == ("net 1", "net 1")


def test_undated_wifi_disconnect_is_not_taken_for_an_absent_link() -> None:
    snapshot = _snapshot(1, T0, T0)
    proto = hds.Controller(header=hds.EntityMetadata(object_id="x"))
    proto.hosted_wifi_state.wifi_state = WifiConnectionState.DISCONNECTED  # type: ignore[assignment]
    merged = snapshot.apply_controller(Controller.from_proto(proto))
    assert merged.hosted_wifi is not None
    assert not merged.hosted_wifi.connected
    assert merged.wifi_ssid is None


def test_a_wrong_date_is_not_believed_once_it_has_passed() -> None:
    """A clock an hour fast dates a change 13:00; it arrives at 12:00, a real one at 13:05."""
    wrong = _own_dates(1, T0, T0 + timedelta(hours=1))
    real = _own_dates(2, T0, T0 + timedelta(minutes=30))
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(2, T0 - timedelta(hours=1), T0)
        _apply_all(current, wrong)
        assert _values(current, DATED) == {1}
        clock.move_to(T0 + timedelta(minutes=65))
        _apply_all(current, real)
        assert _values(current, DATED) == {2}
        _apply_all(current, wrong)  # a late push
        assert _values(current, DATED) == {2}


def test_every_future_date_is_remembered() -> None:
    """Changes dated 13:00 and 14:00 arrive at 12:00 and 12:01; the first comes again at 13:05."""
    first = _own_dates(1, T0, T0 + timedelta(hours=1))
    second = _own_dates(2, T0, T0 + timedelta(hours=2))
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(2, T0 - timedelta(hours=1), T0)
        _apply_all(current, first)
        clock.move_to(T0 + timedelta(minutes=1))
        _apply_all(current, second)
        clock.move_to(T0 + timedelta(minutes=65))
        fresh = _own_dates(2, T0, T0 + timedelta(hours=2))
        fresh.keep_newer_reports(current)
        for snapshot in (current, fresh):
            _apply_all(snapshot, first)
            assert _values(snapshot, DATED) == {2}


def test_remembered_future_dates_are_limited() -> None:
    current = _snapshot(1, T0, T0)
    for minute in range(100):
        ahead = datetime.now(UTC) + timedelta(hours=1, minutes=minute)
        current.apply_space(_own_dates(1, T0, ahead).spaces[0])
    assert max(len(dates) for dates in current._received.values()) == 16


def test_the_date_in_use_is_remembered_beyond_the_limit() -> None:
    """Or a device that stops reporting would look online until that date."""
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(2, T0 - DAY, T0 - DAY)
        _apply_all(current, _snapshot(1, T0, T0 + DAY))
        for second in range(1, 41):  # its clock was set back, but is still an hour fast
            clock.move_to(T0 + timedelta(seconds=second))
            _apply_all(current, _snapshot(2, T0, T0 + timedelta(hours=1, seconds=second)))
        fresh = _snapshot(1, T0, T0 + DAY)
        fresh.keep_newer_reports(current)
        assert max(len(dates) for dates in current._received.values()) == 16
        clock.move_to(T0 + timedelta(minutes=12))
        for snapshot in (current, fresh):
            assert _values(snapshot, REPORTS) == {1}
            assert not snapshot.indoor_units[0].is_online
            assert not snapshot.controllers[0].is_online


def test_a_held_future_date_does_not_block_a_correctly_dated_update() -> None:
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(2, T0 - timedelta(hours=1), T0)
        _apply_all(current, _own_dates(1, T0, T0 + timedelta(hours=1)))
        clock.move_to(T0 + timedelta(seconds=60))
        _apply_all(current, _own_dates(2, T0, T0 + timedelta(seconds=59)))
        assert _values(current, CONFIG) == {2}


def test_a_change_made_during_a_fetch_beats_a_fetched_future_date() -> None:
    with time_machine.travel(T0 + timedelta(seconds=5), tick=False):
        started = time.monotonic() - 5  # at T0; time_machine leaves this clock alone
        fetched = _own_dates(1, T0, T0 + timedelta(hours=1))
        fetched._mark_fetched(started)
        _apply_all(fetched, _own_dates(2, T0, T0 + timedelta(seconds=3)))
        assert _values(fetched, CONFIG) == {2}


async def test_a_fetch_is_compared_by_date_with_a_snapshot_of_unknown_age() -> None:
    fresh = _snapshot(1, T0, T0)
    fresh._mark_fetched(time.monotonic())
    fresh.keep_newer_reports(_snapshot(2, LATER, LATER))
    assert _values(fresh, DATED | REPORTS) == {2}


async def test_a_wrong_date_is_remembered_across_fetches() -> None:
    wrong = _own_dates(1, T0, T0 + timedelta(hours=1))
    with time_machine.travel(T0, tick=False) as clock:
        current = await _refetch(_own_dates(1, T0, T0 + timedelta(hours=1)), wrong)
        clock.move_to(T0 + timedelta(minutes=65))
        reply = _own_dates(1, T0, T0 + timedelta(hours=1))
        fresh = await _refetch(current, reply)
        _apply_all(fresh, _own_dates(2, T0, T0 + timedelta(minutes=30)))
        assert _values(fresh, CONFIG) == {2}


def test_a_finished_software_update_clears_the_pending_one() -> None:
    """The idle record is empty and undated, under the header date it was created with."""
    snapshot = _snapshot(1, T0, T0)
    idle = hds.SoftwareUpdateInfo(header=hds.EntityMetadata(object_id="x"))
    idle.header.updated_ts.FromDatetime(T0 - timedelta(days=365))
    snapshot.apply_software_update_info(SoftwareUpdateInfo.from_proto(idle))
    assert snapshot.software_update_infos[0].target_version == ""


def _schedule_day(name: str, *events: tuple[int, datetime]) -> hds.ScheduleDay:
    p = hds.ScheduleDay(header=hds.EntityMetadata(object_id="x"))
    p.attributes.name = name
    for start_s, at in events:
        p.events.add(start_s=start_s).updated_ts.FromDatetime(at)
    return p


def test_deleting_the_latest_schedule_event_is_applied() -> None:
    snapshot = _snapshot(1, T0, T0)
    both = _schedule_day("Day", (60, T0), (120, LATER))
    snapshot.apply_schedule_day(ScheduleDay.from_proto(both))
    snapshot.apply_schedule_day(ScheduleDay.from_proto(_schedule_day("Day", (60, T0))))
    assert [e.start_s for e in snapshot.schedule_days[0].events] == [60]


def test_undated_schedule_rename_is_applied() -> None:
    """The library sends no date with a name."""
    snapshot = _snapshot(1, T0, T0)
    snapshot.apply_schedule_day(ScheduleDay.from_proto(_schedule_day("New", (60, T0 - DAY))))
    assert snapshot.schedule_days[0].name == "New"


async def test_report_dated_in_the_future_does_not_block_later_ones() -> None:
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(3, T0 - DAY, T0 - DAY)
        _apply_all(current, _snapshot(1, T0, T0 + DAY))
        assert _values(current, REPORTS) == {1}
        clock.move_to(T0 + timedelta(minutes=5))
        later = T0 + timedelta(minutes=5)
        assert _values(await _refetch(current, _snapshot(2, T0, later)), REPORTS) == {2}
        _apply_all(current, _snapshot(2, T0, later))
        assert _values(current, REPORTS) == {2}
        clock.move_to(T0 + 2 * DAY)
        _apply_all(current, _snapshot(1, T0, T0 + DAY))  # a late push, its date now past
        assert _values(current, REPORTS) == {2}


@pytest.mark.parametrize("fetched_is_newer", [True, False])
@pytest.mark.parametrize("held_began", [None, -1, 1])
def test_reports_from_a_fast_clock_that_cross_go_by_their_dates(
    held_began: int | None, fetched_is_newer: bool
) -> None:
    """One is fetched while the other arrives, so when we got them doesn't tell their order."""
    ahead = T0 + timedelta(hours=1)
    newer, older = _snapshot(2, T0, ahead + timedelta(seconds=4)), _snapshot(1, T0, ahead)
    fetched, other = (newer, older) if fetched_is_newer else (older, newer)
    with time_machine.travel(T0 + timedelta(seconds=3), tick=False) as clock:
        started = time.monotonic() - 3  # at T0; time_machine leaves this clock alone
        if held_began is None:  # streamed
            held = _snapshot(1, T0 - DAY, T0 - DAY)
            held._mark_fetched(started - 60)
            _apply_all(held, other)
        else:
            held = other
            held._mark_fetched(started + held_began)
        clock.move_to(T0 + timedelta(seconds=5))
        fetched._mark_fetched(started - 2)
        fetched.keep_newer_reports(held)
        assert _values(fetched, REPORTS) == {2}
        clock.move_to(T0 + timedelta(seconds=6))
        _apply_all(fetched, _snapshot(2, T0, ahead + timedelta(seconds=4)))  # pushed as well
        assert _values(fetched, REPORTS) == {2}


def test_a_fast_clock_that_is_set_back_does_not_block_reports_for_long() -> None:
    """From a day fast to an hour fast, so both dates still lie in the future."""
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(1, T0 - DAY, T0 - DAY)
        _apply_all(current, _snapshot(1, T0, T0 + DAY))
        clock.move_to(T0 + timedelta(seconds=61))
        _apply_all(current, _snapshot(2, T0, T0 + timedelta(hours=1, seconds=61)))
        assert _values(current, REPORTS) == {2}


def test_a_corrected_clock_does_not_block_reports() -> None:
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(1, T0 - DAY, T0 - DAY)
        _apply_all(current, _snapshot(1, T0, T0 + DAY))
        clock.move_to(T0 + timedelta(seconds=5))
        _apply_all(current, _snapshot(2, T0, T0 + timedelta(seconds=4)))
        assert _values(current, REPORTS) == {2}


def test_a_report_made_during_a_fetch_keeps_its_date() -> None:
    """It may be right, so it isn't taken back to when the fetch began."""
    with time_machine.travel(T0 + timedelta(seconds=5), tick=False):
        started = time.monotonic() - 5  # at T0; time_machine leaves this clock alone
        held = _snapshot(1, T0 - DAY, T0 - DAY)
        held._mark_fetched(started - 60)
        _apply_all(held, _snapshot(1, T0 - DAY, T0 + timedelta(seconds=3)))
        fetched = _snapshot(2, T0 - DAY, T0 + timedelta(seconds=4))
        fetched._mark_fetched(started)
        fetched.keep_newer_reports(held)
        assert _values(fetched, REPORTS) == {2}
        _apply_all(fetched, _snapshot(1, T0 - DAY, T0 + timedelta(seconds=3)))  # a late push
        assert _values(fetched, REPORTS) == {2}


async def test_device_with_a_fast_clock_goes_offline_when_it_stops_reporting() -> None:
    def online(s: SystemSnapshot) -> set[bool]:
        return {s.indoor_units[0].is_online, s.controllers[0].is_online}

    with time_machine.travel(T0, tick=False) as clock:
        streamed = _snapshot(1, T0 - DAY, T0 - DAY)
        _apply_all(streamed, _snapshot(1, T0, T0 + DAY))
        fetched = await _refetch(_snapshot(1, T0, T0 + DAY), _snapshot(1, T0, T0 + DAY))
        assert online(streamed) == online(fetched) == {True}
        clock.move_to(T0 + timedelta(minutes=12))
        again = await _refetch(fetched, _snapshot(1, T0, T0 + DAY))
        assert online(streamed) == online(fetched) == online(again) == {False}
        _apply_all(streamed, _snapshot(1, T0, T0 + DAY + timedelta(minutes=12)))
        assert online(streamed) == {True}


def test_self_test_dated_in_the_future_does_not_outlast_the_state() -> None:
    def unit(at: datetime, state: int, test: int | None = None) -> IndoorUnit:
        p = hds.IndoorUnit(header=hds.EntityMetadata(object_id="x"))
        p.state.test_mode = state  # type: ignore[assignment]
        p.state.updated_ts.FromDatetime(at)
        if test is not None:
            p.test_state.test_mode = test  # type: ignore[assignment]
            p.test_state.updated_ts.FromDatetime(at - timedelta(seconds=1))
        return IndoorUnit.from_proto(p)

    running = hds.INDOOR_UNIT_TEST_MODE_HEALTH_CHECK
    done = hds.INDOOR_UNIT_TEST_MODE_INACTIVE
    with time_machine.travel(T0, tick=False) as clock:
        current = _snapshot(1, T0 - DAY, T0 - DAY)
        assert current.apply_indoor_unit(unit(T0 + DAY, running, running)).is_under_test
        clock.move_to(T0 + timedelta(minutes=5))
        merged = current.apply_indoor_unit(unit(T0 + timedelta(minutes=5), done))
        assert merged.test_state is not None  # kept
        assert not merged.is_under_test
        # Two that came together still go by their own dates.
        together = unit(T0 + 2 * DAY, done, running)
        assert not current.apply_indoor_unit(together).is_under_test


@pytest.mark.parametrize("ended", [True, False])
def test_a_self_test_that_crossed_a_fetched_state_goes_by_its_date(ended: bool) -> None:
    """The unit's clock is an hour fast. Its state is fetched while a test report streams in."""
    running, done = hds.INDOOR_UNIT_TEST_MODE_HEALTH_CHECK, hds.INDOOR_UNIT_TEST_MODE_INACTIVE
    ahead = T0 + timedelta(hours=1)
    reply = _system(1, T0 - DAY, T0 - DAY)
    reply.indoor_units[0].state.test_mode = done
    reply.indoor_units[0].state.updated_ts.FromDatetime(ahead + timedelta(seconds=4))
    reply.indoor_units[0].test_state.test_mode = running
    reply.indoor_units[0].test_state.updated_ts.FromDatetime(ahead - timedelta(seconds=10))
    diff = hds.IndoorUnit(header=hds.EntityMetadata(object_id="x"))
    diff.test_state.test_mode = running
    diff.test_state.updated_ts.FromDatetime(ahead + timedelta(seconds=3 if ended else 5))
    with time_machine.travel(T0 + timedelta(seconds=3), tick=False) as clock:
        started = time.monotonic() - 5  # at T0 once the clock has moved
        held = _snapshot(1, T0 - DAY, T0 - DAY)
        held._mark_fetched(started - 60)
        held.apply_indoor_unit(IndoorUnit.from_proto(diff))
        clock.move_to(T0 + timedelta(seconds=5))
        fetched = SystemSnapshot.from_proto(reply)
        fetched._mark_fetched(started)
        fetched.keep_newer_reports(held)
    assert fetched.indoor_units[0].is_under_test is not ended


def test_a_write_beats_a_change_made_earlier_in_the_same_second() -> None:
    with time_machine.travel(T0 + timedelta(milliseconds=600), tick=False):
        current = _own_dates(1, T0, T0 + timedelta(milliseconds=100))
        update = _system(2, T0, T0).spaces[0]
        update.controls.updated_ts.CopyFrom(_now_ts())
        merged = current.apply_space(Space.from_proto(update))
    assert merged.controls.heating_setpoint_c == 2


async def test_fetched_comfort_setting_type_decides_whether_a_room_is_away() -> None:
    """Also if the room's controls are kept from an update that arrived during the fetch."""

    def system(kind: ComfortSettingType, at: datetime) -> SystemSnapshot:
        p = _system(1, at, T0)
        p.spaces[0].controls.comfort_setting_id_string = "x"
        p.comfort_settings[0].attributes.type = kind  # type: ignore[assignment]
        return SystemSnapshot.from_proto(p)

    current = system(ComfortSettingType.ACTIVE, T0)
    room = system(ComfortSettingType.ACTIVE, LATER).spaces[0]
    fresh = await _refetch(
        current, system(ComfortSettingType.AWAY, T0), during=lambda: current.apply_space(room)
    )
    assert fresh.spaces[0].controls_updated_at == LATER  # kept
    assert fresh.spaces[0].is_away


def test_a_late_update_replaces_a_whole_object() -> None:
    """Even one with a date of its own, and all of it."""
    current = _snapshot(2, LATER, LATER)
    late = _snapshot(1, T0, T0)
    _apply_all(current, late)
    assert current.comfort_settings == late.comfort_settings
    assert current.locations == late.locations
    assert current.software_update_infos == late.software_update_infos


def _ids(snap: SystemSnapshot) -> dict[str, list[str]]:
    return {kind: [e.id for e in getattr(snap, attr)] for kind, attr in _SNAPSHOT_LISTS.items()}


ALL = {kind: ["x"] for kind in _SNAPSHOT_LISTS}
NONE: dict[str, list[str]] = {kind: [] for kind in _SNAPSHOT_LISTS}


def _empty() -> SystemSnapshot:
    return SystemSnapshot.from_proto(hds.HomeDatastoreSystem())


def _remove_all(snap: SystemSnapshot) -> None:
    for kind in _SNAPSHOT_LISTS:
        snap.remove(kind, "x")


async def test_objects_removed_during_a_fetch_stay_removed() -> None:
    current = _snapshot(1, T0, T0)
    fresh = await _refetch(current, _snapshot(1, T0, T0), during=lambda: _remove_all(current))
    assert _ids(fresh) == NONE
    _apply_all(fresh, _snapshot(2, LATER, LATER))  # was in flight when they were removed
    assert _ids(fresh) == NONE


async def test_objects_added_during_a_fetch_are_kept() -> None:
    current = _empty()
    update = _snapshot(2, LATER, LATER)
    fresh = await _refetch(current, _empty(), during=lambda: _apply_all(current, update))
    assert _ids(fresh) == ALL
    assert _values(fresh, CONFIG | REPORTS) == {2}
    fresh.spaces[0].active_comfort_setting_type = ComfortSettingType.AWAY
    assert current.spaces[0].active_comfort_setting_type is None  # not shared


async def test_a_fetch_decides_about_objects_added_or_removed_before_it_began() -> None:
    current = _empty()
    _apply_all(current, _snapshot(1, T0, T0))
    assert _ids(await _refetch(current, _empty())) == NONE

    current = _snapshot(1, T0, T0)
    _remove_all(current)
    fresh = await _refetch(current, _snapshot(1, T0, T0))
    assert _ids(fresh) == ALL
    _apply_all(fresh, _snapshot(2, LATER, LATER))
    assert _values(fresh, CONFIG | REPORTS) == {2}


async def test_late_update_does_not_bring_back_an_object_removed_before_the_fetch() -> None:
    current = _snapshot(1, T0, T0)
    _remove_all(current)
    fresh = await _refetch(current, _empty())
    _apply_all(fresh, _snapshot(2, LATER, LATER))
    assert _ids(fresh) == NONE


def _fetched(snap: SystemSnapshot, started: float) -> SystemSnapshot:
    snap._mark_fetched(started)
    return snap


@pytest.mark.parametrize("exists", [True, False])
def test_an_earlier_fetch_does_not_undo_what_a_later_one_found(exists: bool) -> None:
    now = time.monotonic()
    states = _empty(), _snapshot(1, T0, T0)
    first, second = _fetched(states[not exists], now - 2), _fetched(states[exists], now - 1)
    first.keep_newer_reports(second)
    assert _ids(first) == (ALL if exists else NONE)


@pytest.mark.parametrize("exists", [True, False])
def test_additions_and_removals_are_passed_on_to_an_overlapping_fetch(exists: bool) -> None:
    now = time.monotonic()
    make = _empty if exists else (lambda: _snapshot(1, T0, T0))
    held, first, second = (_fetched(make(), now - n) for n in (3, 2, 1))
    if exists:
        _apply_all(held, _snapshot(2, LATER, LATER))
    else:
        _remove_all(held)
    first.keep_newer_reports(held)
    second.keep_newer_reports(first)
    assert _ids(second) == (ALL if exists else NONE)


@pytest.mark.parametrize("removed_first", [True, False])
def test_the_last_word_on_an_object_wins_among_several_snapshots(removed_first: bool) -> None:
    now = time.monotonic()
    fresh = _fetched(_snapshot(1, T0, T0), now - 3)
    removed, refetched = (
        _fetched(_snapshot(1, T0, T0), now - 4),
        _fetched(_snapshot(1, T0, T0), now - 2),
    )
    _remove_all(removed)
    for held in (removed, refetched) if removed_first else (refetched, removed):
        fresh.keep_newer_reports(held)
    assert _ids(fresh) == NONE


def test_a_snapshot_of_unknown_age_decides_which_objects_there_are() -> None:
    held = _snapshot(1, T0, T0)
    _remove_all(held)
    fresh = _snapshot(1, T0, T0)
    fresh.keep_newer_reports(held)
    assert _ids(fresh) == ALL


async def test_removed_preset_no_longer_types_its_room() -> None:
    system = _system(1, T0, T0)
    system.spaces[0].controls.comfort_setting_id_string = "x"
    system.comfort_settings[0].attributes.type = ComfortSettingType.AWAY  # type: ignore[assignment]
    current = SystemSnapshot.from_proto(system)
    assert current.spaces[0].active_comfort_setting_type is ComfortSettingType.AWAY
    fresh = await _refetch(
        current,
        SystemSnapshot.from_proto(system),
        during=lambda: current.remove("comfort_setting", "x"),
    )
    assert fresh.spaces[0].active_comfort_setting_type is None


def test_partial_sensor_update_keeps_the_dates_of_the_other_blocks() -> None:
    current = _snapshot(1, LATER, T0)
    diff = hds.RemoteSensor(header=hds.EntityMetadata(object_id="x"))
    diff.state.ambient_temperature_c = 2
    sensor = current.apply_remote_sensor(RemoteSensor.from_proto(diff))
    assert (sensor.controls_updated_at, sensor.relationships_updated_at) == (LATER, LATER)
    _apply_all(current, _snapshot(2, T0, T0))
    assert _values(current, DATED) == {1}


@pytest.mark.parametrize("newest_has_it", [True, False])
def test_what_a_later_fetch_found_is_passed_on(newest_has_it: bool) -> None:
    """Also when neither of the first two snapshots names the object."""
    now = time.monotonic()
    held = _fetched(_snapshot(1, T0, T0) if newest_has_it else _empty(), now - 1)
    first = _fetched(_empty(), now - 3)
    first.keep_newer_reports(held)
    second = _fetched(_empty() if newest_has_it else _snapshot(1, T0, T0), now - 2)
    second.keep_newer_reports(first)
    assert _ids(second) == (ALL if newest_has_it else NONE)


@pytest.mark.parametrize("held_is_later", [True, False])
def test_late_update_does_not_bring_back_an_object_missing_from_the_later_fetch(
    held_is_later: bool,
) -> None:
    now = time.monotonic()
    fresh = _fetched(_snapshot(1, T0, T0) if held_is_later else _empty(), now - 2)
    held = _empty() if held_is_later else _snapshot(1, T0, T0)
    fresh.keep_newer_reports(_fetched(held, now - 1 if held_is_later else now - 3))
    _apply_all(fresh, _snapshot(2, LATER, LATER))
    assert _ids(fresh) == NONE


async def test_no_timezone_without_locations() -> None:
    current = _snapshot(1, T0, T0)
    fresh = await _refetch(
        current, _snapshot(1, T0, T0), during=lambda: current.remove("location", "x")
    )
    assert current.timezone is None
    assert fresh.timezone is None


def test_a_change_during_a_fetch_counts_even_if_the_held_snapshot_is_of_unknown_age() -> None:
    held = _snapshot(1, T0, T0)
    fresh = _fetched(_snapshot(1, T0, T0), time.monotonic())
    _remove_all(held)
    fresh.keep_newer_reports(held)
    assert _ids(fresh) == NONE


def _with_hardware(n: int, at: datetime, prefix: str = "") -> hds.HomeDatastoreSystem:
    system = _system(n, at, at)
    system.indoor_units[0].relationships.hardware_id = f"{prefix}hardware {n}"
    hardware = system.indoor_unit_hardware.add()
    hardware.header.object_id = f"hardware {n}"
    hardware.attributes.serial_number = f"serial {n}"
    return system


def _hardware(snap: SystemSnapshot) -> tuple[str | None, str | None]:
    return snap.indoor_units[0].hardware_id, snap.indoor_units[0].serial_number


def test_hardware_details_stay_with_their_hardware_id() -> None:
    now = time.monotonic()
    earlier = _fetched(SystemSnapshot.from_proto(_with_hardware(1, T0)), now - 2)
    later = _fetched(SystemSnapshot.from_proto(_with_hardware(2, LATER)), now - 1)
    assert _hardware(earlier) == ("hardware 1", "serial 1")
    earlier.keep_newer_reports(later)
    assert _hardware(earlier) == ("hardware 2", "serial 2")


def test_replaced_hardware_does_not_keep_the_old_details() -> None:
    """Updates come without details, so those of the new hardware are unknown until a fetch."""
    current = SystemSnapshot.from_proto(_with_hardware(1, T0))
    current.apply_indoor_unit(IndoorUnit.from_proto(_with_hardware(2, LATER).indoor_units[0]))
    assert _hardware(current) == ("hardware 2", None)


def test_late_unit_from_another_snapshot_does_not_change_the_hardware_details() -> None:
    current = SystemSnapshot.from_proto(_with_hardware(2, LATER))
    current.apply_indoor_unit(SystemSnapshot.from_proto(_with_hardware(1, T0)).indoor_units[0])
    assert _hardware(current) == ("hardware 2", "serial 2")


def test_the_same_hardware_named_in_another_form_keeps_its_details() -> None:
    now = time.monotonic()
    named = _with_hardware(1, LATER, prefix="indoor_unit_hardware/").indoor_units[0]
    held = _fetched(SystemSnapshot.from_proto(_with_hardware(1, T0)), now - 1)
    held.apply_indoor_unit(IndoorUnit.from_proto(named))
    assert _hardware(held) == ("indoor_unit_hardware/hardware 1", "serial 1")

    held.indoor_units[0].serial_number = None
    fresh = _fetched(SystemSnapshot.from_proto(_with_hardware(1, T0)), now - 2)
    fresh.keep_newer_reports(held)
    assert _hardware(fresh) == ("indoor_unit_hardware/hardware 1", "serial 1")


def _finished() -> SoftwareUpdateInfo:
    return SoftwareUpdateInfo.from_proto(
        hds.SoftwareUpdateInfo(header=hds.EntityMetadata(object_id="x"))
    )


def _target(snap: SystemSnapshot) -> str:
    return snap.software_update_infos[0].target_version


async def test_software_update_that_finishes_during_a_fetch_stays_finished() -> None:
    current = _snapshot(1, T0, T0)
    fresh = await _refetch(
        current,
        _snapshot(1, T0, T0),
        during=lambda: current.apply_software_update_info(_finished()),
    )
    assert _target(fresh) == ""
    fresh.apply_software_update_info(_snapshot(2, LATER, LATER).software_update_infos[0])
    assert _target(fresh) == "v2"
    assert _target(current) == ""


async def test_a_later_fetch_can_show_a_new_software_update() -> None:
    current = _snapshot(1, T0, T0)
    current.apply_software_update_info(_finished())
    assert _target(await _refetch(current, _snapshot(2, LATER, LATER))) == "v2"


def test_finished_software_update_is_passed_on_to_overlapping_fetches() -> None:
    now = time.monotonic()
    held, first, second = (_fetched(_snapshot(1, T0, T0), now - n) for n in (3, 2, 1))
    held.apply_software_update_info(_finished())
    first.keep_newer_reports(held)
    second.keep_newer_reports(first)
    assert _target(second) == ""


@pytest.mark.parametrize("finished_is_later", [True, False])
def test_the_later_fetch_decides_whether_a_software_update_is_finished(
    finished_is_later: bool,
) -> None:
    now = time.monotonic()
    idle = _snapshot(1, T0, T0)
    idle.software_update_infos = [_finished()]
    held = _fetched(idle, now - (1 if finished_is_later else 3))
    fresh = _fetched(_snapshot(1, T0, T0), now - 2)
    fresh.keep_newer_reports(held)
    assert _target(fresh) == ("" if finished_is_later else "v1")


@pytest.mark.parametrize("finished_first", [True, False])
def test_a_new_software_update_in_a_later_fetch_beats_an_earlier_finish(
    finished_first: bool,
) -> None:
    now = time.monotonic()
    fresh = _fetched(_snapshot(1, T0, T0), now - 3)
    finished = _fetched(_snapshot(1, T0, T0), now - 4)
    finished.apply_software_update_info(_finished())
    finished._changed["software_update_infos", "x", "attributes"] = now - 2
    later = _fetched(_snapshot(2, LATER, LATER), now - 1)
    for held in (finished, later) if finished_first else (later, finished):
        fresh.keep_newer_reports(held)
    assert _target(fresh) != ""


async def test_late_pending_update_does_not_undo_a_fetched_finish() -> None:
    current = _snapshot(1, T0, T0)
    reply = _snapshot(1, T0, T0)
    reply.software_update_infos = [_finished()]
    late = _snapshot(1, T0, T0).software_update_infos[0]
    fresh = await _refetch(current, reply, during=lambda: current.apply_software_update_info(late))
    assert _target(fresh) == ""
