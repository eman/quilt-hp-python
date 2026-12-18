"""HomeDatastoreService.

Async CRUD for spaces, IDUs, comfort settings, and schedules.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from typing import Any, Protocol, cast

import grpc.aio
from google.protobuf.timestamp_pb2 import Timestamp

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp._proto import quilt_hds_pb2_grpc as hds_grpc
from quilt_hp.const import DEFAULT_COOL_SETPOINT_C, DEFAULT_HEAT_SETPOINT_C
from quilt_hp.exceptions import QuiltError, QuiltNotFoundError
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.controller import Controller
from quilt_hp.models.enums import ComfortSettingType, FanSpeed, HVACMode, LouverMode
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.outdoor_unit import OutdoorUnit
from quilt_hp.models.qsm import QuiltSmartModule
from quilt_hp.models.schedule import ScheduleDay, ScheduleEvent, ScheduleWeek, ScheduleWeekDay
from quilt_hp.models.sensor import ControllerRemoteSensor, RemoteSensor
from quilt_hp.models.software_update import SoftwareUpdateInfo
from quilt_hp.models.space import Space
from quilt_hp.models.system import SystemSnapshot
from quilt_hp.services import grpc_call

logger = logging.getLogger(__name__)


class _HomeDatastoreServiceStub(Protocol):
    async def GetHomeDatastoreSystem(
        self, request: hds.GetHomeDatastoreSystemRequest
    ) -> object: ...
    async def UpdateSpace(self, request: hds.UpdateSpaceRequest) -> object: ...
    async def UpdateIndoorUnit(self, request: hds.UpdateIndoorUnitRequest) -> object: ...
    async def UpdateComfortSetting(self, request: hds.UpdateComfortSettingRequest) -> object: ...
    async def CreateScheduleDay(self, request: hds.CreateScheduleDayRequest) -> object: ...
    async def CreateScheduleWeek(self, request: hds.CreateScheduleWeekRequest) -> object: ...
    async def UpdateScheduleWeek(self, request: hds.UpdateScheduleWeekRequest) -> object: ...
    async def DeleteScheduleDay(self, request: hds.DeleteScheduleDayRequest) -> object: ...
    async def GetScheduleDay(self, request: hds.GetScheduleDayRequest) -> hds.ScheduleDay: ...
    async def UpdateScheduleDay(self, request: hds.UpdateScheduleDayRequest) -> object: ...
    async def DeleteScheduleWeek(self, request: hds.DeleteScheduleWeekRequest) -> object: ...
    async def UpdateLocation(self, request: hds.UpdateLocationRequest) -> object: ...
    async def UpdateController(self, request: hds.UpdateControllerRequest) -> object: ...


def _now_ts() -> Timestamp:
    ts = Timestamp()
    ts.FromSeconds(int(time.time()))
    return ts


def _to_wire_schedule_event(event: ScheduleEvent | hds.ScheduleEvent) -> hds.ScheduleEvent:
    if isinstance(event, hds.ScheduleEvent):
        return event

    def extra(name: str) -> Any:
        # Objects that only have ScheduleEvent's required attributes are accepted too.
        return getattr(event, name, 0)

    return hds.ScheduleEvent(
        start_s=event.start_s,
        comfort_setting_id=event.comfort_setting_id,
        hvac_mode=cast("hds.HVACMode.ValueType", event.hvac_mode or extra("unknown_hvac_mode")),
        heating_temperature_setpoint_c=event.heating_setpoint_c,
        cooling_temperature_setpoint_c=event.cooling_setpoint_c,
        precondition=event.precondition,
        fan_speed_mode=extra("fan_speed_mode_raw"),
        fan_speed_percent=extra("fan_speed_percent_raw"),
        louver_mode=extra("louver_mode_raw"),
        louver_fixed_position=extra("louver_fixed_position"),
        schedule_execution=extra("schedule_execution_raw"),
    )


def _to_wire_schedule_week_day(
    day: ScheduleWeekDay | hds.ScheduleWeekDay,
) -> hds.ScheduleWeekDay:
    if isinstance(day, hds.ScheduleWeekDay):
        return day
    return hds.ScheduleWeekDay(
        weekday=cast("hds.Weekday.ValueType", day.weekday),
        day_id=day.day_id,
    )


class HomeDatastoreService:
    """Async wrapper for HomeDatastoreService gRPC methods."""

    def __init__(self, channel: grpc.aio.Channel) -> None:
        factory = cast(
            "Callable[[grpc.aio.Channel], _HomeDatastoreServiceStub]",
            hds_grpc.HomeDatastoreServiceStub,
        )
        self._stub: _HomeDatastoreServiceStub = factory(channel)
        # update_schedule_day reads before it writes; overlapping calls would undo each other.
        self._schedule_day_lock = asyncio.Lock()

    async def get_system(self, system_id: str) -> SystemSnapshot:
        """Fetch a full system snapshot."""
        logger.debug("RPC GetHomeDatastoreSystem system_id=%s", system_id)
        try:
            async with grpc_call("GetHomeDatastoreSystem"):
                snap = await self._stub.GetHomeDatastoreSystem(
                    hds.GetHomeDatastoreSystemRequest(system_id=system_id)
                )
        except QuiltNotFoundError as exc:
            raise QuiltNotFoundError(f"System {system_id} not found") from exc
        return SystemSnapshot.from_proto(snap)

    async def get_system_version(self, system_id: str) -> int | None:
        """Fetch only the system's ``metadata.version`` (a ~14-byte response).

        The version is an epoch-nanosecond timestamp that advances whenever controls,
        settings or configuration are written (including automatic writes such as auto-away
        switching a comfort setting). Telemetry changes do not advance it. Compare against
        ``SystemSnapshot.version`` to tell whether a snapshot's configuration is stale.
        """
        request = hds.GetHomeDatastoreSystemRequest(system_id=system_id)
        request.field_mask.paths.append("metadata")
        async with grpc_call("GetHomeDatastoreSystem"):
            reply = cast("Any", await self._stub.GetHomeDatastoreSystem(request))
        return int(reply.metadata.version) or None

    # --- single-object fetches -------------------------------------------------------------
    # The server implements Get/List for every entity; the Quilt app uses only a few. A Get
    # returns the object without hardware attributes (model_sku, serial_number, firmware) and,
    # for spaces, without comfort-setting enrichment — merge it into a snapshot with
    # ``snapshot.apply_*`` to keep those.

    async def _get_object(self, method: str, object_id: str, build: Callable[[Any], Any]) -> Any:
        request_cls = getattr(hds, f"{method}Request")
        logger.debug("RPC %s object_id=%s", method, object_id)
        try:
            async with grpc_call(method):
                reply = await getattr(self._stub, method)(request_cls(object_id=object_id))
        except QuiltError as exc:
            # The server answers PERMISSION_DENIED (not NOT_FOUND) for an id that does not exist
            # as well as for one that is not the user's (verified live 2026-10-05), so both mean
            # "no such object visible to you".
            if isinstance(exc.__cause__, grpc.aio.AioRpcError) and (
                exc.__cause__.code() == grpc.StatusCode.PERMISSION_DENIED
            ):
                raise QuiltNotFoundError(f"{method}: object {object_id} not found") from exc
            raise
        return build(reply)

    async def _list_objects(
        self, method: str, system_id: str, build: Callable[[Any], Any]
    ) -> list[Any]:
        request_cls = getattr(hds, f"{method}Request")
        logger.debug("RPC %s system_id=%s", method, system_id)
        async with grpc_call(method):
            reply = await getattr(self._stub, method)(
                request_cls(filter=f'header.system_id="{system_id}"')
            )
        items = getattr(reply, reply.DESCRIPTOR.fields[0].name)
        return [build(item) for item in items]

    async def get_space(self, space_id: str) -> Space:
        """Fetch one space."""
        return cast("Space", await self._get_object("GetSpace", space_id, Space.from_proto))

    async def get_indoor_unit(self, indoor_unit_id: str) -> IndoorUnit:
        """Fetch one indoor unit (hardware fields are None; see above)."""
        return cast(
            "IndoorUnit",
            await self._get_object("GetIndoorUnit", indoor_unit_id, IndoorUnit.from_proto),
        )

    async def get_outdoor_unit(self, outdoor_unit_id: str) -> OutdoorUnit:
        """Fetch one outdoor unit (hardware fields are None; see above)."""
        return cast(
            "OutdoorUnit",
            await self._get_object("GetOutdoorUnit", outdoor_unit_id, OutdoorUnit.from_proto),
        )

    async def get_controller(self, controller_id: str) -> Controller:
        """Fetch one controller (Dial); hardware fields are None (see above)."""
        return cast(
            "Controller",
            await self._get_object("GetController", controller_id, Controller.from_proto),
        )

    async def get_quilt_smart_module(self, qsm_id: str) -> QuiltSmartModule:
        """Fetch one Quilt Smart Module."""
        return cast(
            "QuiltSmartModule",
            await self._get_object("GetQuiltSmartModule", qsm_id, QuiltSmartModule.from_proto),
        )

    async def get_remote_sensor(self, sensor_id: str) -> RemoteSensor:
        """Fetch one remote sensor."""
        return cast(
            "RemoteSensor",
            await self._get_object("GetRemoteSensor", sensor_id, RemoteSensor.from_proto),
        )

    async def get_controller_remote_sensor(self, sensor_id: str) -> ControllerRemoteSensor:
        """Fetch one Dial-paired remote sensor."""
        return cast(
            "ControllerRemoteSensor",
            await self._get_object(
                "GetControllerRemoteSensor", sensor_id, ControllerRemoteSensor.from_proto
            ),
        )

    async def get_comfort_setting(self, comfort_setting_id: str) -> ComfortSetting:
        """Fetch one comfort setting."""
        return cast(
            "ComfortSetting",
            await self._get_object(
                "GetComfortSetting", comfort_setting_id, ComfortSetting.from_proto
            ),
        )

    async def get_schedule_day(self, schedule_day_id: str) -> ScheduleDay:
        """Fetch one schedule day."""
        return cast(
            "ScheduleDay",
            await self._get_object("GetScheduleDay", schedule_day_id, ScheduleDay.from_proto),
        )

    async def get_schedule_week(self, schedule_week_id: str) -> ScheduleWeek:
        """Fetch one schedule week."""
        return cast(
            "ScheduleWeek",
            await self._get_object("GetScheduleWeek", schedule_week_id, ScheduleWeek.from_proto),
        )

    async def get_software_update_info(self, info_id: str) -> SoftwareUpdateInfo:
        """Fetch one software-update record."""
        return cast(
            "SoftwareUpdateInfo",
            await self._get_object(
                "GetSoftwareUpdateInfo", info_id, SoftwareUpdateInfo.from_proto
            ),
        )

    async def list_spaces(self, system_id: str) -> list[Space]:
        """List a system's spaces (including the root space) without fetching a snapshot."""
        return await self._list_objects("ListSpaces", system_id, Space.from_proto)

    async def list_indoor_units(self, system_id: str) -> list[IndoorUnit]:
        """List a system's indoor units (hardware fields are None)."""
        return await self._list_objects("ListIndoorUnits", system_id, IndoorUnit.from_proto)

    async def list_outdoor_units(self, system_id: str) -> list[OutdoorUnit]:
        """List a system's outdoor units (hardware fields are None)."""
        return await self._list_objects("ListOutdoorUnits", system_id, OutdoorUnit.from_proto)

    async def list_controllers(self, system_id: str) -> list[Controller]:
        """List a system's controllers (hardware fields are None)."""
        return await self._list_objects("ListControllers", system_id, Controller.from_proto)

    async def list_quilt_smart_modules(self, system_id: str) -> list[QuiltSmartModule]:
        """List a system's Quilt Smart Modules."""
        return await self._list_objects(
            "ListQuiltSmartModules", system_id, QuiltSmartModule.from_proto
        )

    async def list_comfort_settings(self, system_id: str) -> list[ComfortSetting]:
        """List a system's comfort settings."""
        return await self._list_objects(
            "ListComfortSettings", system_id, ComfortSetting.from_proto
        )

    async def list_schedule_days(self, system_id: str) -> list[ScheduleDay]:
        """List a system's schedule days."""
        return await self._list_objects("ListScheduleDays", system_id, ScheduleDay.from_proto)

    async def list_schedule_weeks(self, system_id: str) -> list[ScheduleWeek]:
        """List a system's schedule weeks."""
        return await self._list_objects("ListScheduleWeeks", system_id, ScheduleWeek.from_proto)

    async def update_space(
        self,
        snapshot_space: Space,
        *,
        mode: HVACMode | None = None,
        heat_setpoint_c: float | None = None,
        cool_setpoint_c: float | None = None,
        active_preset: ComfortSetting | None = None,
        presets: Sequence[ComfortSetting] | None = None,
    ) -> Space:
        """Update a space's HVAC mode and/or setpoints.

        Follows the app's setpoint routing rules:
        - temperature_setpoint_c = mode-relevant setpoint
        - Both heating/cooling setpoints are always sent

        STANDBY semantics:
        When mode=STANDBY is explicitly requested the comfort-setting association
            is cleared (empty id, override=NONE). This produces plain OFF —
            the room stays off regardless of occupancy. Sending the existing
            comfort_setting_id when going to STANDBY would preserve an AWAY
            setting and the room would still reactivate on occupancy. Other
            edits keep the room's comfort setting, also while it is in Standby.

        Turning on from Standby:
        A room in Standby stores the 8 °C / 40 °C placeholders as its setpoints.
            Echoing them would turn the room on with an 8 °C heating or 40 °C
            cooling target, so when a room with those placeholders is switched to
            another mode, setpoints not given come from ``active_preset`` (the
            room's Active comfort setting), or else ``DEFAULT_HEAT_SETPOINT_C`` /
            ``DEFAULT_COOL_SETPOINT_C``.

        The room's preset follows its mode:
        The app and the Dial show the comfort preset a room is linked to, not the
            room's own mode. So when ``mode`` turns the room on (anything but STANDBY)
            and the linked preset has a different mode, the room is linked to its
            Active preset if that has the new mode, or else to no preset. A room left
            heating on its Off preset showed as Off and could not be turned off from
            the app or the Dial. ``presets`` (the room's comfort settings) or
            ``active_preset`` tells which preset is which; a room that is on and linked
            to a preset neither lists keeps it. No preset is changed; ``QuiltClient.apply_mode``
            writes the mode into the preset instead, as the app does.

        Raises:
            ValueError: if a setpoint is given for DRY mode, which has none.
        """
        c = snapshot_space.controls
        mode_enum = mode if mode is not None else c.hvac_mode
        if mode_enum == HVACMode.DRY and (
            heat_setpoint_c is not None or cool_setpoint_c is not None
        ):
            raise ValueError("Dry mode has no setpoint; set the mode to heat, cool or auto first.")
        mode_val = mode_enum.value or c.unknown_hvac_mode
        heat = c.heating_setpoint_c
        cool = c.cooling_setpoint_c
        cs_id = c.comfort_setting_id
        known = list(presets) if presets is not None else []
        if active_preset is None:
            active_preset = next(
                (cs for cs in known if cs.type == ComfortSettingType.ACTIVE), None
            )
        elif all(cs.id != active_preset.id for cs in known):
            known.append(active_preset)
        if mode_enum != HVACMode.STANDBY and c.has_standby_sentinel_setpoints:
            heat, cool = DEFAULT_HEAT_SETPOINT_C, DEFAULT_COOL_SETPOINT_C
            if active_preset is not None and not active_preset.has_placeholder_setpoints:
                heat = active_preset.heating_setpoint_c
                cool = active_preset.cooling_setpoint_c
        if mode is not None and mode != HVACMode.STANDBY and known:
            linked = next((cs for cs in known if cs.id == cs_id), None)
            # A room holding the Standby placeholders is on an off preset, known or not.
            unknown = linked is None and cs_id and not c.has_standby_sentinel_setpoints
            if unknown or (linked is not None and linked.hvac_mode == mode):
                pass  # a preset not listed, or one that already has this mode
            elif active_preset is not None and active_preset.hvac_mode == mode:
                cs_id = active_preset.id
            else:
                cs_id = ""
        if heat_setpoint_c is not None:
            heat = heat_setpoint_c
        if cool_setpoint_c is not None:
            cool = cool_setpoint_c

        # AUTO mode: enforce cool - heat >= 2.5°C
        if mode_enum == HVACMode.AUTO and cool - heat < 2.5:
            cool = heat + 2.5

        # Mode-relevant setpoint routing.
        # DRY mode has no user-configurable setpoint; omit setpoint fields entirely.
        temp_setpoint = heat if mode_enum == HVACMode.HEAT else cool

        # Setting to STANDBY explicitly means "turn off" — clear the comfort
        # setting so occupancy cannot reactivate the room (i.e. not AWAY mode).
        if mode == HVACMode.STANDBY:
            cs_id = ""
            cs_override = hds.COMFORT_SETTING_OVERRIDE_NONE
        else:
            cs_override = hds.COMFORT_SETTING_OVERRIDE_UNTIL_NEXT_SCHEDULE

        controls_kwargs: dict[str, object] = {
            "hvac_mode": cast("hds.HVACMode.ValueType", mode_val),
            "updated_ts": _now_ts(),
            "comfort_setting_override": cs_override,
            "comfort_setting_id_string": cs_id,
        }
        if mode is None:
            controls_kwargs["boost_mode"] = c.boost_mode.value or c.unknown_boost_mode
        if mode_enum != HVACMode.DRY:
            controls_kwargs["temperature_setpoint_c"] = temp_setpoint
            controls_kwargs["heating_temperature_setpoint_c"] = heat
            controls_kwargs["cooling_temperature_setpoint_c"] = cool

        diff = hds.Space(
            header=hds.EntityMetadata(
                object_id=snapshot_space.id,
                system_id=snapshot_space.system_id,
            ),
            controls=hds.SpaceControls(**controls_kwargs),  # type: ignore[arg-type]
        )
        logger.debug(
            "RPC UpdateSpace space_id=%s system_id=%s", snapshot_space.id, snapshot_space.system_id
        )
        async with grpc_call("UpdateSpace"):
            result = await self._stub.UpdateSpace(hds.UpdateSpaceRequest(space=diff))
        return Space.from_proto(result)

    async def update_space_settings(
        self,
        snapshot_space: Space,
        *,
        unoccupied_timeout_s: float | None = None,
        occupied_timeout_s: float | None = None,
    ) -> Space:
        """Update a space's auto-away / auto-return timeouts.

        Sends a sparse UpdateSpace diff containing only the ``settings`` block.
        All current settings fields are echoed back to avoid the server clearing
        fields that are absent from a partial proto (name, timezone, etc.).
        """
        s = snapshot_space.settings
        diff = hds.Space(
            header=hds.EntityMetadata(
                object_id=snapshot_space.id,
                system_id=snapshot_space.system_id,
            ),
            settings=hds.SpaceSettings(
                name=s.name,
                timezone=s.timezone,
                description=s.description,
                hvac_controller_type=cast(
                    "hds.HvacControllerType.ValueType",
                    s.hvac_controller_type.value or s.unknown_hvac_controller_type,
                ),
                occupied_timeout_s=(
                    occupied_timeout_s if occupied_timeout_s is not None else s.occupied_timeout_s
                ),
                unoccupied_timeout_s=(
                    unoccupied_timeout_s
                    if unoccupied_timeout_s is not None
                    else s.unoccupied_timeout_s
                ),
                occupancy=cast(
                    "hds.OccupancyMode.ValueType",
                    s.occupancy_mode.value or s.unknown_occupancy_mode,
                ),
                safety_heating=cast(
                    "hds.SafetyHeatingMode.ValueType",
                    s.safety_heating.value or s.unknown_safety_heating,
                ),
                updated_ts=_now_ts(),
            ),
        )
        logger.debug(
            "RPC UpdateSpace settings space_id=%s system_id=%s",
            snapshot_space.id,
            snapshot_space.system_id,
        )
        async with grpc_call("UpdateSpace settings"):
            result = await self._stub.UpdateSpace(hds.UpdateSpaceRequest(space=diff))
        return Space.from_proto(result)

    async def update_controller(
        self,
        controller: Controller,
        *,
        name: str | None = None,
        uses_dial_temperature: bool | None = None,
    ) -> Controller:
        """Rename a Dial and/or choose whether the room is controlled to its temperature.

        Sends a sparse UpdateController diff with only the blocks being changed. The sensor
        switch is the diff the app sends (header + ``controls``). A rename sends ``settings``
        with the current description echoed, as for the other settings updates, so it needs a
        ``Controller`` whose settings are known (``description`` not None).
        """
        if name is None and uses_dial_temperature is None:
            raise ValueError("Give a name, uses_dial_temperature, or both.")
        diff = hds.Controller(
            header=hds.EntityMetadata(object_id=controller.id, system_id=controller.system_id)
        )
        if name is not None:
            if not name.strip():
                raise ValueError("A Dial's name can't be empty.")
            if controller.description is None:
                raise ValueError(
                    "This Dial's settings are unknown (a partial update?); fetch it first so "
                    "renaming doesn't erase its description."
                )
            diff.settings.CopyFrom(
                hds.ControllerSettings(
                    name=name.strip(),
                    description=controller.description,
                    updated_ts=_now_ts(),
                )
            )
        if uses_dial_temperature is not None:
            mode = (
                hds.REMOTE_SENSOR_CONTROL_MODE_ENABLED
                if uses_dial_temperature
                else hds.REMOTE_SENSOR_CONTROL_MODE_DISABLED
            )
            diff.controls.CopyFrom(
                hds.ControllerControls(updated_ts=_now_ts(), remote_sensor_control_mode=mode)
            )
        logger.debug(
            "RPC UpdateController controller_id=%s system_id=%s",
            controller.id,
            controller.system_id,
        )
        async with grpc_call("UpdateController"):
            result = await self._stub.UpdateController(
                hds.UpdateControllerRequest(controller=diff)
            )
        return Controller.from_proto(result)

    async def update_indoor_unit(
        self,
        idu: IndoorUnit,
        *,
        fan_speed: FanSpeed | None = None,
        louver_mode: LouverMode | None = None,
        louver_position: float | None = None,
        led_color_code: int | None = None,
        led_brightness: float | None = None,
        led_animation: int | None = None,
    ) -> IndoorUnit:
        """Update indoor unit controls (fan, louver, LED)."""
        c = idu.controls
        if fan_speed is not None:
            fan_mode_val, fan_pct = fan_speed.to_wire()
        elif c.fan_speed_mode_raw or c.fan_speed == FanSpeed.AUTO:
            # Raw, because an unspecified mode (0) also reads as AUTO.
            fan_mode_val, fan_pct = c.fan_speed_mode_raw, c.fan_speed_percent_raw
        else:
            fan_mode_val, fan_pct = c.fan_speed.to_wire()
        # Without this, changing the fan would drop an explicit OFF and the light, whose
        # brightness is kept while off, would count as on. A light change leaves it unset, so
        # that the new colour and brightness decide.
        changes_light = not (led_color_code is None and led_brightness is None)
        led_state = 0 if changes_light else c.led_state.value or c.unknown_led_state
        diff = hds.IndoorUnit(
            header=hds.EntityMetadata(
                object_id=idu.id,
                system_id=idu.system_id,
            ),
            controls=hds.IndoorUnitControls(
                updated_ts=_now_ts(),
                fan_speed_mode=cast("hds.FanSpeedMode.ValueType", fan_mode_val),
                fan_speed_percent=fan_pct,
                louver_mode=cast(
                    "hds.IndoorUnitLouverMode.ValueType",
                    louver_mode.value
                    if louver_mode is not None
                    else c.louver_mode.value or c.unknown_louver_mode,
                ),
                louver_fixed_position=(
                    louver_position if louver_position is not None else c.louver_fixed_position
                ),
                led_color_code=led_color_code if led_color_code is not None else c.led_color_code,
                led_color_brightness_percent=(
                    led_brightness if led_brightness is not None else c.led_brightness
                ),
                led_state=cast("hds.LightState.ValueType", led_state),
                led_animation=cast(
                    "hds.LightAnimation.ValueType",
                    led_animation
                    if led_animation is not None
                    else c.led_animation or c.unknown_led_animation,
                ),
            ),
        )
        logger.debug("RPC UpdateIndoorUnit indoor_unit_id=%s system_id=%s", idu.id, idu.system_id)
        async with grpc_call("UpdateIndoorUnit"):
            result = await self._stub.UpdateIndoorUnit(
                hds.UpdateIndoorUnitRequest(indoor_unit=diff)
            )
        return IndoorUnit.from_proto(result)

    async def update_indoor_unit_settings(
        self,
        idu: IndoorUnit,
        *,
        fence_left_m: float | None = None,
        fence_right_m: float | None = None,
        fence_forward_m: float | None = None,
        radar_height_m: float | None = None,
        light_brightness_default: float | None = None,
    ) -> IndoorUnit:
        """Update indoor unit settings.

        Includes presence fence geometry and default brightness.
        """
        st = idu.settings
        diff = hds.IndoorUnit(
            header=hds.EntityMetadata(
                object_id=idu.id,
                system_id=idu.system_id,
            ),
            settings=hds.IndoorUnitSettings(
                updated_ts=_now_ts(),
                name=st.name,
                description=st.description,
                assigned_outdoor_unit_terminal_port=cast(
                    "hds.AssignedOutdoorUnitTerminalPort.ValueType", st.outdoor_unit_port_raw
                ),
                light_brightness_default_percent=(
                    light_brightness_default
                    if light_brightness_default is not None
                    else st.light_brightness_default_percent
                ),
                presence_fence_left_m=(
                    fence_left_m if fence_left_m is not None else st.presence_fence_left_m
                ),
                presence_fence_right_m=(
                    fence_right_m if fence_right_m is not None else st.presence_fence_right_m
                ),
                presence_fence_forward_m=(
                    fence_forward_m if fence_forward_m is not None else st.presence_fence_forward_m
                ),
                radar_sensor_distance_from_floor_m=(
                    radar_height_m
                    if radar_height_m is not None
                    else st.radar_sensor_distance_from_floor_m
                ),
            ),
        )
        logger.debug(
            "RPC UpdateIndoorUnit settings indoor_unit_id=%s system_id=%s", idu.id, idu.system_id
        )
        async with grpc_call("UpdateIndoorUnit settings"):
            result = await self._stub.UpdateIndoorUnit(
                hds.UpdateIndoorUnitRequest(indoor_unit=diff)
            )
        return IndoorUnit.from_proto(result)

    async def update_comfort_setting(
        self,
        setting: ComfortSetting,
        *,
        name: str | None = None,
        hvac_mode: HVACMode | None = None,
        heat_setpoint_c: float | None = None,
        cool_setpoint_c: float | None = None,
        fan_speed: FanSpeed | None = None,
    ) -> ComfortSetting:
        """Update a comfort setting preset."""
        if fan_speed is not None:
            fan_mode_val, fan_pct = fan_speed.to_wire()
        else:
            # Echo the raw wire values back: from_wire cannot distinguish
            # "absent" (mode 0) from an explicit AUTO (mode 1), so re-encoding
            # via the FanSpeed enum would convert absent into an AUTO write.
            fan_mode_val, fan_pct = setting.fan_speed_mode_raw, setting.fan_speed_percent_raw
        diff = hds.ComfortSetting(
            header=hds.EntityMetadata(
                object_id=setting.id,
                system_id=setting.system_id,
            ),
            attributes=hds.ComfortSettingAttributes(
                updated_ts=_now_ts(),
                name=name if name is not None else setting.name,
                heating_temperature_setpoint_c=(
                    heat_setpoint_c if heat_setpoint_c is not None else setting.heating_setpoint_c
                ),
                cooling_temperature_setpoint_c=(
                    cool_setpoint_c if cool_setpoint_c is not None else setting.cooling_setpoint_c
                ),
                hvac_mode=cast(
                    "hds.HVACMode.ValueType",
                    hvac_mode.value
                    if hvac_mode is not None
                    else setting.hvac_mode.value or setting.unknown_hvac_mode,
                ),
                fan_speed_mode=cast("hds.FanSpeedMode.ValueType", fan_mode_val),
                fan_speed_percent=fan_pct,
                louver_mode=cast(
                    "hds.IndoorUnitLouverMode.ValueType",
                    setting.louver_mode.value or setting.unknown_louver_mode,
                ),
                louver_fixed_position=setting.louver_fixed_position,
                type=cast(
                    "hds.ComfortSettingType.ValueType", setting.type.value or setting.unknown_type
                ),
            ),
        )
        logger.debug(
            "RPC UpdateComfortSetting comfort_setting_id=%s system_id=%s",
            setting.id,
            setting.system_id,
        )
        async with grpc_call("UpdateComfortSetting"):
            result = await self._stub.UpdateComfortSetting(
                hds.UpdateComfortSettingRequest(comfort_setting=diff)
            )
        return ComfortSetting.from_proto(result)

    async def create_schedule_day(
        self,
        system_id: str,
        space_id: str,
        name: str,
        events: Sequence[ScheduleEvent | hds.ScheduleEvent],
    ) -> ScheduleDay:
        """Create a new schedule day program for a space."""
        wire_events = [_to_wire_schedule_event(event) for event in events]
        diff = hds.ScheduleDay(
            header=hds.EntityMetadata(system_id=system_id),
            attributes=hds.ScheduleDayAttributes(name=name),
            relationships=hds.ScheduleDayRelationships(space_id=space_id),
            events=wire_events,
        )
        logger.debug("RPC CreateScheduleDay system_id=%s space_id=%s", system_id, space_id)
        async with grpc_call("CreateScheduleDay"):
            result = await self._stub.CreateScheduleDay(
                hds.CreateScheduleDayRequest(schedule_day=diff)
            )
        return ScheduleDay.from_proto(result)

    async def create_schedule_week(
        self,
        system_id: str,
        space_id: str,
        days: Sequence[ScheduleWeekDay | hds.ScheduleWeekDay] | None = None,
    ) -> ScheduleWeek:
        """Create a new schedule week for a space."""
        wire_days = [_to_wire_schedule_week_day(day) for day in (days or [])]
        diff = hds.ScheduleWeek(
            header=hds.EntityMetadata(system_id=system_id),
            relationships=hds.ScheduleWeekRelationships(space_id=space_id),
            days=wire_days,
        )
        logger.debug("RPC CreateScheduleWeek system_id=%s space_id=%s", system_id, space_id)
        async with grpc_call("CreateScheduleWeek"):
            result = await self._stub.CreateScheduleWeek(
                hds.CreateScheduleWeekRequest(schedule_week=diff)
            )
        return ScheduleWeek.from_proto(result)

    async def update_schedule_week(
        self,
        schedule_week_id: str,
        system_id: str,
        space_id: str,
        days: Sequence[ScheduleWeekDay | hds.ScheduleWeekDay],
    ) -> ScheduleWeek:
        """Update an existing schedule week."""
        wire_days = [_to_wire_schedule_week_day(day) for day in days]
        diff = hds.ScheduleWeek(
            header=hds.EntityMetadata(
                object_id=schedule_week_id,
                system_id=system_id,
            ),
            relationships=hds.ScheduleWeekRelationships(space_id=space_id),
            days=wire_days,
        )
        logger.debug(
            "RPC UpdateScheduleWeek schedule_week_id=%s system_id=%s space_id=%s",
            schedule_week_id,
            system_id,
            space_id,
        )
        async with grpc_call("UpdateScheduleWeek"):
            result = await self._stub.UpdateScheduleWeek(
                hds.UpdateScheduleWeekRequest(schedule_week=diff)
            )
        return ScheduleWeek.from_proto(result)

    async def delete_schedule_day(self, schedule_day_id: str) -> None:
        """Delete a schedule day program."""
        logger.debug("RPC DeleteScheduleDay schedule_day_id=%s", schedule_day_id)
        async with grpc_call("DeleteScheduleDay"):
            await self._stub.DeleteScheduleDay(
                hds.DeleteScheduleDayRequest(object_id=schedule_day_id)
            )

    async def update_schedule_day(
        self,
        schedule_day_id: str,
        system_id: str,
        space_id: str,
        name: str | None = None,
        events: Sequence[ScheduleEvent | hds.ScheduleEvent] | None = None,
    ) -> ScheduleDay:
        """Update an existing schedule day (name and/or events).

        The server clears event lists that an update leaves out, so this reads the stored day
        first and sends back whatever isn't being changed, including its light events.
        """
        async with self._schedule_day_lock:
            logger.debug("RPC GetScheduleDay schedule_day_id=%s", schedule_day_id)
            async with grpc_call("GetScheduleDay"):
                current = await self._stub.GetScheduleDay(
                    hds.GetScheduleDayRequest(object_id=schedule_day_id)
                )
            diff = hds.ScheduleDay(
                header=hds.EntityMetadata(
                    object_id=schedule_day_id,
                    system_id=system_id,
                ),
                attributes=hds.ScheduleDayAttributes(
                    name=name if name is not None else current.attributes.name
                ),
                relationships=hds.ScheduleDayRelationships(space_id=space_id),
                events=(
                    [_to_wire_schedule_event(event) for event in events]
                    if events is not None
                    else current.events
                ),
                led_events=current.led_events,
            )
            logger.debug(
                "RPC UpdateScheduleDay schedule_day_id=%s system_id=%s space_id=%s",
                schedule_day_id,
                system_id,
                space_id,
            )
            async with grpc_call("UpdateScheduleDay"):
                result = await self._stub.UpdateScheduleDay(
                    hds.UpdateScheduleDayRequest(schedule_day=diff)
                )
        return ScheduleDay.from_proto(result)

    async def delete_schedule_week(self, schedule_week_id: str) -> None:
        """Delete a schedule week.

        The Quilt app never calls ``DeleteScheduleWeek``, but the server implements it.
        """
        logger.debug("RPC DeleteScheduleWeek schedule_week_id=%s", schedule_week_id)
        async with grpc_call("DeleteScheduleWeek"):
            await self._stub.DeleteScheduleWeek(
                hds.DeleteScheduleWeekRequest(object_id=schedule_week_id)
            )

    async def update_location_schedule_execution(
        self,
        location_id: str,
        system_id: str,
        paused: bool,
    ) -> None:
        """Pause or resume all schedules for a location (global switch).

        Args:
            paused: True to pause all schedules, False to resume.
        """
        execution = hds.SCHEDULE_EXECUTION_PAUSED if paused else hds.SCHEDULE_EXECUTION_RUNNING
        diff = hds.Location(
            header=hds.EntityMetadata(
                object_id=location_id,
                system_id=system_id,
            ),
            controls=hds.LocationControls(schedule_execution=execution),
        )
        logger.debug("RPC UpdateLocation location_id=%s system_id=%s", location_id, system_id)
        async with grpc_call("UpdateLocation"):
            await self._stub.UpdateLocation(hds.UpdateLocationRequest(location=diff))
