"""A write replaces a whole sub-message, so it must send back every field it doesn't change."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from google.protobuf.descriptor import FieldDescriptor

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.enums import FanSpeed, HVACMode, LightState
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.schedule import ScheduleDay
from quilt_hp.models.space import Space
from quilt_hp.services.hds import HomeDatastoreService


def _fill(msg: Any) -> Any:
    """Give every field a value that isn't its default."""
    for i, f in enumerate(msg.DESCRIPTOR.fields, 1):
        if f.type == FieldDescriptor.TYPE_MESSAGE:
            getattr(msg, f.name).SetInParent()
        elif f.type == FieldDescriptor.TYPE_STRING:
            setattr(msg, f.name, f"{f.name} value")
        elif f.type == FieldDescriptor.TYPE_FLOAT:
            setattr(msg, f.name, 0.25 * i)
        else:
            setattr(msg, f.name, 1)
    return msg


def _changed(before: Any, after: Any) -> set[str]:
    return {
        f.name
        for f in before.DESCRIPTOR.fields
        if f.name != "updated_ts" and getattr(before, f.name) != getattr(after, f.name)
    }


async def _sent(method: str, reply: Any, call: Any) -> Any:
    service = HomeDatastoreService(MagicMock())
    rpc = AsyncMock(return_value=reply)
    service._stub = MagicMock(**{method: rpc})
    await call(service)
    return rpc.await_args.args[0]


async def test_space_settings() -> None:
    proto = hds.Space()
    _fill(proto.settings)
    request = await _sent(
        "UpdateSpace",
        hds.Space(),
        lambda s: s.update_space_settings(Space.from_proto(proto), occupied_timeout_s=99),
    )
    assert _changed(proto.settings, request.space.settings) == {"occupied_timeout_s"}


async def test_boost_survives_a_setpoint_change_but_not_a_mode_change() -> None:
    proto = hds.Space()
    _fill(proto.controls)
    space = Space.from_proto(proto)
    request = await _sent(
        "UpdateSpace", hds.Space(), lambda s: s.update_space(space, heat_setpoint_c=20)
    )
    assert request.space.controls.boost_mode == 1
    request = await _sent(
        "UpdateSpace", hds.Space(), lambda s: s.update_space(space, mode=HVACMode.HEAT)
    )
    assert request.space.controls.boost_mode == 0


async def test_indoor_unit_settings() -> None:
    proto = hds.IndoorUnit()
    _fill(proto.settings)
    request = await _sent(
        "UpdateIndoorUnit",
        hds.IndoorUnit(),
        lambda s: s.update_indoor_unit_settings(IndoorUnit.from_proto(proto), fence_left_m=99),
    )
    assert _changed(proto.settings, request.indoor_unit.settings) == {"presence_fence_left_m"}


@pytest.mark.parametrize("light", [LightState.ON, LightState.OFF, 99])
async def test_fan_or_louver_change_leaves_the_light_alone(light: int) -> None:
    proto = hds.IndoorUnit()
    _fill(proto.controls)
    proto.controls.led_state = light  # type: ignore[assignment]
    idu = IndoorUnit.from_proto(proto)
    request = await _sent(
        "UpdateIndoorUnit",
        hds.IndoorUnit(),
        lambda s: s.update_indoor_unit(idu, fan_speed=FanSpeed.HIGH),
    )
    changed = _changed(proto.controls, request.indoor_unit.controls)
    assert changed == {"fan_speed_mode", "fan_speed_percent"}
    request = await _sent(
        "UpdateIndoorUnit",
        hds.IndoorUnit(),
        lambda s: s.update_indoor_unit(idu, louver_position=99),
    )
    assert _changed(proto.controls, request.indoor_unit.controls) == {"louver_fixed_position"}


async def test_unspecified_fan_mode_is_not_turned_into_auto() -> None:
    request = await _sent(
        "UpdateIndoorUnit",
        hds.IndoorUnit(),
        lambda s: s.update_indoor_unit(IndoorUnit.from_proto(_empty_controls()), led_brightness=1),
    )
    assert request.indoor_unit.controls.fan_speed_mode == 0


def _empty_controls() -> hds.IndoorUnit:
    proto = hds.IndoorUnit()
    proto.controls.SetInParent()
    return proto


async def test_light_change_overrides_an_explicit_off() -> None:
    proto = hds.IndoorUnit()
    _fill(proto.controls)
    proto.controls.led_state = hds.LED_STATE_OFF
    request = await _sent(
        "UpdateIndoorUnit",
        hds.IndoorUnit(),
        lambda s: s.update_indoor_unit(IndoorUnit.from_proto(proto), led_brightness=1),
    )
    assert request.indoor_unit.controls.led_state == LightState.UNSPECIFIED


async def test_comfort_setting() -> None:
    proto = hds.ComfortSetting()
    _fill(proto.attributes)
    request = await _sent(
        "UpdateComfortSetting",
        hds.ComfortSetting(),
        lambda s: s.update_comfort_setting(ComfortSetting.from_proto(proto), name="New"),
    )
    assert _changed(proto.attributes, request.comfort_setting.attributes) == {"name"}


async def test_schedule_event() -> None:
    proto = hds.ScheduleDay()
    _fill(proto.events.add())
    request = await _sent(
        "UpdateScheduleDay",
        hds.ScheduleDay(),
        lambda s: s.update_schedule_day(
            "d", "sys", "r", events=ScheduleDay.from_proto(proto).events
        ),
    )
    assert _changed(proto.events[0], request.schedule_day.events[0]) == set()
