"""Online window and refetch merging, for devices that report every 300 s."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
import time_machine

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.client import QuiltClient
from quilt_hp.models.controller import Controller
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.system import SystemSnapshot
from tests.client_harness import connect

T0 = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def _idu(
    at: datetime | None, temp: float = 20.0, name: str = "Unit", led: int = 255
) -> IndoorUnit:
    proto = hds.IndoorUnit(
        header=hds.EntityMetadata(object_id="idu-1", system_id="sys-1"),
        settings=hds.IndoorUnitSettings(name=name),
        controls=hds.IndoorUnitControls(led_color_code=led, led_color_brightness_percent=1.0),
        presence=hds.IndoorUnitPresenceState(
            sensor_0_presence=hds.PRESENCE_DETECTED if temp > 20 else hds.PRESENCE_UNDETECTED
        ),
    )
    if at is not None:
        proto.presence.updated_ts.FromDatetime(at)
        proto.state.ambient_temperature_c = temp
        proto.state.updated_ts.FromDatetime(at)
    return IndoorUnit.from_proto(proto)


def _dial(at: datetime | None, temp: float = 20.0, name: str = "Dial") -> Controller:
    proto = hds.Controller(
        header=hds.EntityMetadata(object_id="dial-1", system_id="sys-1"),
        settings=hds.ControllerSettings(name=name),
    )
    if at is not None:
        proto.state.calculated_ambient_temperature_c = temp
        proto.state.screen_brightness = temp / 100
        proto.state.updated_ts.FromDatetime(at)
    return Controller.from_proto(proto)


def _snapshot(idus: list[IndoorUnit], dials: list[Controller]) -> SystemSnapshot:
    return SystemSnapshot(
        spaces=[],
        indoor_units=idus,
        outdoor_units=[],
        controllers=dials,
        quilt_smart_modules=[],
        comfort_settings=[],
        schedule_weeks=[],
        schedule_days=[],
        remote_sensors=[],
        controller_remote_sensors=[],
        software_update_infos=[],
        locations=[],
        timezone=None,
    )


@pytest.mark.parametrize(
    ("age", "online"),
    [
        (timedelta(seconds=308), True),  # normal just before the next 300 s report
        (timedelta(seconds=608), True),  # one report missed
        (timedelta(minutes=10, seconds=59), True),
        (timedelta(minutes=11), False),
    ],
)
def test_online_window(age: timedelta, online: bool) -> None:
    idu, dial = _idu(T0, 21.0), _dial(T0)
    with time_machine.travel(T0 + age, tick=False):
        assert idu.is_online is online
        assert dial.is_online is online
        assert idu.led_on is online
        assert idu.presence_detected is (True if online else None)


def test_refetch_does_not_undo_newer_stream_reports() -> None:
    newer = T0 + timedelta(seconds=300)
    current = _snapshot([_idu(newer, 23.0)], [_dial(newer, 24.0)])
    fresh = _snapshot([_idu(T0, 20.0, "Renamed", led=128)], [_dial(T0, 20.0, "Renamed")])

    fresh.keep_newer_reports(current)

    idu, dial = fresh.indoor_units[0], fresh.controllers[0]
    assert (idu.state.updated_at, idu.state.ambient_temperature_c) == (newer, 23.0)
    assert idu.presence == current.indoor_units[0].presence
    assert (dial.state_updated_at, dial.ambient_temperature_c) == (newer, 24.0)
    assert dial.screen_brightness == pytest.approx(0.24)
    # configuration still comes from the refetched snapshot
    assert (idu.settings.name, idu.controls.led_color_code) == ("Renamed", 128)
    assert dial.name == "Renamed"


def test_refetch_with_newer_or_equal_reports_is_unchanged() -> None:
    for previous_at in (T0, T0 - timedelta(seconds=300)):
        fresh = _snapshot([_idu(T0, 23.0)], [_dial(T0, 23.0)])
        fresh.keep_newer_reports(_snapshot([_idu(previous_at)], [_dial(previous_at)]))
        assert fresh.indoor_units[0].state.ambient_temperature_c == 23.0
        assert fresh.controllers[0].ambient_temperature_c == 23.0


def test_refetch_decides_which_devices_exist_and_are_offline() -> None:
    current = _snapshot([_idu(T0)], [_dial(T0)])

    no_state = _snapshot([_idu(None)], [_dial(None)])
    no_state.keep_newer_reports(current)
    assert no_state.indoor_units[0].state.updated_at is None
    assert no_state.controllers[0].state_updated_at is None

    empty = _snapshot([], [])
    empty.keep_newer_reports(current)
    assert empty.indoor_units == []
    assert empty.controllers == []


_REPORTS = (
    "state",
    "hvac_inputs",
    "conditions",
    "performance_data",
    "performance_metrics",
    "presence",
    "occupancy",
    "climate_state",
    "test_state",
)


def _idu_reports(times: dict[str, datetime]) -> IndoorUnit:
    proto = hds.IndoorUnit(header=hds.EntityMetadata(object_id="idu-1", system_id="sys-1"))
    for name in _REPORTS:
        getattr(proto, name).updated_ts.FromDatetime(times.get(name, T0))
    return IndoorUnit.from_proto(proto)


@pytest.mark.parametrize("report", _REPORTS)
def test_each_indoor_unit_report_is_compared_by_its_own_timestamp(report: str) -> None:
    """Reports have independent ages: one being newer says nothing about the others."""
    later, attr = T0 + timedelta(seconds=60), report.removesuffix("_state")
    attr = "test_state" if report == "test_state" else attr
    times = {name: later for name in _REPORTS if name != report}

    fresh = _snapshot([_idu_reports(times)], [])  # everything newer except `report`
    fresh.keep_newer_reports(_snapshot([_idu_reports({report: later})], []))
    idu = fresh.indoor_units[0]
    assert getattr(idu, attr).updated_at == later  # kept from the previous snapshot
    for name in ("state", "presence", "occupancy", "climate", "test_state"):
        assert getattr(idu, name).updated_at == later  # none replaced by an older one


@pytest.mark.parametrize("ttl_s", [0, 300])
async def test_client_refetch_keeps_updates_merged_during_the_fetch(ttl_s: float) -> None:
    """The flow of the Home Assistant integration: invalidate, then refetch."""
    newer = T0 + timedelta(seconds=300)
    client = QuiltClient("user@example.com", snapshot_ttl_s=ttl_s)
    client._system_id = "sys-1"
    service = AsyncMock()
    connect(client, hds=service)
    service.get_system.return_value = _snapshot([_idu(T0)], [_dial(T0)])
    current = await client.get_snapshot()

    # Other callers fetch and discard snapshots, as set_schedule_execution() does.
    service.get_system.return_value = _snapshot([_idu(T0)], [_dial(T0)])
    client.invalidate_snapshot()
    await client.list_spaces()

    async def overlapped_fetch(_: str) -> SystemSnapshot:
        current.apply_indoor_unit(_idu(newer, 23.0))
        current.apply_controller(_dial(newer, 24.0))
        return _snapshot([_idu(T0, name="Renamed")], [_dial(T0)])

    service.get_system.side_effect = overlapped_fetch
    client.invalidate_snapshot()
    fresh = await client.get_snapshot()

    assert fresh is not current
    assert fresh.indoor_units[0].state.ambient_temperature_c == 23.0
    assert fresh.indoor_units[0].settings.name == "Renamed"
    assert fresh.controllers[0].state_updated_at == newer


async def test_client_does_not_mix_reports_between_systems() -> None:
    client = QuiltClient("user@example.com")
    service = AsyncMock()
    connect(client, hds=service)
    service.get_system.return_value = _snapshot([_idu(T0 + timedelta(seconds=300), 23.0)], [])
    first = await client.get_snapshot("sys-1")  # held: the client keeps only weak references
    service.get_system.return_value = _snapshot([_idu(T0, 20.0)], [])
    other = await client.get_snapshot("sys-2")
    assert first.indoor_units[0].state.ambient_temperature_c == 23.0
    assert other.indoor_units[0].state.ambient_temperature_c == 20.0


def test_late_stream_update_does_not_undo_newer_reports() -> None:
    """A push can land after a fetch that already returned a later report."""
    later = T0 + timedelta(seconds=300)
    snapshot = _snapshot([_idu(later, 25.0)], [_dial(later, 25.0)])

    idu = snapshot.apply_indoor_unit(_idu(T0, 20.0, "Renamed", led=128))
    dial = snapshot.apply_controller(_dial(T0, 20.0, "Renamed"))

    assert (idu.state.updated_at, idu.state.ambient_temperature_c) == (later, 25.0)
    assert idu.presence is not None
    assert idu.presence.updated_at == later
    assert (dial.state_updated_at, dial.ambient_temperature_c) == (later, 25.0)
    assert dial.screen_brightness == pytest.approx(0.25)
    # configuration in the update still applies
    assert (idu.settings.name, idu.controls.led_color_code) == ("Renamed", 128)
    assert dial.name == "Renamed"


def test_stream_update_merges_each_report_by_its_own_timestamp() -> None:
    later = T0 + timedelta(seconds=60)
    snapshot = _snapshot([_idu_reports({"state": later})], [])
    idu = snapshot.apply_indoor_unit(_idu_reports({"presence": later}))
    assert idu.state.updated_at == later  # kept: the update's was older
    assert idu.presence is not None
    assert idu.presence.updated_at == later  # applied: the update's was newer
