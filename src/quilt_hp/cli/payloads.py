"""The CLI's JSON output: plain dicts built from a snapshot, with no printing."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol

from quilt_hp.models.enums import OccupancyState
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.system import SystemSnapshot


class _EntityWithId(Protocol):
    id: str


def _space_name_by_id(snap: SystemSnapshot) -> dict[str, str]:
    return {space.id: space.name for space in snap.spaces}


def _occupancy_name(value: int | None) -> str | None:
    """Occupancy proto value as an enum name (None when unknown, e.g. the IDU is offline)."""
    if value is None:
        return None
    try:
        return OccupancyState(value).name
    except ValueError:
        return OccupancyState.UNSPECIFIED.name


def _reported[T](idu: IndoorUnit, value: T) -> T | None:
    """``value`` from an indoor unit's state, or None if the unit never reported one."""
    return value if idu.state.updated_at is not None else None


def snapshot_payload(snap: SystemSnapshot) -> dict[str, Any]:
    """Everything ``quilt info`` reports."""
    space_names = _space_name_by_id(snap)
    update_refs: dict[str, list[str]] = {}
    update_links: list[tuple[str, str, Sequence[_EntityWithId]]] = [
        ("indoor_unit", "software_update_info_id", snap.indoor_units),
        ("indoor_unit", "firmware_update_info_id", snap.indoor_units),
        ("outdoor_unit", "firmware_update_info_id", snap.outdoor_units),
        ("controller", "software_update_info_id", snap.controllers),
        ("controller", "firmware_update_info_id", snap.controllers),
        ("qsm", "software_update_info_id", snap.quilt_smart_modules),
        ("qsm", "firmware_update_info_id", snap.quilt_smart_modules),
    ]
    for entity_type, field_name, entities in update_links:
        for entity in entities:
            update_id = getattr(entity, field_name, None)
            if not update_id:
                continue
            update_refs.setdefault(update_id, []).append(f"{entity_type}:{entity.id}")

    return {
        "timezone": snap.timezone,
        # metadata.version: epoch-ns of the last controls/settings/configuration write
        "version": snap.version,
        "version_at": snap.version_at.isoformat() if snap.version_at else None,
        "spaces": [
            {
                "id": s.id,
                "name": s.name,
                "parent_space_id": s.parent_space_id,
                "is_room": s.is_room,
                "controls": {
                    "hvac_mode": s.controls.hvac_mode.name,
                    "temperature_setpoint_c": s.controls.temperature_setpoint_c,
                    "cooling_setpoint_c": s.controls.cooling_setpoint_c,
                    "heating_setpoint_c": s.controls.heating_setpoint_c,
                    "display_setpoint": s.controls.display_setpoint,
                    "comfort_setting_id": s.controls.comfort_setting_id,
                },
                "state": {
                    "ambient_temperature_c": s.state.ambient_temperature_c,
                    "setpoint_c": s.state.setpoint_c,
                    "hvac_state": s.state.hvac_state.name,
                    "comfort_setting_id": s.state.comfort_setting_id,
                },
                "occupancy_state": s.occupancy_state.name
                if s.occupancy_state is not None
                else None,
            }
            for s in snap.spaces
        ],
        "indoor_units": [
            {
                "id": idu.id,
                "space_id": idu.space_id,
                "space_name": space_names.get(idu.space_id),
                "outdoor_unit_id": idu.outdoor_unit_id,
                "qsm_id": idu.qsm_id,
                "hardware_id": idu.hardware_id,
                "firmware_update_info_id": idu.firmware_update_info_id,
                "controls": {
                    "fan_speed": idu.controls.fan_speed.name,
                    "louver_mode": idu.controls.louver_mode.name,
                    "led_on": idu.led_on,
                    "led_brightness": idu.controls.led_brightness,
                },
                "state": {
                    "hvac_mode": idu.state.hvac_mode.name,
                    "hvac_state": idu.state.hvac_state.name,
                    # A unit that has never reported its state reads 0 here: it's missing.
                    "ambient_temperature_c": _reported(idu, idu.state.ambient_temperature_c),
                    "ambient_humidity_percent": _reported(idu, idu.state.ambient_humidity_percent),
                    "temperature_setpoint_c": _reported(idu, idu.state.temperature_setpoint_c),
                },
                "performance_data": (
                    {
                        "coil_temperature_c": idu.performance_data.coil_temperature_c,
                        "actual_fan_speed_rpm": idu.performance_data.actual_fan_speed_rpm,
                    }
                    if idu.performance_data
                    else None
                ),
                "occupancy_state": _occupancy_name(idu.effective_occupancy_state),
                "dew_point_c": idu.dew_point_c,
                "unit_serial_number": idu.unit_serial_number,
                "smart_module_serial_number": idu.smart_module_serial_number,
                "manufactured_at": idu.manufactured_at.isoformat()
                if idu.manufactured_at
                else None,
                "odu_usage_fraction": (
                    idu.performance_metrics.odu_usage_fraction if idu.performance_metrics else None
                ),
                "under_test": idu.is_under_test,
                "test_mode": idu.effective_test_mode.name,
            }
            for idu in snap.indoor_units
        ],
        "outdoor_units": [
            {
                "id": odu.id,
                "space_id": odu.space_id,
                "space_name": space_names.get(odu.space_id),
                "model_sku": odu.model_sku,
                "serial_number": odu.serial_number,
                "port_count": odu.port_count,
                "manufactured_at": odu.manufactured_at.isoformat()
                if odu.manufactured_at
                else None,
                "firmware_version": odu.firmware_version,
                "firmware_update_info_id": odu.firmware_update_info_id,
                "performance_data": (
                    {
                        "compressor_frequency_hz": odu.performance_data.compressor_frequency_hz,
                        "ambient_temperature_c": odu.performance_data.ambient_temperature_c,
                        "coil_temperature_c": odu.performance_data.coil_temperature_c,
                    }
                    if odu.performance_data
                    else None
                ),
            }
            for odu in snap.outdoor_units
        ],
        "controllers": [
            {
                "id": ctrl.id,
                "space_id": ctrl.space_id,
                "space_name": space_names.get(ctrl.space_id),
                "name": ctrl.name,
                "ambient_temperature_c": ctrl.ambient_temperature_c,
                "raw_thermistor_c": ctrl.raw_thermistor_c,
                "encoder_temperature_c": ctrl.pcb_temperature_a_c,
                "soc_temperature_c": ctrl.pcb_temperature_b_c,
                "main_board_temperature_c": ctrl.main_board_temperature_c,
                "power_board_temperature_c": ctrl.power_board_temperature_c,
                "remote_sensor_mode": ctrl.remote_sensor_mode.name,
                "local_comms_health": ctrl.local_comms_health.name,
                "is_online": ctrl.is_online,
                "view_state": ctrl.view_state.name,
                "screen_brightness": ctrl.screen_brightness,
                "display_on": ctrl.display_on,
                "presence_detected": ctrl.presence_detected,
                "radar_target_detected": ctrl.radar_target_detected,
                "radar_phase_detected": ctrl.radar_phase_detected,
                "ambient_light_lux": ctrl.ambient_light_lux,
                "orientation": ctrl.orientation.name,
                "humidity_percent": ctrl.humidity_percent,
                "power_w": ctrl.power_w,
                "software_update_info_id": ctrl.software_update_info_id,
                "firmware_update_info_id": ctrl.firmware_update_info_id,
                "serial_number": ctrl.serial_number,
                "manufactured_at": ctrl.manufactured_at.isoformat()
                if ctrl.manufactured_at
                else None,
                "model_sku": ctrl.model_sku,
            }
            for ctrl in snap.controllers
        ],
        "remote_sensors": [
            {
                "id": rs.id,
                "indoor_unit_id": rs.indoor_unit_id,
                "ambient_temperature_c": rs.ambient_temperature_c,
                "humidity_percent": rs.humidity_percent,
                "battery_level_percent": rs.battery_level_percent,
                "signal_level_dbm": rs.signal_level_dbm,
                "control_mode": rs.control_mode.name,
            }
            for rs in snap.remote_sensors
        ],
        "controller_remote_sensors": [
            {
                "id": rs.id,
                "controller_id": rs.controller_id,
                "ambient_temperature_c": rs.ambient_temperature_c,
                "humidity_percent": rs.humidity_percent,
                "battery_level_percent": rs.battery_level_percent,
                "signal_level_dbm": rs.signal_level_dbm,
                "control_mode": rs.control_mode.name,
            }
            for rs in snap.controller_remote_sensors
        ],
        "quilt_smart_modules": [
            {
                "id": qsm.id,
                "software_update_info_id": qsm.software_update_info_id,
                "firmware_update_info_id": qsm.firmware_update_info_id,
                "local_comms_health": qsm.local_comms_health.name,
                "sensors": (
                    {
                        "phase_detected_raw": qsm.sensors.phase_detected_raw,
                        "target_detected_raw": qsm.sensors.target_detected_raw,
                        "als_illuminance_raw": qsm.sensors.als_illuminance_raw,
                        "accel_x_raw": qsm.sensors.accel_x_raw,
                        "accel_y_raw": qsm.sensors.accel_y_raw,
                        "accel_z_raw": qsm.sensors.accel_z_raw,
                    }
                    if qsm.sensors
                    else None
                ),
            }
            for qsm in snap.quilt_smart_modules
        ],
        "software_update_infos": [
            {
                "id": sui.id,
                "state": sui.state.name,
                "status": sui.status.name,
                "current_version": sui.current_version,
                "target_version": sui.target_version,
                "current_progress": sui.current_progress,
                "total_progress": sui.total_progress,
                "progress_unit": sui.progress_unit.name,
                "linked_entities": update_refs.get(sui.id, []),
            }
            for sui in snap.software_update_infos
        ],
        "update_entities": [
            {"topic": topic, "entity_type": topic.split("/")[1], "id": topic.split("/")[2]}
            for topic in snap.stream_topics()
        ],
    }


def device_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """The IDs and links that ``quilt devices`` lists, from ``snapshot_payload()``."""
    return {
        "spaces": [{"id": s["id"], "name": s["name"]} for s in payload["spaces"]],
        "indoor_units": [
            {"id": i["id"], "space_id": i["space_id"]} for i in payload["indoor_units"]
        ],
        "outdoor_units": [
            {"id": o["id"], "space_id": o["space_id"]} for o in payload["outdoor_units"]
        ],
        "controllers": [
            {"id": c["id"], "space_id": c["space_id"]} for c in payload["controllers"]
        ],
        "remote_sensors": [
            {"id": r["id"], "indoor_unit_id": r["indoor_unit_id"]}
            for r in payload["remote_sensors"]
        ],
        "controller_remote_sensors": [
            {"id": r["id"], "controller_id": r["controller_id"]}
            for r in payload["controller_remote_sensors"]
        ],
        "quilt_smart_modules": [{"id": q["id"]} for q in payload["quilt_smart_modules"]],
        "software_update_infos": [{"id": u["id"]} for u in payload["software_update_infos"]],
        "update_entities": payload["update_entities"],
    }


def value_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """The readings and setpoints that ``quilt values`` shows, from ``snapshot_payload()``."""
    return {
        "spaces": [
            {
                "id": s["id"],
                "name": s["name"],
                "ambient_temperature_c": s["state"]["ambient_temperature_c"],
                "hvac_mode": s["controls"]["hvac_mode"],
                "hvac_state": s["state"]["hvac_state"],
                "display_setpoint": s["controls"]["display_setpoint"],
                "temperature_setpoint_c": s["controls"]["temperature_setpoint_c"],
                "cooling_setpoint_c": s["controls"]["cooling_setpoint_c"],
                "heating_setpoint_c": s["controls"]["heating_setpoint_c"],
            }
            for s in payload["spaces"]
        ],
        "indoor_units": [
            {
                "id": i["id"],
                "space_id": i["space_id"],
                "ambient_temperature_c": i["state"]["ambient_temperature_c"],
                "ambient_humidity_percent": i["state"]["ambient_humidity_percent"],
                "temperature_setpoint_c": i["state"]["temperature_setpoint_c"],
                "fan_speed": i["controls"]["fan_speed"],
            }
            for i in payload["indoor_units"]
        ],
        "outdoor_units": [
            {"id": o["id"], "performance_data": o["performance_data"]}
            for o in payload["outdoor_units"]
        ],
        "controllers": [
            {
                "id": c["id"],
                "name": c["name"],
                "ambient_temperature_c": c["ambient_temperature_c"],
                "raw_thermistor_c": c["raw_thermistor_c"],
                "is_online": c["is_online"],
                "view_state": c["view_state"],
                "screen_brightness": c["screen_brightness"],
                "display_on": c["display_on"],
                "presence_detected": c["presence_detected"],
                "radar_target_detected": c["radar_target_detected"],
                "ambient_light_lux": c["ambient_light_lux"],
                "humidity_percent": c["humidity_percent"],
                "power_w": c["power_w"],
            }
            for c in payload["controllers"]
        ],
        "remote_sensors": payload["remote_sensors"],
        "controller_remote_sensors": payload["controller_remote_sensors"],
        "quilt_smart_modules": [
            {"id": q["id"], "sensors": q["sensors"]} for q in payload["quilt_smart_modules"]
        ],
    }
