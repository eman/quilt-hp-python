"""System-level models — system info and full snapshot."""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from quilt_hp.models._helpers import _id_variants, block_updated_at, crossed, header_updated_at
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.controller import Controller
from quilt_hp.models.diagnostics import (
    IndoorUnitDiagnostics,
    OutdoorUnitDiagnostics,
    SystemDiagnostics,
)
from quilt_hp.models.enums import (
    ComfortSettingType,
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

# The fields that ``relationships`` holds: links to other objects.
_RELATIONSHIPS: dict[str, tuple[str, ...]] = {
    "spaces": ("relationships_updated_at", "parent_space_id"),
    "indoor_units": (
        "relationships_updated_at",
        "space_id",
        "hardware_id",
        "qsm_id",
        "outdoor_unit_id",
        "firmware_update_info_id",
    ),
    "outdoor_units": ("relationships_updated_at", "space_id", "firmware_update_info_id"),
    "controllers": (
        "relationships_updated_at",
        "space_id",
        "software_update_info_id",
        "firmware_update_info_id",
    ),
    "quilt_smart_modules": (
        "relationships_updated_at",
        "software_update_info_id",
        "firmware_update_info_id",
    ),
    "remote_sensors": ("relationships_updated_at", "indoor_unit_id"),
    "controller_remote_sensors": ("relationships_updated_at", "controller_id"),
}

_SENSOR_CONTROLS = ("controls_updated_at", "control_mode", "unknown_control_mode")

# For each entity list, the parts that are dated separately: (path to the date, fields it dates).
# A fetch or a late stream update can return an older version of any one of them.
# Lists not named here (comfort settings, schedules, locations, software updates) hold objects that
# are sent whole. They aren't compared: the last to arrive wins, and a fetch replaces them.
_DATED_PARTS: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {
    "spaces": (
        ("state.updated_at", ("state",)),
        ("occupancy.updated_at", ("occupancy",)),
        (
            "controls_updated_at",
            (
                "controls_written_at",
                "controls_updated_at",
                "controls",
                "active_comfort_setting_type",
            ),
        ),
        (
            "settings_updated_at",
            ("settings_written_at", "settings_updated_at", "settings", "name"),
        ),
        ("relationships_updated_at", _RELATIONSHIPS["spaces"]),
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
        ("controls_updated_at", ("controls_written_at", "controls_updated_at", "controls")),
        ("settings_updated_at", ("settings_written_at", "settings_updated_at", "settings")),
        ("relationships_updated_at", _RELATIONSHIPS["indoor_units"]),
    ),
    "outdoor_units": (
        ("state_updated_at", ("state_updated_at", "hvac_state", "unknown_hvac_state")),
        ("performance_data.updated_at", ("performance_data",)),
        ("relationships_updated_at", _RELATIONSHIPS["outdoor_units"]),
    ),
    "controllers": (
        ("state_updated_at", _CONTROLLER_REPORT_FIELDS),
        ("wifi_last_seen", _CONTROLLER_WIFI_FIELDS),
        ("ap_wifi.updated_at", ("ap_wifi",)),
        ("p2p_wifi.updated_at", ("p2p_wifi",)),
        ("local_comms_updated_at", _LOCAL_COMMS_FIELDS),
        (
            "controls_updated_at",
            (
                "controls_written_at",
                "controls_updated_at",
                "remote_sensor_mode",
                "unknown_remote_sensor_mode",
            ),
        ),
        (
            "settings_updated_at",
            ("settings_written_at", "settings_updated_at", "name", "description"),
        ),
        ("relationships_updated_at", _RELATIONSHIPS["controllers"]),
    ),
    "quilt_smart_modules": (
        ("sensors.updated_at", ("sensors",)),
        ("hosted_wifi.updated_at", ("hosted_wifi",)),
        ("ap_wifi.updated_at", ("ap_wifi",)),
        ("p2p_wifi.updated_at", ("p2p_wifi",)),
        ("local_comms_updated_at", _LOCAL_COMMS_FIELDS),
        ("controls_updated_at", ("controls_written_at", "controls_updated_at", "led_color_code")),
        ("relationships_updated_at", _RELATIONSHIPS["quilt_smart_modules"]),
    ),
    "remote_sensors": (
        ("updated_at", _SENSOR_REPORT_FIELDS),
        ("controls_updated_at", _SENSOR_CONTROLS),
        ("relationships_updated_at", _RELATIONSHIPS["remote_sensors"]),
    ),
    "controller_remote_sensors": (
        ("updated_at", _SENSOR_REPORT_FIELDS),
        ("controls_updated_at", _SENSOR_CONTROLS),
        ("relationships_updated_at", _RELATIONSHIPS["controller_remote_sensors"]),
    ),
}


# The fields each block holds, for the blocks whose absence only ``missing_blocks`` shows. (The
# others parse to None.)
_BLOCK_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "spaces": {
        "settings": ("settings", "name"),
        "controls": ("controls", "active_comfort_setting_type"),
        "state": ("state",),
        "relationships": _RELATIONSHIPS["spaces"],
    },
    "indoor_units": {
        "settings": ("settings",),
        "controls": ("controls",),
        "state": ("state",),
        "relationships": _RELATIONSHIPS["indoor_units"],
    },
    "outdoor_units": {
        "state": ("hvac_state", "unknown_hvac_state", "state_updated_at"),
        "relationships": _RELATIONSHIPS["outdoor_units"],
    },
    "controllers": {
        "settings": ("name", "description"),
        "controls": ("remote_sensor_mode", "unknown_remote_sensor_mode"),
        "state": (*_CONTROLLER_REPORT_FIELDS, "state_empty"),
        "relationships": _RELATIONSHIPS["controllers"],
        "hosted_wifi_state": _CONTROLLER_WIFI_FIELDS,
        "local_comms_health": _LOCAL_COMMS_FIELDS,
    },
    "quilt_smart_modules": {
        "controls": ("led_color_code",),
        "relationships": _RELATIONSHIPS["quilt_smart_modules"],
        "local_comms_health": _LOCAL_COMMS_FIELDS,
    },
    "remote_sensors": {
        "controls": _SENSOR_CONTROLS,
        "state": _SENSOR_REPORT_FIELDS,
        "relationships": _RELATIONSHIPS["remote_sensors"],
    },
    "controller_remote_sensors": {
        "controls": _SENSOR_CONTROLS,
        "state": _SENSOR_REPORT_FIELDS,
        "relationships": _RELATIONSHIPS["controller_remote_sensors"],
    },
}

_HARDWARE_FIELDS = ("model_sku", "serial_number", "firmware_version", "manufactured_at")
# An indoor unit's, which belong to its ``hardware_id``.
_INDOOR_HARDWARE_FIELDS = (*_HARDWARE_FIELDS, "unit_serial_number", "smart_module_serial_number")

# Fields that are None when an update doesn't have them, and then keep their value: blocks that
# parse to None, the dates of other blocks, and what only a full snapshot has (hardware).
_KEPT_IF_NONE: dict[str, tuple[str, ...]] = {
    "spaces": (
        "occupancy",
        "created_at",
        "controls_written_at",
        "controls_updated_at",
        "settings_written_at",
        "settings_updated_at",
    ),
    "indoor_units": (
        "hvac_inputs",
        "conditions",
        "commands",
        "performance_data",
        "performance_metrics",
        "presence",
        "occupancy",
        "climate",
        "test_state",
        *_INDOOR_HARDWARE_FIELDS,
        "created_at",
        "controls_written_at",
        "controls_updated_at",
        "settings_written_at",
        "settings_updated_at",
    ),
    "outdoor_units": ("performance_data", *_HARDWARE_FIELDS, "port_count", "created_at"),
    "controllers": (
        "ap_wifi",
        "p2p_wifi",
        *_HARDWARE_FIELDS,
        "created_at",
        "controls_written_at",
        "controls_updated_at",
        "settings_written_at",
        "settings_updated_at",
    ),
    "quilt_smart_modules": (
        "sensors",
        "hosted_wifi",
        "ap_wifi",
        "p2p_wifi",
        "created_at",
        "controls_written_at",
        "controls_updated_at",
    ),
    "remote_sensors": ("mac",),
    "controller_remote_sensors": ("mac",),
}


# The configuration among ``_DATED_PARTS``, and the block that holds it. Everything else is a
# device report. The header's date doesn't count: an automatic change, such as a room returning
# from Away, can bring back one from long before.
_CONFIG_BLOCKS = {
    "controls_updated_at": "controls",
    "settings_updated_at": "settings",
    "relationships_updated_at": "relationships",
}

# Stands for the object as a whole, in place of a path: when it was added or removed.
_OBJECT = ""
# Stands for everything in a software update record.
_RECORD = "attributes"

# Dates that lay in the future when we first got them, and when that was, by path.
type _Received = Mapping[str, Mapping[datetime, datetime]]

# Fields that hold when we got a report with such a date, and the path to that date.
_RECEIPT_FIELDS = {
    "indoor_units": {
        "state_received_at": "state.updated_at",
        "test_state_received_at": "test_state.updated_at",
    },
    "controllers": {"state_received_at": "state_updated_at"},
}

# How many such dates to remember for each part: enough for copies that arrive late or twice.
_MAX_RECEIVED = 16


def _date(entity: object, path: str) -> datetime | None:
    value: Any = entity
    for name in path.split("."):
        value = getattr(value, name, None)
    return cast("datetime | None", value)


def _is_newer(previous: datetime | None, current: datetime | None) -> bool:
    """True if ``previous`` is the later date; False if either is missing."""
    return previous is not None and current is not None and previous > current


def _believable_date(entity: object, path: str, received: _Received) -> datetime | None:
    """When this part changed or was reported, as far as its date can be believed.

    Whoever changed it, or the device, dated it, maybe with a fast clock. It can't be from after we
    got it.
    If it lies in the future and we don't know when we got it, it says nothing.
    """
    date = _date(entity, path)
    if date is None:
        return None
    if (first := received.get(path, {}).get(date)) is not None:
        return first
    return date if date <= datetime.now(UTC) else None


def _newer_parts(
    kind: str,
    previous: object,
    current: object,
    *,
    previous_received: _Received,
    received: _Received,
    skip: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The parts of ``previous`` with a later date than in ``current``, but not those in ``skip``.

    A part without a date on either side is never kept: an absent state means offline.

    Reports that ``crossed`` go by their own dates.
    """
    kept: dict[str, Any] = {}
    for path, names in _DATED_PARTS.get(kind, ()):
        if path in skip:
            continue
        before = _believable_date(previous, path, previous_received)
        now = _believable_date(current, path, received)
        dates = _date(previous, path), _date(current, path)
        both_wrong = before != dates[0] and now != dates[1]
        if path not in _CONFIG_BLOCKS and both_wrong and crossed(before, now):
            before, now = dates
        if _is_newer(before, now):
            kept.update({name: getattr(previous, name) for name in names})
    return kept


def _same_hardware(a: IndoorUnit, b: IndoorUnit) -> bool:
    """True if both name the same hardware, in whichever form, or neither names any."""
    if not a.hardware_id or not b.hardware_id:
        return not a.hardware_id and not b.hardware_id
    return not _id_variants(a.hardware_id).isdisjoint(_id_variants(b.hardware_id))


def _merged[T](kind: str, previous: T, update: T, newer: dict[str, Any]) -> T:
    """``update`` with ``newer`` and what it lacks taken from ``previous``."""
    old, new = cast("Any", previous), cast("Any", update)
    kept = dict(newer)
    names = [name for name in _KEPT_IF_NONE[kind] if getattr(new, name) is None]
    for block in new.missing_blocks:
        names += _BLOCK_FIELDS[kind][block]
    if not getattr(new, "system_id", True):
        names.append("system_id")
    kept.update({name: getattr(old, name) for name in names})
    if (
        kind == "indoor_units"
        and "relationships" not in new.missing_blocks
        and not _same_hardware(old, new)
    ):
        # Whichever hardware ID is used, the other one's details don't belong to it.
        source = old if "hardware_id" in newer else new
        kept.update({name: getattr(source, name) for name in _INDOOR_HARDWARE_FIELDS})
    if new.missing_blocks:
        kept["missing_blocks"] = new.missing_blocks & old.missing_blocks
    return cast("T", replace(new, **kept)) if kept else update


@dataclass(slots=True)
class Location:
    """A Quilt location with global settings like schedule execution state."""

    id: str
    name: str
    system_id: str
    timezone: str
    schedule_paused: bool  # True when SCHEDULE_EXECUTION_PAUSED
    updated_at: datetime | None = None
    attributes_updated_at: datetime | None = None
    """``attributes.updated_ts``: when the name or timezone last changed."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: when schedules were last paused or resumed."""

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
            attributes_updated_at=block_updated_at(proto, "attributes"),
            controls_updated_at=block_updated_at(proto, "controls"),
        )


@dataclass(slots=True)
class SystemInfo:
    """Basic system metadata from ListSystems."""

    id: str
    name: str
    timezone: str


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
    """``HomeDatastoreSystem.metadata.version``: epoch nanoseconds of the last write to controls,
    settings or configuration (including automatic writes such as auto-away switching a comfort
    setting). Telemetry does not advance it. See ``QuiltClient.get_system_version()``.
    """
    _removed: set[tuple[str, str]] = field(
        default_factory=set, init=False, repr=False, compare=False
    )
    # ``time.monotonic()`` when the fetch began; None if this didn't come from the client.
    _fetch_started: float | None = field(default=None, init=False, repr=False, compare=False)
    # When the lists of objects were last known to be complete: when the latest fetch among this one
    # and those merged into it began. None if this didn't come from the client.
    _lists_known_at: float | None = field(default=None, init=False, repr=False, compare=False)
    # When each part of the configuration was last known to be current, if later than the fetch:
    # (list, object ID, path in ``_DATED_PARTS``, ``_OBJECT`` or ``_RECORD``) -> ``time.monotonic()``.
    # ``_OBJECT`` tells when the object was added or removed.
    _changed: dict[tuple[str, str, str], float] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )
    # For each part in ``_DATED_PARTS``, the dates that lay in the future when we first got them,
    # and when that was. Without this a wrong date would be believed once it had passed.
    _received: dict[tuple[str, str, str], dict[datetime, datetime]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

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
        if getattr(self, "_changed", None) is None:
            self._changed = {}
        self._changed[attr, entity_id, _OBJECT] = time.monotonic()
        items = getattr(self, attr)
        kept = [item for item in items if item.id != entity_id]
        setattr(self, attr, kept)
        if kind == "location":
            self._set_timezone()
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
        it count.

        Each device report (state, presence, occupancy, …) is compared by its own timestamp.
        Controls, settings and relationships of rooms, devices and sensors are taken from the
        fetch, unless ``previous`` got them after this fetch began, from an update or a later
        fetch. The later date then decides. The same goes for a snapshot that didn't come from
        ``QuiltClient.get_snapshot()``, since it is not known when it was fetched.
        What comfort settings, schedules, locations and software updates hold always comes from
        this snapshot, even if an update changed them during the fetch. One exception: a software
        update that ``previous`` learned is finished after this fetch began stays finished.

        Which objects there are also comes from this snapshot, except ones that ``previous`` added
        or removed after this fetch began, by an update, ``remove()`` or a later fetch. If it is not
        known whether that was after this fetch began, this snapshot decides. A device it reports
        with no state is offline, whatever ``previous`` has.
        """
        if previous is self:
            return
        self._keep_newer_objects(previous)
        self._keep_finished_updates(previous)
        for kind, parts in _DATED_PARTS.items():
            config = [path for path, _ in parts if path in _CONFIG_BLOCKS]
            old = {entity.id: entity for entity in getattr(previous, kind)}
            entities = getattr(self, kind)
            for i, entity in enumerate(entities):
                if entity.id not in old:
                    continue
                skip = frozenset(
                    path
                    for path in config
                    if not self._may_be_outdated(previous, (kind, entity.id, path))
                )
                theirs = previous._received_dates(kind, entity.id)
                for path, dates in theirs.items():
                    in_use = (_date(old[entity.id], path), _date(entity, path))
                    for date, received_at in dates.items():
                        self._remember_received((kind, entity.id, path), date, received_at, in_use)
                newer = _newer_parts(
                    kind,
                    old[entity.id],
                    entity,
                    previous_received=theirs,
                    received=self._received_dates(kind, entity.id),
                    skip=skip,
                )
                if "hardware_id" in newer and not _same_hardware(old[entity.id], entity):
                    # The fetched details are those of the other hardware.
                    newer |= {n: getattr(old[entity.id], n) for n in _INDOOR_HARDWARE_FIELDS}
                if newer:
                    entities[i] = replace(entity, **newer)
                self._note_state_receipt(kind, entities[i])
        for space in self.spaces:
            self.enrich_space(space)

    def _keep_newer_objects(self, previous: SystemSnapshot) -> None:
        """Add and remove what ``previous`` did after our fetch began: see above."""
        lists_known = [
            t for t in (self._lists_known_at, previous._lists_known_at) if t is not None
        ]
        for kind, attr in _SNAPSHOT_LISTS.items():
            entities = getattr(self, attr)
            ours = {entity.id for entity in entities}
            theirs = {entity.id: entity for entity in getattr(previous, attr)}
            gone = {entity_id for of, entity_id in previous._removed if of == kind}
            added, dropped = [], set()
            for entity_id in dict.fromkeys([*ours, *theirs, *gone]):
                key = (attr, entity_id, _OBJECT)
                known, at = self._existence_known_at(key), previous._existence_known_at(key)
                if self._lists_known_at is None or known is None or at is None:
                    continue
                if at >= known:
                    if at > max(lists_known):  # for a fetch that overlaps this one
                        self._changed[key] = at
                    if entity_id in ours and entity_id not in theirs:
                        dropped.add(entity_id)
                    elif entity_id in theirs and entity_id not in ours:
                        # A copy: later updates to one snapshot must not change the other.
                        added.append(replace(theirs[entity_id]))
                        self._removed.discard((kind, entity_id))
                        continue
                if entity_id not in ours:
                    gone.add(entity_id)
            if added or dropped:
                setattr(self, attr, [e for e in entities if e.id not in dropped] + added)
                if attr == "locations":
                    self._set_timezone()
            # An update that was in flight when the object was removed can still arrive.
            have = {entity.id for entity in getattr(self, attr)}
            self._removed |= {(kind, entity_id) for entity_id in (gone | dropped) - have}
        if self._lists_known_at is not None:
            self._lists_known_at = max(lists_known)

    def _keep_finished_updates(self, previous: SystemSnapshot) -> None:
        """Keep "nothing pending" where ``previous`` learned it after our fetch began.

        No more updates follow that record, so if the fetch undid it, the software update would look
        pending until the next fetch. Other changes are soon followed by another update. If a later
        fetch found something pending, that counts instead.
        """
        if self._fetch_started is None:
            return
        old = {info.id: info for info in previous.software_update_infos}
        for i, info in enumerate(self.software_update_infos):
            if (held := old.get(info.id)) is None:
                continue
            key = ("software_update_infos", info.id, _RECORD)
            known, at = self._known_at(key), previous._known_at(key)
            if known is not None and at is not None and at >= known:
                self._changed[key] = at
                if held._nothing_pending != info._nothing_pending:
                    self.software_update_infos[i] = replace(held)

    def _existence_known_at(self, key: tuple[str, str, str]) -> float | None:
        """When we last learned whether this object exists, or None if that isn't known."""
        known = (self._changed.get(key), self._lists_known_at)
        return max((t for t in known if t is not None), default=None)

    def _set_timezone(self) -> None:
        self.timezone = self.locations[0].timezone if self.locations else None

    def _may_be_outdated(self, previous: SystemSnapshot, key: tuple[str, str, str]) -> bool:
        """True if ``previous`` may have got this part of the configuration after our fetch began.

        We then have it as of that moment too, whichever version is kept.
        """
        at = previous._known_at(key)
        if self._fetch_started is None or at is None:
            return True
        if at < self._fetch_started:
            return False
        self._changed[key] = max(at, self._changed.get(key, at))
        return True

    def _known_at(self, key: tuple[str, str, str]) -> float | None:
        """When we last got this part of the configuration, or None if that isn't known."""
        known = (self._changed.get(key), self._fetch_started)
        return max((t for t in known if t is not None), default=None)

    def _mark_fetched(self, started: float) -> None:
        """Note that the client fetched this snapshot, beginning at ``started``."""
        self._fetch_started = self._lists_known_at = started
        # Changes made during the fetch may be missing from it, so they count as later.
        began = datetime.now(UTC) - timedelta(seconds=time.monotonic() - started)
        for kind in _DATED_PARTS:
            for entity in getattr(self, kind):
                self._note_future_dates(kind, entity, began)
                self._note_state_receipt(kind, entity)

    def _remember_received(
        self,
        key: tuple[str, str, str],
        date: datetime,
        received_at: datetime,
        in_use: tuple[datetime | None, ...],
    ) -> None:
        """Note when we got ``date``; forget the oldest beyond the limit, but none ``in_use``."""
        dates = self._received.setdefault(key, {})
        dates[date] = min(received_at, dates.get(date, received_at))
        if len(dates) > _MAX_RECEIVED:
            del dates[min(dates.keys() - set(in_use), key=lambda d: dates[d])]

    def _received_dates(self, attr: str, entity_id: str) -> dict[str, dict[datetime, datetime]]:
        """This object's entries in ``_received``, by path."""
        return {
            path: dict(self._received[attr, entity_id, path])
            for path, _ in _DATED_PARTS.get(attr, ())
            if (attr, entity_id, path) in self._received
        }

    def _note_future_dates(
        self,
        attr: str,
        entity: Any,
        received_at: datetime | None = None,
        *,
        held: object = None,
    ) -> None:
        """Remember when we got dates that still lie in the future (``received_at``, or now).

        A date between the start of a fetch and now isn't one: the fetch can include a report made
        while it ran, which must beat an earlier one that was streamed meanwhile.
        ``held`` is the copy we have, whose dates must not be forgotten.

        An update that waited to be delivered says itself when it came: see ``_RECEIPT_FIELDS``.
        """
        came_at = {
            path: getattr(entity, name) for name, path in _RECEIPT_FIELDS.get(attr, {}).items()
        }
        now = datetime.now(UTC)
        for path, _ in _DATED_PARTS.get(attr, ()):
            date = _date(entity, path)
            came = came_at.get(path)
            if date is not None and (date > now or came is not None):
                in_use = (_date(held, path), date)
                first = received_at or came or now
                self._remember_received((attr, entity.id, path), date, first, in_use)

    def _note_state_receipt(self, attr: str, entity: Any) -> None:
        """Tell a unit or Dial when we got its state, if that is dated later: see ``is_online``.

        And a unit's ``test_state``: see ``effective_test_mode``.
        """
        for name, path in _RECEIPT_FIELDS.get(attr, {}).items():
            dates = self._received.get((attr, entity.id, path), {})
            date = _date(entity, path)
            setattr(entity, name, dates.get(date) if date is not None else None)

    def _note_changes(self, attr: str, update: object, kept: dict[str, Any]) -> None:
        """Record when the configuration in ``update`` arrived, except what was ``kept`` instead."""
        entity = cast("Any", update)
        missing: frozenset[str] = getattr(entity, "missing_blocks", frozenset())
        for path, _ in _DATED_PARTS.get(attr, ()):
            block = _CONFIG_BLOCKS.get(path)
            if block is not None and block not in missing and path not in kept:
                self._changed[attr, entity.id, path] = time.monotonic()
        if attr == "software_update_infos":
            key = (attr, entity.id, _RECORD)
            if entity._nothing_pending:
                self._changed[key] = time.monotonic()
            else:  # may be an old one that arrived late, so it must not outrank a fetch
                self._changed.pop(key, None)

    def _apply[T](self, kind: str, entity: T) -> T:
        """Merge (or add) an update; returns the object as the snapshot now has it.

        Devices, sensors and rooms are merged: blocks the update leaves out, or has an older
        version of, keep their value. Other objects are sent whole and replaced, whatever their
        date: the last to arrive wins.
        """
        entity_id = cast("Any", entity).id
        if self._is_removed(kind, entity_id):
            return entity
        attr = _SNAPSHOT_LISTS[kind]
        items: list[T] = getattr(self, attr)
        for name in ("_changed", "_received"):
            if getattr(self, name, None) is None:  # built without __init__, as in ``remove``
                setattr(self, name, {})
        for i, existing in enumerate(items):
            if cast("Any", existing).id != entity_id:
                continue
            held = self._received_dates(attr, entity_id)
            self._note_future_dates(attr, entity, held=existing)
            newer = _newer_parts(
                attr,
                existing,
                entity,
                previous_received=held,
                received=self._received_dates(attr, entity_id),
            )
            self._note_changes(attr, entity, newer)
            if attr in _BLOCK_FIELDS:
                entity = _merged(attr, existing, entity, newer)
            self._note_state_receipt(attr, entity)
            items[i] = entity
            return entity
        self._note_future_dates(attr, entity)
        self._note_state_receipt(attr, entity)
        self._note_changes(attr, entity, {})
        self._changed[attr, entity_id, _OBJECT] = time.monotonic()
        items.append(entity)
        return entity

    def apply_space(self, space: Space) -> Space:
        """Merge a stream-updated Space into the snapshot and return the merged room.

        Also resolves its comfort-setting type, which ``is_away`` and ``is_off`` need.
        """
        if not self._is_removed("space", space.id):
            self.enrich_space(space)
        return self._apply("space", space)

    def apply_indoor_unit(self, idu: IndoorUnit) -> IndoorUnit:
        """Merge a stream-updated IndoorUnit into the snapshot and return the merged unit.

        Hardware info only comes with a full snapshot, so it is kept. An update can also arrive
        late, after a fetch that returned a later report: each report older than the existing
        one (by its ``updated_at``) is ignored.
        """
        return self._apply("indoor_unit", idu)

    def apply_outdoor_unit(self, odu: OutdoorUnit) -> OutdoorUnit:
        """Merge a stream-updated OutdoorUnit into the snapshot and return the merged unit."""
        return self._apply("outdoor_unit", odu)

    def apply_controller(self, ctrl: Controller) -> Controller:
        """Merge a stream-updated Controller into the snapshot and return the merged Dial.

        A ``state`` that was sent empty is not a missing one: the Dial went offline, so its old
        readings and timestamp go.
        """
        return self._apply("controller", ctrl)

    def apply_qsm(self, qsm: QuiltSmartModule) -> QuiltSmartModule:
        """Merge a stream-updated QuiltSmartModule into the snapshot and return the result."""
        return self._apply("qsm", qsm)

    def apply_remote_sensor(self, rs: RemoteSensor) -> RemoteSensor:
        """Merge a stream-updated RemoteSensor into the snapshot and return the result."""
        return self._apply("remote_sensor", rs)

    def apply_controller_remote_sensor(
        self, crs: ControllerRemoteSensor
    ) -> ControllerRemoteSensor:
        """Merge a stream-updated ControllerRemoteSensor into the snapshot and return it."""
        return self._apply("controller_remote_sensor", crs)

    def apply_software_update_info(self, sui: SoftwareUpdateInfo) -> SoftwareUpdateInfo:
        """Patch a stream-updated SoftwareUpdateInfo (sent whole) into the snapshot.

        An all-empty record is a real state: no update pending.
        """
        return self._apply("software_update_info", sui)

    def apply_comfort_setting(self, setting: ComfortSetting) -> ComfortSetting:
        """Patch a stream-updated comfort preset into the snapshot.

        The stream sends presets whole, so the preset is replaced; an older copy is ignored.
        Rooms are re-enriched, since ``Space.active_comfort_setting_type`` comes from presets.
        """
        result = self._apply("comfort_setting", setting)
        for space in self.spaces:
            self.enrich_space(space)
        return result

    def apply_schedule_day(self, day: ScheduleDay) -> ScheduleDay:
        """Patch a stream-updated schedule day (sent whole) into the snapshot."""
        return self._apply("schedule_day", day)

    def apply_schedule_week(self, week: ScheduleWeek) -> ScheduleWeek:
        """Patch a stream-updated schedule week (sent whole) into the snapshot."""
        return self._apply("schedule_week", week)

    def apply_location(self, location: Location) -> Location:
        """Patch a stream-updated location (sent whole), e.g. schedules paused or resumed."""
        result = self._apply("location", location)
        if self.locations:
            self._set_timezone()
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
