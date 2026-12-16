"""Unknown enum values, request deadlines, offline Dials and sparse mesh details."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpc
import grpc.aio
import pytest
from google.protobuf.descriptor import Descriptor, FieldDescriptor

from quilt_hp import transport
from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.exceptions import QuiltConnectionError
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.controller import Controller
from quilt_hp.models.enums import HVACMode, HVACState, LocalCommsHealthStatus
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.outdoor_unit import OutdoorUnit
from quilt_hp.models.qsm import QuiltSmartModule
from quilt_hp.models.schedule import ScheduleDay
from quilt_hp.models.sensor import ControllerRemoteSensor, RemoteSensor
from quilt_hp.models.space import Space
from quilt_hp.models.system import SystemSnapshot
from quilt_hp.services.hds import HomeDatastoreService

UNKNOWN = 99


def _header(object_id: str = "x") -> hds.EntityMetadata:
    return hds.EntityMetadata(object_id=object_id, system_id="sys-1")


def _empty_snapshot() -> SystemSnapshot:
    return SystemSnapshot.from_proto(hds.HomeDatastoreSystem())


# ─── Unknown enum values ─────────────────────────────────────────────────────


def _fill_enums(msg: Any, path: tuple[str, ...] = ()) -> int:
    """Set every enum field reachable from ``msg`` to a value no version knows."""
    count = 0
    descriptor: Descriptor = msg.DESCRIPTOR
    for f in descriptor.fields:
        if f.type == FieldDescriptor.TYPE_ENUM:
            if f.is_repeated:
                getattr(msg, f.name).append(UNKNOWN)
            else:
                setattr(msg, f.name, UNKNOWN)
            count += 1
        elif f.type == FieldDescriptor.TYPE_MESSAGE:
            name = f.message_type.full_name
            if name in path or name.startswith("google.") or f.message_type.GetOptions().map_entry:
                continue
            child = getattr(msg, f.name)
            count += _fill_enums(child.add() if f.is_repeated else child, (*path, name))
    return count


def test_snapshot_parses_when_every_enum_is_unknown() -> None:
    proto = hds.HomeDatastoreSystem()
    assert _fill_enums(proto) > 30
    snapshot = SystemSnapshot.from_proto(proto)
    assert snapshot.spaces[0].controls.hvac_mode is HVACMode.UNSPECIFIED
    assert snapshot.indoor_units[0].state.hvac_state is HVACState.UNSPECIFIED


def _service(method: str, reply: object) -> tuple[HomeDatastoreService, AsyncMock]:
    service = HomeDatastoreService(MagicMock())
    rpc = AsyncMock(return_value=reply)
    service._stub = MagicMock(**{method: rpc})
    return service, rpc


async def test_setpoint_change_keeps_an_unknown_mode() -> None:
    space = Space.from_proto(
        hds.Space(header=_header(), controls=hds.SpaceControls(hvac_mode=UNKNOWN))  # type: ignore[arg-type]
    )
    service, rpc = _service("UpdateSpace", hds.Space())
    await service.update_space(space, heat_setpoint_c=21)
    assert rpc.await_args.args[0].space.controls.hvac_mode == UNKNOWN
    await service.update_space(space, mode=HVACMode.HEAT)
    assert rpc.await_args.args[0].space.controls.hvac_mode == HVACMode.HEAT


async def test_other_writes_keep_unknown_values() -> None:
    proto = hds.Space(header=_header())
    proto.settings.occupancy = proto.settings.safety_heating = UNKNOWN  # type: ignore[assignment]
    service, rpc = _service("UpdateSpace", hds.Space())
    await service.update_space_settings(Space.from_proto(proto), occupied_timeout_s=60)
    sent = rpc.await_args.args[0].space.settings
    assert (sent.occupancy, sent.safety_heating) == (UNKNOWN, UNKNOWN)

    idu = hds.IndoorUnit(header=_header())
    idu.controls.louver_mode = idu.controls.led_animation = UNKNOWN  # type: ignore[assignment]
    service, rpc = _service("UpdateIndoorUnit", hds.IndoorUnit())
    await service.update_indoor_unit(IndoorUnit.from_proto(idu), led_brightness=0.5)
    sent = rpc.await_args.args[0].indoor_unit.controls
    assert (sent.louver_mode, sent.led_animation) == (UNKNOWN, UNKNOWN)

    preset = hds.ComfortSetting(header=_header())
    preset.attributes.type = preset.attributes.hvac_mode = UNKNOWN  # type: ignore[assignment]
    service, rpc = _service("UpdateComfortSetting", hds.ComfortSetting())
    await service.update_comfort_setting(ComfortSetting.from_proto(preset), name="New")
    sent = rpc.await_args.args[0].comfort_setting.attributes
    assert (sent.type, sent.hvac_mode) == (UNKNOWN, UNKNOWN)

    day = hds.ScheduleDay(header=_header())
    day.events.add(hvac_mode=UNKNOWN)  # type: ignore[arg-type]
    service, rpc = _service("CreateScheduleDay", hds.ScheduleDay())
    await service.create_schedule_day("sys-1", "r", "Day", ScheduleDay.from_proto(day).events)
    assert rpc.await_args.args[0].schedule_day.events[0].hvac_mode == UNKNOWN


def test_stream_change_to_an_unknown_mode_is_not_taken_for_absent_controls() -> None:
    snapshot = _empty_snapshot()

    def controls(mode: int) -> Space:
        return Space.from_proto(
            hds.Space(header=_header(), controls=hds.SpaceControls(hvac_mode=mode))  # type: ignore[arg-type]
        )

    snapshot.apply_space(controls(HVACMode.HEAT))
    merged = snapshot.apply_space(controls(UNKNOWN))
    assert merged.controls.hvac_mode is HVACMode.UNSPECIFIED
    assert merged.controls.unknown_hvac_mode == UNKNOWN
    # An update without controls then keeps the unknown mode.
    merged = snapshot.apply_space(Space.from_proto(hds.Space(header=_header())))
    assert merged.controls.unknown_hvac_mode == UNKNOWN


@pytest.mark.parametrize(
    ("model", "proto_cls", "apply", "block", "wire", "attr"),
    [
        (
            Controller,
            hds.Controller,
            "apply_controller",
            "controls",
            "remote_sensor_control_mode",
            "remote_sensor_mode",
        ),
        (
            RemoteSensor,
            hds.RemoteSensor,
            "apply_remote_sensor",
            "controls",
            "control_mode",
            "control_mode",
        ),
        (
            ControllerRemoteSensor,
            hds.ControllerRemoteSensor,
            "apply_controller_remote_sensor",
            "controls",
            "control_mode",
            "control_mode",
        ),
        (
            OutdoorUnit,
            hds.OutdoorUnit,
            "apply_outdoor_unit",
            "state",
            "hvac_state",
            "hvac_state",
        ),
    ],
)
def test_stream_change_to_an_unknown_value_replaces_the_known_one(
    model: Any, proto_cls: Any, apply: str, block: str, wire: str, attr: str
) -> None:
    merge = getattr(_empty_snapshot(), apply)

    def update(value: int | None) -> Any:
        proto = proto_cls(header=_header())
        if value is not None:
            setattr(getattr(proto, block), wire, value)
        return merge(model.from_proto(proto))

    assert getattr(update(1), attr) == 1
    assert getattr(update(None), attr) == 1  # absent: kept
    for value in (UNKNOWN, None):  # unknown: taken, then kept when absent
        merged = update(value)
        assert getattr(merged, attr) == 0
        assert getattr(merged, f"unknown_{attr}") == UNKNOWN


@pytest.mark.parametrize("field", ["louver_mode", "led_animation", "led_state"])
def test_stream_change_to_only_one_unknown_control_is_kept(field: str) -> None:
    snapshot = _empty_snapshot()
    for value in (1, UNKNOWN):
        proto = hds.IndoorUnit(header=_header())
        setattr(proto.controls, field, value)
        merged = snapshot.apply_indoor_unit(IndoorUnit.from_proto(proto))
    assert getattr(merged.controls, field) == 0
    assert getattr(merged.controls, f"unknown_{field}") == UNKNOWN


# ─── Request deadline ────────────────────────────────────────────────────────


class _NeverAnswers(grpc.GenericRpcHandler):  # type: ignore[misc]
    def service(self, handler_call_details: object) -> object:
        async def handler(request: object, context: object) -> None:
            await asyncio.sleep(60)

        return grpc.unary_unary_rpc_method_handler(handler)


async def test_request_to_a_server_that_never_answers_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transport, "RPC_TIMEOUT_S", 0.2)
    server = grpc.aio.server()
    server.add_generic_rpc_handlers((_NeverAnswers(),))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with grpc.aio.insecure_channel(
            f"127.0.0.1:{port}", interceptors=[transport._AuthInterceptor(lambda: "t")]
        ) as channel:
            with pytest.raises(QuiltConnectionError):
                await asyncio.wait_for(HomeDatastoreService(channel).get_system("s"), 5)
    finally:
        await server.stop(0)


class _Call:
    def __init__(self, result: asyncio.Future[None]) -> None:
        self._result = result

    def __await__(self) -> Any:
        return self._result.__await__()

    async def wait_for_connection(self) -> None: ...


async def test_deadline_spares_streams_and_explicit_timeouts() -> None:
    interceptor = transport._AuthInterceptor(lambda: "t")
    seen: list[float | None] = []

    async def continuation(details: grpc.aio.ClientCallDetails, _request: object) -> Any:
        seen.append(details.timeout)
        call = asyncio.get_running_loop().create_future()
        call.set_result(None)
        return _Call(call)

    def details(timeout: float | None) -> grpc.aio.ClientCallDetails:
        return grpc.aio.ClientCallDetails("/m", timeout, None, None, None)

    unary: Callable[..., Awaitable[object]] = interceptor.intercept_unary_unary
    await unary(continuation, details(None), None)
    await unary(continuation, details(5), None)
    await interceptor.intercept_unary_stream(continuation, details(None), None)
    await interceptor.intercept_stream_stream(continuation, details(None), None)
    assert seen == [transport.RPC_TIMEOUT_S, 5, None, None]


# ─── Offline Dial ────────────────────────────────────────────────────────────


def _reporting_dial() -> Controller:
    proto = hds.Controller(header=_header())
    proto.state.updated_ts.FromDatetime(datetime.now(UTC))
    proto.state.calculated_ambient_temperature_c = 21
    proto.state.screen_brightness = 0.5
    return Controller.from_proto(proto)


def test_empty_state_marks_a_dial_offline_without_readings() -> None:
    snapshot = _empty_snapshot()
    assert snapshot.apply_controller(_reporting_dial()).is_online

    offline = hds.Controller(header=_header())
    offline.state.SetInParent()
    merged = snapshot.apply_controller(Controller.from_proto(offline))
    assert not merged.is_online
    assert merged.ambient_temperature_c is None
    assert merged.screen_brightness is None

    # An update without any state doesn't bring it back; a real report does.
    bare = Controller.from_proto(hds.Controller(header=_header()))
    assert not snapshot.apply_controller(bare).is_online
    assert snapshot.apply_controller(_reporting_dial()).is_online


def test_absent_state_still_keeps_the_last_report() -> None:
    snapshot = _empty_snapshot()
    snapshot.apply_controller(_reporting_dial())
    merged = snapshot.apply_controller(Controller.from_proto(hds.Controller(header=_header())))
    assert merged.is_online
    assert merged.ambient_temperature_c == 21


# ─── Mesh details ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("model", "proto_cls", "apply"),
    [
        (Controller, hds.Controller, "apply_controller"),
        (QuiltSmartModule, hds.QuiltSmartModule, "apply_qsm"),
    ],
)
def test_mesh_details_survive_an_update_without_them(
    model: Any, proto_cls: Any, apply: str
) -> None:
    merge = getattr(_empty_snapshot(), apply)

    def report(visible: int) -> Any:
        proto = proto_cls(header=_header())
        proto.local_comms_health.status = LocalCommsHealthStatus.HEALTHY
        proto.local_comms_health.visible_devices_count = visible
        proto.local_comms_health.expected_devices_count = 4
        proto.local_comms_health.last_session_change_ts.seconds = 1000
        return model.from_proto(proto)

    bare = model.from_proto(proto_cls(header=_header()))
    assert bare.local_comms_visible_devices is None

    before = merge(report(4))
    after = merge(bare)
    assert after.local_comms_health is LocalCommsHealthStatus.HEALTHY
    assert after.local_comms_visible_devices == after.local_comms_expected_devices == 4
    assert after.local_comms_last_session_change == before.local_comms_last_session_change
    # A real count of zero is still taken.
    assert merge(report(0)).local_comms_visible_devices == 0
