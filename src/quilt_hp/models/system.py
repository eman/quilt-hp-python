"""System-level models — system info and full snapshot."""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from quilt_hp.models._helpers import _id_variants, header_updated_at
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.controller import Controller
from quilt_hp.models.diagnostics import (
    IndoorUnitDiagnostics,
    OutdoorUnitDiagnostics,
    SystemDiagnostics,
)
from quilt_hp.models.enums import (
    ComfortSettingType,
    HVACMode,
    HVACState,
    LightState,
    LouverMode,
    RemoteSensorControlMode,
)
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.outdoor_unit import OutdoorUnit
from quilt_hp.models.qsm import QuiltSmartModule
from quilt_hp.models.schedule import ScheduleDay, ScheduleWeek
from quilt_hp.models.sensor import ControllerRemoteSensor, RemoteSensor
from quilt_hp.models.software_update import SoftwareUpdateInfo
from quilt_hp.models.space import Space

# StreamEvent attribute name -> SystemSnapshot list attribute (for SystemSnapshot.remove).
_SNAPSHOT_LISTS = {
    "space": "spaces",
    "indoor_unit": "indoor_units",
    "outdoor_unit": "outdoor_units",
    "controller": "controllers",
    "qsm": "quilt_smart_modules",
    "remote_sensor": "remote_sensors",
    "controller_remote_sensor": "controller_remote_sensors",
    "software_update_info": "software_update_infos",
    "comfort_setting": "comfort_settings",
    "schedule_day": "schedule_days",
    "schedule_week": "schedule_weeks",
    "location": "locations",
}

# Controller fields that come from ControllerState fields 6–22 (see Controller._display_fields).
_CONTROLLER_STATE_FIELDS = (
    "view_state",
    "screen_brightness",
    "radar_target_detected",
    "radar_phase_detected",
    "ambient_light_lux",
    "orientation",
    "humidity_percent",
    "power_w",
    "main_board_temperature_c",
    "power_board_temperature_c",
    "accelerometer_raw",
)

# Everything parsed from the local_comms_health sub-message (Dials and Smart Modules).
_LOCAL_COMMS_FIELDS = (
    "local_comms_health",
    "local_comms_visible_devices",
    "local_comms_expected_devices",
    "local_comms_reason",
    "local_comms_last_session_change",
    "local_comms_updated_at",
)

# Dial telemetry, all from ControllerState and dated by ``state_updated_at``.
_CONTROLLER_REPORT_FIELDS = (
    "state_updated_at",
    "raw_thermistor_c",
    "pcb_temperature_a_c",
    "pcb_temperature_b_c",
    "calibrated_ambient_c",
    *_CONTROLLER_STATE_FIELDS,
)


# The Dial's home-network Wi-Fi link, all from hosted_wifi_state.
_CONTROLLER_WIFI_FIELDS = (
    "wifi_ssid",
    "wifi_ip",
    "wifi_signal_dbm",
    "wifi_freq_mhz",
    "wifi_bssid",
    "wifi_last_seen",
    "hosted_wifi",
)

_SENSOR_REPORT_FIELDS = (
    "updated_at",
    "ambient_temperature_c",
    "humidity_percent",
    "battery_level_percent",
    "signal_level_dbm",
    "measurement_changed_at",
    "sequence_number",
)

# For each entity list, the parts that are dated separately: (path to the date, fields it dates,
# or none for every field).
# A fetch or a late stream update can return an older version of any one of them.
_DATED_PARTS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "spaces": (
        ("state.updated_at", ("state",)),
        ("occupancy.updated_at", ("occupancy",)),
        (
            "controls_written_at",
            (
                "controls_written_at",
                "controls_updated_at",
                "controls",
                "active_comfort_setting_type",
            ),
        ),
        ("settings_written_at", ("settings_written_at", "settings", "name")),
    ),
    "indoor_units": (
        # Reported independently: presence, for example, can be hours older or newer than state.
        *(
            (f"{name}.updated_at", (name,))
            for name in (
                "state",
                "hvac_inputs",
                "conditions",
                "performance_data",
                "performance_metrics",
                "presence",
                "occupancy",
                "climate",
                "test_state",
            )
        ),
        ("controls_written_at", ("controls_written_at", "controls_updated_at", "controls")),
        ("settings_written_at", ("settings_written_at", "settings")),
    ),
    "outdoor_units": (
        ("state_updated_at", ("state_updated_at", "hvac_state", "unknown_hvac_state")),
        ("performance_data.updated_at", ("performance_data",)),
    ),
    "controllers": (
        ("state_updated_at", _CONTROLLER_REPORT_FIELDS),
        ("wifi_last_seen", _CONTROLLER_WIFI_FIELDS),
        ("ap_wifi.updated_at", ("ap_wifi",)),
        ("p2p_wifi.updated_at", ("p2p_wifi",)),
        ("local_comms_updated_at", _LOCAL_COMMS_FIELDS),
        (
            "controls_written_at",
            (
                "controls_written_at",
                "controls_updated_at",
                "remote_sensor_mode",
                "unknown_remote_sensor_mode",
            ),
        ),
        ("settings_written_at", ("settings_written_at", "name", "description")),
    ),
    "quilt_smart_modules": (
        ("sensors.updated_at", ("sensors",)),
        ("hosted_wifi.updated_at", ("hosted_wifi",)),
        ("ap_wifi.updated_at", ("ap_wifi",)),
        ("p2p_wifi.updated_at", ("p2p_wifi",)),
        ("local_comms_updated_at", _LOCAL_COMMS_FIELDS),
        ("controls_written_at", ("controls_written_at", "controls_updated_at", "led_color_code")),
    ),
    "remote_sensors": (("updated_at", _SENSOR_REPORT_FIELDS),),
    "controller_remote_sensors": (("updated_at", _SENSOR_REPORT_FIELDS),),
    # These are replaced whole.
    **{
        kind: (("updated_at", ()),)
        for kind in (
            "comfort_settings",
            "schedule_weeks",
            "schedule_days",
            "software_update_infos",
            "locations",
        )
    },
}


# How far ahead of the local clock a change may be dated and still be believed.
_CLOCK_TOLERANCE = timedelta(seconds=10)


def _date(entity: object, path: str) -> datetime | None:
    value: Any = entity
    for name in path.split("."):
        value = getattr(value, name, None)
    return cast("datetime | None", value)


def _is_newer(previous: datetime | None, current: datetime | None) -> bool:
    """True if ``previous`` is the later date; False if either is missing."""
    return previous is not None and current is not None and previous > current


def _controls_are_newer(previous: object, current: object) -> bool:
    """True if ``previous`` has the later controls.

    The server's date decides when it differs. Automatic changes may not advance it, so for
    equal dates the controls' own date decides, unless it lies in the future: the clock of
    whoever set it is then wrong, and it would outrank every later change.
    """
    before, now = _date(previous, "controls_written_at"), _date(current, "controls_written_at")
    if before != now:
        return _is_newer(before, now)
    changed = _date(previous, "controls_updated_at")
    return (
        before is not None
        and _is_newer(changed, _date(current, "controls_updated_at"))
        and changed is not None
        and changed <= datetime.now(UTC) + _CLOCK_TOLERANCE
    )


def _newer_parts(kind: str, previous: object, current: object) -> dict[str, Any]:
    """The parts of ``previous`` with a later date than in ``current``.

    A part without a date on either side is never kept: an absent state means offline.
    """
    kept: dict[str, Any] = {}
    for path, names in _DATED_PARTS[kind]:
        if path == "controls_written_at":
            newer = _controls_are_newer(previous, current)
        else:
            newer = _is_newer(_date(previous, path), _date(current, path))
        if newer:
            every = (f.name for f in fields(cast("Any", previous)) if f.init)
            kept.update({name: getattr(previous, name) for name in names or every})
    return kept


@dataclass(slots=True)
class Location:
    """A Quilt location with global settings like schedule execution state."""

    id: str
    name: str
    system_id: str
    timezone: str
    schedule_paused: bool  # True when SCHEDULE_EXECUTION_PAUSED
    updated_at: datetime | None = None

    @classmethod
    def from_proto(cls, proto: object) -> Location:
        """Construct from a protobuf Location message."""
        from quilt_hp._proto import quilt_hds_pb2 as hds

        return cls(
            id=proto.header.object_id,  # type: ignore[attr-defined]
            name=proto.attributes.name,  # type: ignore[attr-defined]
            system_id=proto.header.system_id,  # type: ignore[attr-defined]
            timezone=proto.attributes.tz_identifier,  # type: ignore[attr-defined]
            schedule_paused=(
                proto.controls.schedule_execution  # type: ignore[attr-defined]
                == hds.SCHEDULE_EXECUTION_PAUSED
            ),
            updated_at=header_updated_at(proto),
        )


@dataclass(slots=True)
class SystemInfo:
    """Basic system metadata from ListSystems."""

    id: str
    name: str
    timezone: str


# Fields that only come from the full snapshot (hardware records, creation times); stream diffs
# lack them, so apply_* keeps the known value.
_CARRIED_FIELDS = (
    "unit_serial_number",
    "smart_module_serial_number",
    "manufactured_at",
    "created_at",
    "port_count",
    "hosted_wifi",
    "controls_written_at",
    "controls_updated_at",
    "settings_written_at",
)


@dataclass(slots=True, weakref_slot=True)
class SystemSnapshot:
    """Full system state from GetHomeDatastoreSystem."""

    spaces: list[Space]
    indoor_units: list[IndoorUnit]
    outdoor_units: list[OutdoorUnit]
    controllers: list[Controller]
    quilt_smart_modules: list[QuiltSmartModule]
    comfort_settings: list[ComfortSetting]
    schedule_weeks: list[ScheduleWeek]
    schedule_days: list[ScheduleDay]
    remote_sensors: list[RemoteSensor]
    controller_remote_sensors: list[ControllerRemoteSensor]
    software_update_infos: list[SoftwareUpdateInfo]
    locations: list[Location]
    timezone: str | None
    version: int | None = None
    _removed: set[tuple[str, str]] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    """``HomeDatastoreSystem.metadata.version``: epoch nanoseconds of the last write to controls,
    settings or configuration (including automatic writes such as auto-away switching a comfort
    setting). Telemetry does not advance it. See ``QuiltClient.get_system_version()``.
    """

    @property
    def version_at(self) -> datetime | None:
        """``version`` as a UTC datetime (when the configuration was last written)."""
        if not self.version:
            return None
        return datetime.fromtimestamp(self.version / 1e9, tz=UTC)

    @property
    def rooms(self) -> list[Space]:
        """Return only leaf/room spaces (those with a parent)."""
        return [s for s in self.spaces if s.is_room]

    @property
    def primary_location(self) -> Location | None:
        """The first (and typically only) Location for this system."""
        return self.locations[0] if self.locations else None

    def space_by_name(self, name: str) -> Space | None:
        """Find a space by name (case-insensitive)."""
        name_lower = name.lower()
        for s in self.spaces:
            if s.name.lower() == name_lower:
                return s
        return None

    def comfort_settings_for_space(self, space: Space | str) -> list[ComfortSetting]:
        """Return all comfort presets for a space, ordered by their list position.

        Args:
            space: A ``Space`` object or space ID string.

        Each space has up to five presets (Active, Sleep, Away, Standby,
        Custom).  This is the full set; filter by ``cs.type`` to find a
        specific one.
        """
        space_id = space if isinstance(space, str) else space.id
        return [cs for cs in self.comfort_settings if cs.space_id == space_id]

    def away_comfort_setting(self, space: Space | str) -> ComfortSetting | None:
        """Return the Away comfort preset for a space, or None if absent.

        Args:
            space: A ``Space`` object or space ID string.

        The Away preset defines the setpoints used when occupancy automation
        switches a room to away mode (``space.is_away is True``).  Its
        ``heating_setpoint_c`` and ``cooling_setpoint_c`` are the away
        setpoints.  Update them with::

            away_cs = snapshot.away_comfort_setting(space)
            if away_cs:
                await client.update_comfort_setting(
                    away_cs,
                    heat_setpoint_c=16.0,
                    cool_setpoint_c=28.0,
                )
        """
        space_id = space if isinstance(space, str) else space.id
        for cs in self.comfort_settings:
            if cs.space_id == space_id and cs.type == ComfortSettingType.AWAY:
                return cs
        return None

    def indoor_units_for_space(self, space: Space | str) -> list[IndoorUnit]:
        """Return all indoor units linked to a space.

        Args:
            space: A ``Space`` object or space ID string.
        """
        space_id = space if isinstance(space, str) else space.id
        return [u for u in self.indoor_units if u.space_id == space_id]

    def enrich_space(self, space: Space) -> Space:
        """Resolve active_comfort_setting_type on a stream-updated Space.

        Stream updates deliver individual Space protos without the comfort
        settings context.  Call this before using space.is_away / space.is_off
        on a space received from the NotifierStream.
        """
        cs_id = space.controls.comfort_setting_id
        for cs in self.comfort_settings:
            if cs.id == cs_id:
                space.active_comfort_setting_type = cs.type
                return space
        space.active_comfort_setting_type = None
        return space

    def _is_removed(self, kind: str, entity_id: str) -> bool:
        return (kind, entity_id) in getattr(self, "_removed", ())

    def remove(self, kind: str, entity_id: str) -> bool:
        """Drop a deleted object (see ``NotifierStream.on_delete``); True if it was present.

        ``kind`` is a ``StreamEvent`` attribute name: ``"space"``, ``"indoor_unit"``,
        ``"outdoor_unit"``, ``"controller"``, ``"qsm"``, ``"remote_sensor"``,
        ``"controller_remote_sensor"``, ``"software_update_info"``, ``"comfort_setting"``,
        ``"schedule_day"``, ``"schedule_week"`` or ``"location"``. Later ``apply_*`` calls for
        the removed object are ignored (they return the diff without re-adding it).
        """
        attr = _SNAPSHOT_LISTS.get(kind)
        if attr is None:
            raise ValueError(f"unknown entity kind {kind!r}")
        # Tombstone: an update that was already in flight when the delete arrived (e.g. an async
        # callback that awaited before calling apply_*) must not re-add the object.
        removed = getattr(self, "_removed", None)
        if removed is None:  # snapshot built without __init__ (e.g. SystemSnapshot.__new__)
            removed = set()
            self._removed = removed
        removed.add((kind, entity_id))
        items = getattr(self, attr)
        kept = [item for item in items if item.id != entity_id]
        setattr(self, attr, kept)
        if kind == "comfort_setting":
            # A room linked to the deleted preset no longer has its type (Away, Standby, …).
            for space in self.spaces:
                self.enrich_space(space)
        return len(kept) != len(items)

    def keep_newer_reports(self, previous: SystemSnapshot) -> None:
        """Keep the parts of ``previous`` that are newer than this snapshot's.

        Call this on a freshly fetched snapshot before it replaces one that stream updates
        were merged into. A fetch can overlap a stream update and return the older version::

            fresh = await client.get_snapshot()
            fresh.keep_newer_reports(current)
            current = fresh

        Pass the snapshot that is current *after* the fetch, so updates that arrived during
        it count. Each device report (state, presence, occupancy, …) is compared by its own
        timestamp. Controls and settings are compared by ``controls_written_at`` and
        ``settings_written_at``, which the server sets, and controls then by
        ``controls_updated_at``. The set of devices always comes from this snapshot, as does a
        device it reports with no state (offline).
        """
        if previous is self:
            return
        for kind in _DATED_PARTS:
            old = {entity.id: entity for entity in getattr(previous, kind)}
            entities = getattr(self, kind)
            for i, entity in enumerate(entities):
                if entity.id in old and (newer := _newer_parts(kind, old[entity.id], entity)):
                    entities[i] = replace(entity, **newer)
        if self.locations:
            self.timezone = self.locations[0].timezone
        for space in self.spaces:
            self.enrich_space(space)

    def apply_space(self, space: Space) -> Space:
        """Enrich and patch a stream-updated Space into the snapshot.

        Resolves comfort-setting type (needed for is_away / is_off) then
        merges the diff into the existing Space, preserving sub-messages that
        were absent from the sparse proto diff.  Returns the merged space.

        Proto3 stream diffs are sparse — only changed fields are sent.  A
        settings-only diff produces a Space with
        ``controls.hvac_mode=UNSPECIFIED`` and
        ``state.ambient_temperature_c=None``. Without merging, those defaults
        would overwrite real data.
        """
        if self._is_removed("space", space.id):
            return space
        self.enrich_space(space)
        for i, s in enumerate(self.spaces):
            if s.id == space.id:
                updates = _newer_parts("spaces", s, space)
                # state absent: ambient_temperature_c is None
                # (set only when the state sub-message is present on the wire)
                if (
                    space.state.ambient_temperature_c is None
                    and s.state.ambient_temperature_c is not None
                ):
                    updates["state"] = s.state
                # controls absent: hvac_mode is UNSPECIFIED and existing mode
                # is real
                if (
                    space.controls.hvac_mode == HVACMode.UNSPECIFIED
                    and not space.controls.unknown_hvac_mode
                    and (s.controls.hvac_mode or s.controls.unknown_hvac_mode)
                ):
                    updates["controls"] = s.controls
                    # enrich_space resolved the diff's (empty) comfort setting
                    # id; restore the type matching the preserved controls.
                    updates["active_comfort_setting_type"] = s.active_comfort_setting_type
                # settings absent: name is empty (settings.name is always
                # non-empty in a real Space)
                if not space.settings.name and s.settings.name:
                    updates["settings"] = s.settings
                    updates["name"] = s.name
                # relationships absent: parent_space_id is None — preserve so
                # is_room stays valid and the room doesn't vanish from rooms.
                if space.parent_space_id is None and s.parent_space_id is not None:
                    updates["parent_space_id"] = s.parent_space_id
                if not space.system_id and s.system_id:
                    updates["system_id"] = s.system_id
                if space.occupancy is None and s.occupancy is not None:
                    updates["occupancy"] = s.occupancy
                if space.created_at is None and s.created_at is not None:
                    updates["created_at"] = s.created_at
                for name in ("controls_written_at", "controls_updated_at", "settings_written_at"):
                    if getattr(space, name) is None:
                        updates[name] = getattr(s, name)
                if updates:
                    space = replace(space, **updates)
                self.spaces[i] = space
                return space
        self.spaces.append(space)
        return space

    def apply_indoor_unit(self, idu: IndoorUnit) -> IndoorUnit:
        """Patch a stream-updated IndoorUnit into the snapshot.

        Stream protos are partial — ``qsm_id``, ``outdoor_unit_id``, the
        ``hvac_inputs``/``conditions`` sub-messages, and the ``state``
        sub-message may all be absent in a diff. Preserve existing values so
        stream updates don't erase them.

        In particular, a controls-only diff (e.g. LED toggle) omits ``state``,
        which would make ``state.updated_at=None`` and therefore
        ``is_online=False``, causing ``led_on`` and
        ``effective_occupancy_state`` to report stale data.

        Hardware info (``model_sku``, ``serial_number``, ``firmware_version``)
        is only populated at initial snapshot load from ``indoor_unit_hardware``
        and is never present in stream diffs, so preserve it.

        An update can also arrive late, after a fetch that already returned a later report.
        Each report older than the existing one (by ``updated_at``) is ignored.
        """
        if self._is_removed("indoor_unit", idu.id):
            return idu
        for i, u in enumerate(self.indoor_units):
            if u.id == idu.id:
                updates = _newer_parts("indoor_units", u, idu)
                # relationships absent: identity/link fields are empty/None
                if not idu.space_id and u.space_id:
                    updates["space_id"] = u.space_id
                if not idu.hardware_id and u.hardware_id:
                    updates["hardware_id"] = u.hardware_id
                if not idu.system_id and u.system_id:
                    updates["system_id"] = u.system_id
                if idu.qsm_id is None and u.qsm_id:
                    updates["qsm_id"] = u.qsm_id
                if idu.outdoor_unit_id is None and u.outdoor_unit_id:
                    updates["outdoor_unit_id"] = u.outdoor_unit_id
                if idu.firmware_update_info_id is None and u.firmware_update_info_id:
                    updates["firmware_update_info_id"] = u.firmware_update_info_id
                if idu.hvac_inputs is None and u.hvac_inputs is not None:
                    updates["hvac_inputs"] = u.hvac_inputs
                if idu.conditions is None and u.conditions is not None:
                    updates["conditions"] = u.conditions
                if idu.commands is None and u.commands is not None:
                    updates["commands"] = u.commands
                # settings absent from diff: name is empty
                if not idu.settings.name and u.settings.name:
                    updates["settings"] = u.settings
                # state absent from diff: updated_at is None — preserve
                # existing so is_online stays valid
                if idu.state.updated_at is None and u.state.updated_at is not None:
                    updates["state"] = u.state
                # controls absent detection: all control sentinel fields are
                # at proto3 defaults. When controls are genuinely sent:
                # led_color_code is non-zero, OR led_state is explicit ON/OFF,
                # OR louver_mode is set. Brightness alone is not a safe
                # sentinel because mobile_led_scheduling_enabled preserves
                # brightness when LED is OFF.
                if (
                    idu.controls.fan_speed_mode_raw == 0
                    and idu.controls.louver_mode == LouverMode.UNSPECIFIED
                    and not idu.controls.unknown_louver_mode
                    and not idu.controls.unknown_led_animation
                    and not idu.controls.unknown_led_state
                    and idu.controls.led_color_code == 0
                    and idu.controls.led_state == LightState.UNSPECIFIED
                    and idu.controls.led_brightness == 0.0
                ):
                    updates["controls"] = u.controls
                # | None sub-messages: absent from diff → parsed as None;
                # preserve existing data
                if idu.performance_data is None and u.performance_data is not None:
                    updates["performance_data"] = u.performance_data
                if idu.performance_metrics is None and u.performance_metrics is not None:
                    updates["performance_metrics"] = u.performance_metrics
                if idu.presence is None and u.presence is not None:
                    updates["presence"] = u.presence
                if idu.occupancy is None and u.occupancy is not None:
                    updates["occupancy"] = u.occupancy
                if idu.climate is None and u.climate is not None:
                    updates["climate"] = u.climate
                if idu.test_state is None and u.test_state is not None:
                    updates["test_state"] = u.test_state
                # Preserve hardware info — stream diffs are parsed without a
                # hw_map, so each field is absent (None) in a diff. Preserve
                # them independently: model_sku can be absent while serial or
                # firmware are present (real IDUs report model_sku="N/A").
                if idu.model_sku is None and u.model_sku is not None:
                    updates["model_sku"] = u.model_sku
                if idu.serial_number is None and u.serial_number is not None:
                    updates["serial_number"] = u.serial_number
                if idu.firmware_version is None and u.firmware_version is not None:
                    updates["firmware_version"] = u.firmware_version
                for name in _CARRIED_FIELDS:
                    if getattr(idu, name, None) is None and getattr(u, name, None) is not None:
                        updates[name] = getattr(u, name)
                if updates:
                    idu = replace(idu, **updates)
                self.indoor_units[i] = idu
                return idu
        self.indoor_units.append(idu)
        return idu

    def apply_outdoor_unit(self, odu: OutdoorUnit) -> OutdoorUnit:
        """Patch a stream-updated OutdoorUnit into the snapshot.

        Stream diffs may omit ``state`` (only performance_data changed) or
        lack hardware info (no hw_map available at parse time). Preserve any
        existing non-default values so partial updates don't erase them.
        """
        if self._is_removed("outdoor_unit", odu.id):
            return odu
        for i, u in enumerate(self.outdoor_units):
            if u.id == odu.id:
                updates = _newer_parts("outdoor_units", u, odu)
                # Preserve hvac_state when stream diff has a default-zero state
                if odu.hvac_state == HVACState.UNSPECIFIED and not odu.unknown_hvac_state:
                    updates["hvac_state"] = u.hvac_state
                    updates["unknown_hvac_state"] = u.unknown_hvac_state
                    updates["state_updated_at"] = u.state_updated_at
                # Preserve identity/link fields absent from a sparse diff
                if not odu.space_id and u.space_id:
                    updates["space_id"] = u.space_id
                if not odu.system_id and u.system_id:
                    updates["system_id"] = u.system_id
                if odu.firmware_update_info_id is None and u.firmware_update_info_id:
                    updates["firmware_update_info_id"] = u.firmware_update_info_id
                # Preserve compressor telemetry when the diff omits it
                if odu.performance_data is None and u.performance_data is not None:
                    updates["performance_data"] = u.performance_data
                # Preserve hardware info — stream diffs are parsed without a
                # hw_map, so each field is absent (None) in a diff. Preserve
                # them independently: model_sku may be absent while serial or
                # firmware are present.
                if odu.model_sku is None and u.model_sku is not None:
                    updates["model_sku"] = u.model_sku
                if odu.serial_number is None and u.serial_number is not None:
                    updates["serial_number"] = u.serial_number
                if odu.firmware_version is None and u.firmware_version is not None:
                    updates["firmware_version"] = u.firmware_version
                for name in _CARRIED_FIELDS:
                    if getattr(odu, name, None) is None and getattr(u, name, None) is not None:
                        updates[name] = getattr(u, name)
                if updates:
                    odu = replace(odu, **updates)
                self.outdoor_units[i] = odu
                return odu
        self.outdoor_units.append(odu)
        return odu

    def apply_controller(self, ctrl: Controller) -> Controller:
        """Patch a stream-updated Controller into the snapshot.

        Stream diffs are sparse — a temperature state diff omits settings (name)
        and hosted_wifi_state.  Preserve existing non-empty values.
        Hardware info (serial, model_sku, firmware_version) is only populated at
        initial snapshot load and is never in stream diffs; always preserve it.
        Telemetry older than the existing (by ``state_updated_at``) is ignored.
        """
        if self._is_removed("controller", ctrl.id):
            return ctrl
        for i, c in enumerate(self.controllers):
            if c.id == ctrl.id:
                updates = _newer_parts("controllers", c, ctrl)
                if not ctrl.name and c.name:
                    updates["name"] = c.name
                if ctrl.description is None and c.description is not None:
                    updates["description"] = c.description
                if not ctrl.space_id and c.space_id:
                    updates["space_id"] = c.space_id
                if not ctrl.system_id and c.system_id:
                    updates["system_id"] = c.system_id
                # state absent from the diff: keep the last reading. An empty state is different:
                # the Dial went offline, so its old readings and timestamp must go.
                if not ctrl.state_empty:
                    readings = (
                        "calibrated_ambient_c",
                        "raw_thermistor_c",
                        "pcb_temperature_a_c",
                        "pcb_temperature_b_c",
                        "state_updated_at",
                    )
                    if c.state_empty and all(getattr(ctrl, n) is None for n in readings):
                        # Still offline: this diff just doesn't carry the state.
                        updates["state_empty"] = True
                    for name in readings:
                        if getattr(ctrl, name) is None and getattr(c, name) is not None:
                            updates[name] = getattr(c, name)
                    if ctrl.screen_brightness is None and c.screen_brightness is not None:
                        for name in _CONTROLLER_STATE_FIELDS:
                            updates[name] = getattr(c, name)
                if ctrl.software_update_info_id is None and c.software_update_info_id:
                    updates["software_update_info_id"] = c.software_update_info_id
                if ctrl.firmware_update_info_id is None and c.firmware_update_info_id:
                    updates["firmware_update_info_id"] = c.firmware_update_info_id
                if ctrl.hosted_wifi is None and ctrl.wifi_last_seen is None:
                    # hosted_wifi_state absent from the diff
                    for name in _CONTROLLER_WIFI_FIELDS:
                        updates[name] = getattr(c, name)
                if ctrl.ap_wifi is None and c.ap_wifi is not None:
                    updates["ap_wifi"] = c.ap_wifi
                if ctrl.p2p_wifi is None and c.p2p_wifi is not None:
                    updates["p2p_wifi"] = c.p2p_wifi
                for name in _CARRIED_FIELDS:
                    if getattr(ctrl, name, None) is None and getattr(c, name, None) is not None:
                        updates[name] = getattr(c, name)
                if (
                    ctrl.remote_sensor_mode == RemoteSensorControlMode.UNSPECIFIED
                    and not ctrl.unknown_remote_sensor_mode
                ):
                    updates["remote_sensor_mode"] = c.remote_sensor_mode
                    updates["unknown_remote_sensor_mode"] = c.unknown_remote_sensor_mode
                if ctrl.local_comms_visible_devices is None:
                    # local_comms_health absent from the diff: keep the whole report
                    for name in _LOCAL_COMMS_FIELDS:
                        updates[name] = getattr(c, name)
                # Hardware fields are never in stream diffs — always preserve
                # from snapshot. Preserve each independently: model_sku may be
                # absent while serial or firmware are present.
                if ctrl.serial_number is None and c.serial_number is not None:
                    updates["serial_number"] = c.serial_number
                if ctrl.model_sku is None and c.model_sku is not None:
                    updates["model_sku"] = c.model_sku
                if ctrl.firmware_version is None and c.firmware_version is not None:
                    updates["firmware_version"] = c.firmware_version
                if updates:
                    ctrl = replace(ctrl, **updates)
                self.controllers[i] = ctrl
                return ctrl
        self.controllers.append(ctrl)
        return ctrl

    def apply_qsm(self, qsm: QuiltSmartModule) -> QuiltSmartModule:
        """Patch a stream-updated QuiltSmartModule into the snapshot.

        Stream diffs are sparse — a controls diff omits state (sensors) and wifi
        state sub-messages.  Preserve existing non-None values.
        """
        if self._is_removed("qsm", qsm.id):
            return qsm
        for i, q in enumerate(self.quilt_smart_modules):
            if q.id == qsm.id:
                updates = _newer_parts("quilt_smart_modules", q, qsm)
                if not qsm.system_id and q.system_id:
                    updates["system_id"] = q.system_id
                if qsm.controls_absent:
                    updates["led_color_code"] = q.led_color_code
                    updates["controls_absent"] = q.controls_absent
                if qsm.software_update_info_id is None and q.software_update_info_id:
                    updates["software_update_info_id"] = q.software_update_info_id
                if qsm.firmware_update_info_id is None and q.firmware_update_info_id:
                    updates["firmware_update_info_id"] = q.firmware_update_info_id
                if qsm.sensors is None and q.sensors is not None:
                    updates["sensors"] = q.sensors
                if qsm.hosted_wifi is None and q.hosted_wifi is not None:
                    updates["hosted_wifi"] = q.hosted_wifi
                if qsm.ap_wifi is None and q.ap_wifi is not None:
                    updates["ap_wifi"] = q.ap_wifi
                if qsm.p2p_wifi is None and q.p2p_wifi is not None:
                    updates["p2p_wifi"] = q.p2p_wifi
                if qsm.local_comms_visible_devices is None:
                    # local_comms_health absent from the diff: keep the whole report
                    for name in _LOCAL_COMMS_FIELDS:
                        updates[name] = getattr(q, name)
                if qsm.created_at is None and q.created_at is not None:
                    updates["created_at"] = q.created_at
                for name in ("controls_written_at", "controls_updated_at"):
                    if getattr(qsm, name) is None:
                        updates[name] = getattr(q, name)
                if updates:
                    qsm = replace(qsm, **updates)
                self.quilt_smart_modules[i] = qsm
                return qsm
        self.quilt_smart_modules.append(qsm)
        return qsm

    def apply_remote_sensor(self, rs: RemoteSensor) -> RemoteSensor:
        """Patch a stream-updated RemoteSensor into the snapshot.

        Stream diffs are sparse — a state-only diff (temperature/humidity update)
        omits controls, leaving control_mode=UNSPECIFIED. A controls-only diff
        omits state, zeroing all sensor readings. Preserve existing non-None
        values.
        """
        if self._is_removed("remote_sensor", rs.id):
            return rs
        for i, r in enumerate(self.remote_sensors):
            if r.id == rs.id:
                updates = _newer_parts("remote_sensors", r, rs)
                # relationships/attributes absent: link and mac are empty/None
                if not rs.indoor_unit_id and r.indoor_unit_id:
                    updates["indoor_unit_id"] = r.indoor_unit_id
                if rs.mac is None and r.mac is not None:
                    updates["mac"] = r.mac
                # controls absent: control_mode defaults to UNSPECIFIED.
                if (
                    rs.control_mode == RemoteSensorControlMode.UNSPECIFIED
                    and not rs.unknown_control_mode
                ):
                    updates["control_mode"] = r.control_mode
                    updates["unknown_control_mode"] = r.unknown_control_mode
                # state absent: all sensor readings become None
                if rs.ambient_temperature_c is None and r.ambient_temperature_c is not None:
                    updates["ambient_temperature_c"] = r.ambient_temperature_c
                if rs.humidity_percent is None and r.humidity_percent is not None:
                    updates["humidity_percent"] = r.humidity_percent
                if rs.battery_level_percent is None and r.battery_level_percent is not None:
                    updates["battery_level_percent"] = r.battery_level_percent
                if rs.signal_level_dbm is None and r.signal_level_dbm is not None:
                    updates["signal_level_dbm"] = r.signal_level_dbm
                if rs.ambient_temperature_c is None:
                    # Only when state was absent: these describe the reading beside them,
                    # so a new reading without them must not take the old one's.
                    updates["measurement_changed_at"] = r.measurement_changed_at
                    updates["sequence_number"] = r.sequence_number
                    updates["updated_at"] = r.updated_at
                if updates:
                    rs = replace(rs, **updates)
                self.remote_sensors[i] = rs
                return rs
        self.remote_sensors.append(rs)
        return rs

    def apply_controller_remote_sensor(
        self, crs: ControllerRemoteSensor
    ) -> ControllerRemoteSensor:
        """Patch a stream-updated ControllerRemoteSensor into the snapshot."""
        if self._is_removed("controller_remote_sensor", crs.id):
            return crs
        for i, r in enumerate(self.controller_remote_sensors):
            if r.id == crs.id:
                updates = _newer_parts("controller_remote_sensors", r, crs)
                if not crs.controller_id and r.controller_id:
                    updates["controller_id"] = r.controller_id
                if crs.mac is None and r.mac is not None:
                    updates["mac"] = r.mac
                if (
                    crs.control_mode == RemoteSensorControlMode.UNSPECIFIED
                    and not crs.unknown_control_mode
                ):
                    updates["control_mode"] = r.control_mode
                    updates["unknown_control_mode"] = r.unknown_control_mode
                if crs.ambient_temperature_c is None and r.ambient_temperature_c is not None:
                    updates["ambient_temperature_c"] = r.ambient_temperature_c
                if crs.humidity_percent is None and r.humidity_percent is not None:
                    updates["humidity_percent"] = r.humidity_percent
                if crs.battery_level_percent is None and r.battery_level_percent is not None:
                    updates["battery_level_percent"] = r.battery_level_percent
                if crs.signal_level_dbm is None and r.signal_level_dbm is not None:
                    updates["signal_level_dbm"] = r.signal_level_dbm
                if crs.ambient_temperature_c is None:
                    # Only when state was absent: these describe the reading beside them,
                    # so a new reading without them must not take the old one's.
                    updates["measurement_changed_at"] = r.measurement_changed_at
                    updates["sequence_number"] = r.sequence_number
                    updates["updated_at"] = r.updated_at
                if updates:
                    crs = replace(crs, **updates)
                self.controller_remote_sensors[i] = crs
                return crs
        self.controller_remote_sensors.append(crs)
        return crs

    def apply_software_update_info(self, sui: SoftwareUpdateInfo) -> SoftwareUpdateInfo:
        """Patch a stream-updated SoftwareUpdateInfo into the snapshot.

        Update records are replaced wholesale: an all-empty/zero record is a
        legitimate state ("no update pending"), so there is no absence
        sentinel to preserve against. An older record is ignored.
        """
        if self._is_removed("software_update_info", sui.id):
            return sui
        for i, existing in enumerate(self.software_update_infos):
            if existing.id == sui.id:
                newer = _newer_parts("software_update_infos", existing, sui)
                sui = replace(sui, **newer) if newer else sui
                self.software_update_infos[i] = sui
                return sui
        self.software_update_infos.append(sui)
        return sui

    def _apply_whole[T](self, kind: str, entity: T) -> T:
        """Replace (or add) an object the stream sends whole; an older copy is ignored."""
        entity_id = cast("Any", entity).id
        if self._is_removed(kind, entity_id):
            return entity
        attr = _SNAPSHOT_LISTS[kind]
        items: list[T] = getattr(self, attr)
        for i, existing in enumerate(items):
            if cast("Any", existing).id == entity_id:
                if _newer_parts(attr, existing, entity):
                    return existing
                items[i] = entity
                return entity
        items.append(entity)
        return entity

    def apply_comfort_setting(self, setting: ComfortSetting) -> ComfortSetting:
        """Patch a stream-updated comfort preset into the snapshot.

        The stream sends presets whole, so the preset is replaced; an older copy is ignored.
        Rooms are re-enriched, since ``Space.active_comfort_setting_type`` comes from presets.
        """
        result = self._apply_whole("comfort_setting", setting)
        for space in self.spaces:
            self.enrich_space(space)
        return result

    def apply_schedule_day(self, day: ScheduleDay) -> ScheduleDay:
        """Patch a stream-updated schedule day (sent whole) into the snapshot."""
        return self._apply_whole("schedule_day", day)

    def apply_schedule_week(self, week: ScheduleWeek) -> ScheduleWeek:
        """Patch a stream-updated schedule week (sent whole) into the snapshot."""
        return self._apply_whole("schedule_week", week)

    def apply_location(self, location: Location) -> Location:
        """Patch a stream-updated location (sent whole), e.g. schedules paused or resumed."""
        result = self._apply_whole("location", location)
        if self.locations:
            self.timezone = self.locations[0].timezone
        return result

    def odu_for_idu(self, idu: IndoorUnit) -> OutdoorUnit | None:
        """Return the OutdoorUnit connected to the given IDU, or None."""
        if not idu.outdoor_unit_id:
            return None
        target_ids = _id_variants(idu.outdoor_unit_id)
        return next(
            (u for u in self.outdoor_units if _id_variants(u.id) & target_ids),
            None,
        )

    def qsm_for_idu(self, idu: IndoorUnit) -> QuiltSmartModule | None:
        """Return the QSM embedded in the given IDU, or None."""
        if not idu.qsm_id:
            return None
        return next((q for q in self.quilt_smart_modules if q.id == idu.qsm_id), None)

    def stream_topics(self) -> list[str]:
        """Return the NotifierService topic strings for this snapshot.

        Pass the result directly to ``client.stream(topics)``.  Covers all
        rooms, indoor units, outdoor units, controllers, QSMs, remote
        sensors, software-update records, comfort presets, schedule days and
        weeks, and locations.

        A schedule day or week created after this snapshot has no topic yet:
        re-fetch a snapshot (and its topics) to follow new ones.
        """
        topics: list[str] = []
        for space in self.rooms:
            topics.append(f"hds/space/{space.id}")
        for idu in self.indoor_units:
            topics.append(f"hds/indoor_unit/{idu.id}")
        for odu in self.outdoor_units:
            topics.append(f"hds/outdoor_unit/{odu.id}")
        for ctrl in self.controllers:
            topics.append(f"hds/controller/{ctrl.id}")
        for qsm in self.quilt_smart_modules:
            topics.append(f"hds/quilt_smart_module/{qsm.id}")
        for rs in self.remote_sensors:
            topics.append(f"hds/remote_sensor/{rs.id}")
        for crs in self.controller_remote_sensors:
            topics.append(f"hds/controller_remote_sensor/{crs.id}")
        for sui in self.software_update_infos:
            topics.append(f"hds/software_update_info/{sui.id}")
        for cs in self.comfort_settings:
            topics.append(f"hds/comfort_setting/{cs.id}")
        for day in self.schedule_days:
            topics.append(f"hds/schedule_day/{day.id}")
        for week in self.schedule_weeks:
            topics.append(f"hds/schedule_week/{week.id}")
        for loc in self.locations:
            topics.append(f"hds/location/{loc.id}")
        return topics

    def diagnostics(self) -> SystemDiagnostics:
        """Assemble the installer-style diagnostic view from this snapshot.

        Returns per-indoor-unit fault conditions (including the outdoor-unit /
        refrigerant conditions surfaced through each IDU), refrigerant-circuit
        temperatures, and power, plus a coarse per-outdoor-unit entry. The ODU's
        own raw sensors are not on the cloud plane; see
        :class:`~quilt_hp.models.diagnostics.OutdoorUnitDiagnostics`.
        """
        space_names = {space.id: space.name for space in self.spaces}
        return SystemDiagnostics(
            indoor_units=[
                IndoorUnitDiagnostics.from_indoor_unit(idu, space_names.get(idu.space_id, ""))
                for idu in self.indoor_units
            ],
            outdoor_units=[
                OutdoorUnitDiagnostics.from_outdoor_unit(odu) for odu in self.outdoor_units
            ],
        )

    @classmethod
    def from_proto(cls, proto: object) -> SystemSnapshot:
        """Construct from a protobuf HomeDatastoreSystem message."""
        p = cast("Any", proto)

        def _build_hw_map(items: object) -> dict[str, object]:
            hw_map: dict[str, object] = {}
            for hw in cast("Any", items):
                hw_id = cast("Any", hw).header.object_id
                variants = _id_variants(hw_id)
                if not variants:
                    continue
                for key in variants:
                    hw_map[key] = hw
            return hw_map

        odu_hw_map = _build_hw_map(p.outdoor_unit_hardware)
        idu_hw_map = _build_hw_map(p.indoor_unit_hardware)
        ctrl_hw_map = _build_hw_map(p.controller_hardware)

        locations = [Location.from_proto(loc) for loc in p.locations]
        tz = locations[0].timezone if locations else None

        comfort_settings = [ComfortSetting.from_proto(cs) for cs in p.comfort_settings]
        cs_type_by_id: dict[str, ComfortSettingType] = {cs.id: cs.type for cs in comfort_settings}

        spaces: list[Space] = []
        for s in p.spaces:
            space = Space.from_proto(s)
            space.active_comfort_setting_type = cs_type_by_id.get(
                space.controls.comfort_setting_id
            )
            spaces.append(space)

        return cls(
            spaces=spaces,
            indoor_units=[IndoorUnit.from_proto(u, idu_hw_map) for u in p.indoor_units],
            outdoor_units=[OutdoorUnit.from_proto(u, odu_hw_map) for u in p.outdoor_units],
            controllers=[Controller.from_proto(c, ctrl_hw_map) for c in p.controllers],
            quilt_smart_modules=[QuiltSmartModule.from_proto(q) for q in p.quilt_smart_modules],
            comfort_settings=comfort_settings,
            schedule_weeks=[ScheduleWeek.from_proto(w) for w in p.schedule_weeks],
            schedule_days=[ScheduleDay.from_proto(d) for d in p.schedule_days],
            remote_sensors=[RemoteSensor.from_proto(rs) for rs in p.remote_sensors],
            controller_remote_sensors=[
                ControllerRemoteSensor.from_proto(crs) for crs in p.controller_remote_sensors
            ],
            software_update_infos=[
                SoftwareUpdateInfo.from_proto(s) for s in p.software_update_infos
            ],
            locations=locations,
            timezone=tz,
            version=int(getattr(getattr(p, "metadata", None), "version", 0) or 0) or None,
        )
