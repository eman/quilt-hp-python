"""Older data must not replace newer."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.client import QuiltClient
from quilt_hp.models.controller import Controller
from quilt_hp.models.enums import ComfortSettingType, WifiConnectionState
from quilt_hp.models.qsm import QuiltSmartModule
from quilt_hp.models.space import Space
from quilt_hp.models.system import SystemSnapshot
from tests.client_harness import connect

if TYPE_CHECKING:
    from collections.abc import Callable


T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
LATER = T0 + timedelta(milliseconds=400)  # same second: whole seconds can't order these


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
    "preset name": lambda s: s.comfort_settings[0].name[-1],
    "day name": lambda s: s.schedule_days[0].name[-1],
    "week name": lambda s: s.schedule_weeks[0].days[0].weekday,
    "timezone name": lambda s: s.timezone[-1],  # type: ignore[index]
    "home name": lambda s: s.locations[0].name[-1],
    "update name": lambda s: s.software_update_infos[0].target_version[-1],
    "module led": lambda s: s.quilt_smart_modules[0].led_color_code,
}
CONTROLS = {name: get for name, get in CONFIG.items() if not name.endswith("name")}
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
    # Not streamed, so only a fetch can bring a newer one.
    for kind in ("comfort_settings", "schedule_days", "schedule_weeks", "locations"):
        if getattr(source, kind)[0].updated_at > getattr(target, kind)[0].updated_at:
            setattr(target, kind, getattr(source, kind))


async def _refetch(current: SystemSnapshot, reply: SystemSnapshot) -> SystemSnapshot:
    client = QuiltClient("user@example.com")
    client._system_id = "sys-1"
    service = AsyncMock()
    connect(client, hds=service)
    service.get_system.return_value = current
    live = await client.get_snapshot()
    service.get_system.return_value = reply
    fresh = await client.get_snapshot()
    assert live is current
    return fresh


async def test_older_refetch_keeps_everything_newer() -> None:
    current = _snapshot(1, T0, T0)
    _apply_all(current, _snapshot(2, LATER, LATER))
    fresh = await _refetch(current, _snapshot(1, T0, T0))
    assert _values(fresh, CONFIG | REPORTS) == {2}


async def test_newer_refetch_wins() -> None:
    fresh = await _refetch(_snapshot(1, T0, T0), _snapshot(2, LATER, T0 + timedelta(seconds=5)))
    assert _values(fresh, CONFIG | REPORTS) == {2}


async def test_settings_and_reports_are_ordered_separately() -> None:
    current = _snapshot(1, LATER, T0)
    fresh = await _refetch(current, _snapshot(2, T0, T0 + timedelta(seconds=5)))
    assert _values(fresh, CONFIG) == {1}
    assert _values(fresh, REPORTS) == {2}


def test_late_stream_update_is_ignored() -> None:
    current = _snapshot(2, LATER, LATER)
    _apply_all(current, _snapshot(1, T0, T0))
    assert _values(current, CONFIG | REPORTS) == {2}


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
    current.apply_space(Space.from_proto(rename))
    change = partial(T0 + timedelta(seconds=1))
    change.settings.name = "Room 1"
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


def _automatic_change(n: int, at: datetime) -> SystemSnapshot:
    """Controls changed at ``at`` without advancing the header, as auto-away does."""
    p = _system(n, T0, T0)
    for kind in (p.spaces, p.indoor_units, p.controllers, p.quilt_smart_modules):
        kind[0].controls.updated_ts.FromDatetime(at)
    return SystemSnapshot.from_proto(p)


async def test_automatic_change_survives_an_older_refetch() -> None:
    current = _automatic_change(1, T0)
    _apply_all(current, _automatic_change(2, LATER))
    fresh = await _refetch(current, _automatic_change(1, T0))
    assert _values(fresh, CONTROLS) == {2}
    _apply_all(fresh, _automatic_change(1, T0))  # a late push
    assert _values(fresh, CONTROLS) == {2}


async def test_controls_dated_in_the_future_do_not_outrank_an_automatic_change() -> None:
    ahead = datetime.now(UTC) + timedelta(hours=1)
    fresh = await _refetch(_automatic_change(1, ahead), _automatic_change(2, LATER))
    assert _values(fresh, CONTROLS) == {2}


def _header_went_back(n: int, at: datetime) -> SystemSnapshot:
    """Controls changed at ``at`` under a header from a year before, as on return from Away."""
    p = _system(n, T0 - timedelta(days=365), T0)
    for kind in (p.spaces, p.indoor_units, p.controllers, p.quilt_smart_modules):
        kind[0].controls.updated_ts.FromDatetime(at)
    return SystemSnapshot.from_proto(p)


async def test_change_with_an_old_header_date_wins() -> None:
    away, active = _automatic_change(1, T0), _header_went_back(2, T0 + timedelta(hours=6))
    assert _values(await _refetch(away, active), CONTROLS) == {2}
    streamed = _automatic_change(1, T0)
    _apply_all(streamed, active)
    assert _values(streamed, CONTROLS) == {2}


async def test_change_with_an_old_header_date_survives_older_copies() -> None:
    current = _header_went_back(2, T0 + timedelta(hours=6))
    fresh = await _refetch(current, _automatic_change(1, T0))
    assert _values(fresh, CONTROLS) == {2}
    _apply_all(fresh, _automatic_change(1, T0))  # a late push
    assert _values(fresh, CONTROLS) == {2}


async def test_older_controls_with_an_old_header_date_still_lose() -> None:
    fresh = await _refetch(_automatic_change(2, T0), _header_went_back(1, T0 - timedelta(hours=6)))
    assert _values(fresh, CONTROLS) == {2}


async def test_future_controls_with_an_old_header_date_do_not_outrank_later_changes() -> None:
    ahead = datetime.now(UTC) + timedelta(hours=1)
    fresh = await _refetch(_header_went_back(1, ahead), _automatic_change(2, LATER))
    assert _values(fresh, CONTROLS) == {2}


async def test_dates_that_both_advance_decide_whatever_the_gap() -> None:
    """Only the older copy's header is over a day behind its controls."""

    def controls(n: int, header_at: datetime, at: datetime) -> SystemSnapshot:
        p = _system(n, header_at, T0)
        for kind in (p.spaces, p.indoor_units, p.controllers, p.quilt_smart_modules):
            kind[0].controls.updated_ts.FromDatetime(at)
        return SystemSnapshot.from_proto(p)

    older = controls(1, T0 - timedelta(days=2), T0)
    newer = controls(2, T0 - timedelta(hours=1), T0 + timedelta(minutes=1))
    assert _values(await _refetch(older, newer), CONTROLS) == {2}
    assert _values(await _refetch(newer, older), CONTROLS) == {2}
    streamed = controls(1, T0 - timedelta(days=2), T0)
    _apply_all(streamed, newer)
    assert _values(streamed, CONTROLS) == {2}
    _apply_all(streamed, older)
    assert _values(streamed, CONTROLS) == {2}


SETTINGS = {name: CONFIG[name] for name in ("room name", "unit name", "dial name", "preset name")}


def _edited(n: int, header_at: datetime, at: datetime) -> SystemSnapshot:
    """Settings and presets changed at ``at``, under a header dated ``header_at``."""
    p = _system(n, header_at, T0)
    for kind in (p.spaces, p.indoor_units, p.controllers):
        kind[0].settings.updated_ts.FromDatetime(at)
    p.comfort_settings[0].attributes.updated_ts.FromDatetime(at)
    return SystemSnapshot.from_proto(p)


def _apply_settings(target: SystemSnapshot, source: SystemSnapshot) -> None:
    target.apply_space(source.spaces[0])
    target.apply_indoor_unit(source.indoor_units[0])
    target.apply_controller(source.controllers[0])
    target.apply_comfort_setting(source.comfort_settings[0])


async def test_edit_with_an_old_header_date_wins_and_survives_older_copies() -> None:
    old_header = T0 - timedelta(days=365)
    edited = _edited(2, old_header, T0 + timedelta(hours=1))
    fresh = await _refetch(_edited(1, T0, T0), edited)
    assert _values(fresh, SETTINGS) == {2}
    streamed = _edited(1, T0, T0)
    _apply_settings(streamed, edited)
    assert _values(streamed, SETTINGS) == {2}
    _apply_settings(streamed, _edited(1, T0, T0))  # a late push
    assert _values(streamed, SETTINGS) == {2}
    fresh = await _refetch(streamed, _edited(1, T0, T0))
    assert _values(fresh, SETTINGS) == {2}


async def test_edit_with_an_old_header_date_replaces_a_copy_without_its_own_date() -> None:
    edited = _edited(2, T0 - timedelta(days=365), T0 + timedelta(hours=1))
    assert _values(await _refetch(_snapshot(1, T0, T0), edited), SETTINGS) == {2}


async def test_edit_dated_in_the_future_does_not_outrank_later_edits() -> None:
    ahead = datetime.now(UTC) + timedelta(hours=1)
    for header_at in (T0, T0 - timedelta(days=365)):
        fresh = await _refetch(_edited(1, header_at, ahead), _edited(2, T0, LATER))
        assert _values(fresh, SETTINGS) == {2}


async def test_older_settings_with_an_old_header_date_still_lose() -> None:
    old = _edited(1, T0 - timedelta(days=365), T0 - timedelta(hours=6))
    fresh = await _refetch(_edited(2, T0, T0), old)
    assert _values(fresh, SETTINGS) == {2}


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


async def test_kept_preset_type_decides_whether_a_room_is_away() -> None:
    def system(kind: ComfortSettingType, at: datetime) -> SystemSnapshot:
        p = _system(1, T0, T0)
        p.spaces[0].controls.comfort_setting_id_string = "x"
        p.comfort_settings[0].attributes.type = kind  # type: ignore[assignment]
        p.comfort_settings[0].header.updated_ts.FromDatetime(at)
        return SystemSnapshot.from_proto(p)

    fresh = await _refetch(
        system(ComfortSettingType.AWAY, LATER), system(ComfortSettingType.ACTIVE, T0)
    )
    assert fresh.comfort_settings[0].type is ComfortSettingType.AWAY
    assert fresh.spaces[0].is_away
