"""A write replaces a whole sub-message, so it must send back every field it doesn't change."""

from __future__ import annotations

import asyncio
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
        lambda s: s.update_indoor_unit(
            IndoorUnit.from_proto(_controls_without_fan()), led_brightness=1
        ),
    )
    assert request.indoor_unit.controls.fan_speed_mode == 0


def _controls_without_fan() -> hds.IndoorUnit:
    proto = hds.IndoorUnit()
    proto.controls.led_state = hds.LED_STATE_ON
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


async def _update_day(stored: hds.ScheduleDay, **changes: Any) -> hds.ScheduleDay:
    service = HomeDatastoreService(MagicMock())
    service._stub = MagicMock(
        GetScheduleDay=AsyncMock(return_value=stored),
        UpdateScheduleDay=AsyncMock(return_value=stored),
    )
    await service.update_schedule_day("d", "sys", "r", **changes)
    service._stub.GetScheduleDay.assert_awaited_once_with(hds.GetScheduleDayRequest(object_id="d"))
    return service._stub.UpdateScheduleDay.await_args.args[0].schedule_day


def _stored_day() -> hds.ScheduleDay:
    day = hds.ScheduleDay()
    day.attributes.name = "Weekday"
    _fill(day.events.add())
    _fill(day.led_events.add())
    return day


async def test_renaming_a_schedule_day_keeps_its_events() -> None:
    stored = _stored_day()
    sent = await _update_day(stored, name="Weekend")
    assert sent.attributes.name == "Weekend"
    assert sent.events == stored.events
    assert sent.led_events == stored.led_events


async def test_changing_schedule_events_keeps_the_rest() -> None:
    stored = _stored_day()
    events = ScheduleDay.from_proto(stored).events
    events[0].start_s = 99
    sent = await _update_day(stored, events=events)
    assert _changed(stored.events[0], sent.events[0]) == {"start_s"}
    assert sent.attributes.name == "Weekday"
    assert sent.led_events == stored.led_events


async def test_schedule_events_can_be_removed() -> None:
    assert not (await _update_day(_stored_day(), events=[])).events


async def test_overlapping_schedule_day_updates_keep_both_changes() -> None:
    stored = _stored_day()

    async def get(request: hds.GetScheduleDayRequest) -> hds.ScheduleDay:
        copy = hds.ScheduleDay()
        copy.CopyFrom(stored)
        await asyncio.sleep(0)
        return copy

    async def update(request: hds.UpdateScheduleDayRequest) -> hds.ScheduleDay:
        await asyncio.sleep(0)
        stored.CopyFrom(request.schedule_day)
        return stored

    service = HomeDatastoreService(MagicMock())
    service._stub = MagicMock(GetScheduleDay=get, UpdateScheduleDay=update)
    await asyncio.gather(
        service.update_schedule_day("d", "sys", "r", events=[]),
        service.update_schedule_day("d", "sys", "r", name="Weekend"),
    )
    assert stored.attributes.name == "Weekend"
    assert not stored.events
