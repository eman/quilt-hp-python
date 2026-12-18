"""A partial update names the blocks it left out, and writing never sends their placeholders."""

from __future__ import annotations

from dataclasses import fields
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.client import QuiltClient
from quilt_hp.models.controller import Controller
from quilt_hp.models.enums import FanSpeed, HVACMode, RemoteSensorControlMode
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.outdoor_unit import OutdoorUnit
from quilt_hp.models.qsm import QuiltSmartModule
from quilt_hp.models.sensor import ControllerRemoteSensor, RemoteSensor
from quilt_hp.models.space import Space
from quilt_hp.models.system import (
    _BLOCK_FIELDS,
    _KEPT_IF_NONE,
    _SNAPSHOT_LISTS,
    SystemSnapshot,
)
from quilt_hp.services.hds import HomeDatastoreService
from quilt_hp.services.streaming import _APPLY_METHODS

MODELS = {
    "space": (Space, hds.Space),
    "indoor_unit": (IndoorUnit, hds.IndoorUnit),
    "outdoor_unit": (OutdoorUnit, hds.OutdoorUnit),
    "controller": (Controller, hds.Controller),
    "qsm": (QuiltSmartModule, hds.QuiltSmartModule),
    "remote_sensor": (RemoteSensor, hds.RemoteSensor),
    "controller_remote_sensor": (ControllerRemoteSensor, hds.ControllerRemoteSensor),
}
HEADER = hds.EntityMetadata(object_id="x", system_id="sys")


@pytest.mark.parametrize("kind", MODELS)
def test_every_tracked_block_is_named_when_absent_and_merged(kind: str) -> None:
    model, message = MODELS[kind]
    blocks = _BLOCK_FIELDS[_SNAPSHOT_LISTS[kind]]
    bare = model.from_proto(message(header=HEADER))
    assert bare.missing_blocks == set(blocks)

    for block in blocks:
        proto = message(header=HEADER)
        getattr(proto, block).SetInParent()
        assert model.from_proto(proto).missing_blocks == set(blocks) - {block}

        # Merged with an update that has the block, it isn't missing any more, either way round.
        for first, second in ((proto, message(header=HEADER)), (message(header=HEADER), proto)):
            snap = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
            setattr(snap, _SNAPSHOT_LISTS[kind], [model.from_proto(first)])
            merged = getattr(snap, _APPLY_METHODS[kind])(model.from_proto(second))
            assert merged.missing_blocks == set(blocks) - {block}


def test_merge_tables_cover_the_same_models_and_real_fields() -> None:
    assert _BLOCK_FIELDS.keys() == _KEPT_IF_NONE.keys() == {_SNAPSHOT_LISTS[k] for k in MODELS}
    for kind, (model, _) in MODELS.items():
        attr = _SNAPSHOT_LISTS[kind]
        listed = {*_KEPT_IF_NONE[attr]}.union(*_BLOCK_FIELDS[attr].values())
        assert listed <= {f.name for f in fields(model)}, kind


def test_dial_wifi_is_kept_when_not_sent_and_cleared_when_sent_empty() -> None:
    snap = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    dial = hds.Controller(header=HEADER)
    dial.hosted_wifi_state.ssid = "Home"
    dial.hosted_wifi_state.updated_ts.seconds = 1_700_000_000
    snap.apply_controller(Controller.from_proto(dial))
    merged = snap.apply_controller(Controller.from_proto(hds.Controller(header=HEADER)))
    assert merged.wifi_ssid == "Home" and merged.hosted_wifi is not None
    empty = hds.Controller(header=HEADER)
    empty.hosted_wifi_state.SetInParent()
    merged = snap.apply_controller(Controller.from_proto(empty))
    assert (merged.wifi_ssid, merged.hosted_wifi, merged.wifi_last_seen) == (None, None, None)


def _room() -> hds.Space:
    return hds.Space(
        header=HEADER,
        relationships=hds.SpaceRelationships(parent_space_id="home"),
        settings=hds.SpaceSettings(name="Den", timezone="UTC", occupied_timeout_s=30),
        controls=hds.SpaceControls(
            hvac_mode=hds.HVAC_MODE_HEAT,
            heating_temperature_setpoint_c=21,
            cooling_temperature_setpoint_c=25,
        ),
    )


def _unit() -> hds.IndoorUnit:
    return hds.IndoorUnit(
        header=HEADER,
        relationships=hds.IndoorUnitRelationships(space_id="den", outdoor_unit_id="odu"),
        settings=hds.IndoorUnitSettings(name="Head", presence_fence_left_m=1.5),
        controls=hds.IndoorUnitControls(led_color_code=7, led_color_brightness_percent=0.5),
    )


def _snapshot() -> SystemSnapshot:
    return SystemSnapshot.from_proto(
        hds.HomeDatastoreSystem(spaces=[_room()], indoor_units=[_unit()])
    )


def test_a_block_that_was_sent_is_taken_as_it_is() -> None:
    snap = _snapshot()
    cleared = hds.IndoorUnit(
        header=HEADER, relationships=hds.IndoorUnitRelationships(space_id="den")
    )
    cleared.controls.SetInParent()
    merged = snap.apply_indoor_unit(IndoorUnit.from_proto(cleared))
    assert (merged.outdoor_unit_id, merged.controls.led_color_code) == (None, 0)
    assert merged.settings.name == "Head"  # not sent, so kept


def _client(**fetched: Any) -> tuple[QuiltClient, Any, Any]:
    service = HomeDatastoreService(MagicMock())
    stub = MagicMock(
        UpdateSpace=AsyncMock(return_value=_room()),
        UpdateIndoorUnit=AsyncMock(return_value=_unit()),
        UpdateController=AsyncMock(return_value=hds.Controller(header=HEADER)),
    )
    service._stub = stub
    for name, value in fetched.items():
        setattr(service, name, AsyncMock(return_value=value))
    client = QuiltClient("user@example.com")
    client._system_id = "sys"
    client._hds = service
    client.get_snapshot = AsyncMock(return_value=_snapshot())  # type: ignore[method-assign]
    return client, service, stub


async def test_writing_a_partial_room_fetches_what_it_lacks() -> None:
    client, service, stub = _client(get_space=Space.from_proto(_room()))
    diff = _room()
    diff.ClearField("settings")
    await client.set_space_settings(Space.from_proto(diff), unoccupied_timeout_s=60)
    sent = stub.UpdateSpace.await_args.args[0].space.settings
    assert (sent.name, sent.occupied_timeout_s, sent.unoccupied_timeout_s) == ("Den", 30, 60)

    diff = _room()
    diff.ClearField("controls")
    await client.set_space(Space.from_proto(diff), heat_setpoint_c=20)
    controls = stub.UpdateSpace.await_args.args[0].space.controls
    assert controls.hvac_mode == HVACMode.HEAT
    assert controls.cooling_temperature_setpoint_c == 25
    assert service.get_space.await_count == 2

    # Nothing is fetched for a room that has the block.
    await client.set_space(Space.from_proto(_room()), heat_setpoint_c=20)
    assert service.get_space.await_count == 2


async def test_writing_a_partial_indoor_unit_fetches_what_it_lacks() -> None:
    client, _, stub = _client(get_indoor_unit=IndoorUnit.from_proto(_unit()))
    partial = IndoorUnit.from_proto(hds.IndoorUnit(header=HEADER))
    await client.set_indoor_unit(partial, fan_speed=FanSpeed.LOW)
    sent = stub.UpdateIndoorUnit.await_args.args[0].indoor_unit
    assert sent.controls.led_color_code == 7
    await client.set_indoor_unit_settings(partial, fence_right_m=2)
    sent = stub.UpdateIndoorUnit.await_args.args[0].indoor_unit
    assert (sent.settings.name, sent.settings.presence_fence_left_m) == ("Head", 1.5)


async def test_a_block_the_server_has_not_got_either_can_be_written() -> None:
    bare = IndoorUnit.from_proto(hds.IndoorUnit(header=HEADER))
    client, _, stub = _client(get_indoor_unit=bare)
    await client.set_indoor_unit_settings(bare, fence_right_m=2)
    sent = stub.UpdateIndoorUnit.await_args.args[0].indoor_unit
    assert sent.settings.presence_fence_right_m == 2


async def test_the_service_refuses_to_write_placeholders() -> None:
    _, service, stub = _client()
    room = Space.from_proto(hds.Space(header=HEADER))
    unit = IndoorUnit.from_proto(hds.IndoorUnit(header=HEADER))
    dial = Controller.from_proto(hds.Controller(header=HEADER))
    with pytest.raises(ValueError, match="controls are unknown"):
        await service.update_space(room, mode=HVACMode.COOL)
    with pytest.raises(ValueError, match="settings are unknown"):
        await service.update_space_settings(room, occupied_timeout_s=1)
    with pytest.raises(ValueError, match="controls are unknown"):
        await service.update_indoor_unit(unit, led_brightness=1)
    with pytest.raises(ValueError, match="settings are unknown"):
        await service.update_indoor_unit_settings(unit, fence_left_m=1)
    with pytest.raises(ValueError, match="settings are unknown"):
        await service.update_controller(dial, name="Hall")
    stub.UpdateSpace.assert_not_awaited()
    stub.UpdateIndoorUnit.assert_not_awaited()
    stub.UpdateController.assert_not_awaited()
    # Choosing the sensor sends only that, so it needs nothing else.
    await service.update_controller(dial, uses_dial_temperature=True)
    sent = stub.UpdateController.await_args.args[0].controller
    assert sent.controls.remote_sensor_control_mode == RemoteSensorControlMode.ENABLED
