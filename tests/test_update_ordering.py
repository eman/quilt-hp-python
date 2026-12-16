"""Older data must not replace newer, and a closed stream must reconnect."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import grpc
import grpc.aio

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.client import QuiltClient
from quilt_hp.exceptions import QuiltStreamError
from quilt_hp.models.space import Space
from quilt_hp.models.system import SystemSnapshot
from quilt_hp.services.streaming import NotifierStream

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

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


async def _refetch(current: SystemSnapshot, reply: SystemSnapshot) -> SystemSnapshot:
    client = QuiltClient("user@example.com")
    client._system_id = "sys-1"
    client._hds = service = AsyncMock()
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


# ─── Stream closed by the server ─────────────────────────────────────────────


class _ClosesStream(grpc.GenericRpcHandler):  # type: ignore[misc]
    """Ends the first ``closes`` streams with an OK status, then keeps one open."""

    def __init__(self, closes: int) -> None:
        self.closes = closes
        self.calls = 0
        self.kept_open = asyncio.Event()

    def service(self, handler_call_details: object) -> object:
        async def handler(requests: object, context: object) -> Any:
            self.calls += 1
            if self.calls > self.closes:
                self.kept_open.set()
                await asyncio.sleep(60)
            return
            yield b""

        return grpc.stream_stream_rpc_method_handler(handler)


async def test_stream_reconnects_after_a_close_without_error() -> None:
    handler, server = _ClosesStream(closes=2), grpc.aio.server()
    server.add_generic_rpc_handlers((handler,))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    errors: list[Exception] = []
    connects: list[int] = []
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            stream = NotifierStream.create(channel, ["t"], reconnect_delay_s=0.01)
            stream.on_error(errors.append)
            stream.on_connected(lambda: connects.append(1))
            async with stream:
                await asyncio.wait_for(handler.kept_open.wait(), 5)
                assert stream.is_connected
            assert stream.stream_state == "stopped"
    finally:
        await server.stop(0)
    assert len(connects) == 3
    assert errors == []


async def test_repeated_closes_exhaust_the_budget_and_report_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = NotifierStream.create(
        grpc.aio.insecure_channel("127.0.0.1:1"), ["t"], max_reconnects=2, reconnect_delay_s=0.001
    )
    run = AsyncMock(return_value=None)
    monkeypatch.setattr(stream, "_run_one_stream", run)
    errors: list[Exception] = []
    stream.on_error(errors.append)
    await stream.run_forever()
    assert run.await_count == 3
    assert stream.stream_state == "error"
    assert isinstance(errors[0], QuiltStreamError)
