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
        (
            "settings_written_at",
            ("settings_written_at", "settings_updated_at", "settings", "name"),
        ),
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
        ("settings_written_at", ("settings_written_at", "settings_updated_at", "settings")),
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
        (
            "settings_written_at",
            ("settings_written_at", "settings_updated_at", "name", "description"),
        ),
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


# The fields each block holds, for the blocks whose absence only ``missing_blocks`` shows. (The
# others parse to None.)
_BLOCK_FIELDS: dict[str, dict[str, tuple[str, ...]]] = {
    "spaces": {
        "settings": ("settings", "name"),
        "controls": ("controls", "active_comfort_setting_type"),
        "state": ("state",),
        "relationships": ("parent_space_id",),
    },
    "indoor_units": {
        "settings": ("settings",),
        "controls": ("controls",),
        "state": ("state",),
        "relationships": (
            "space_id",
            "hardware_id",
            "qsm_id",
            "outdoor_unit_id",
            "firmware_update_info_id",
        ),
    },
    "outdoor_units": {
        "state": ("hvac_state", "unknown_hvac_state", "state_updated_at"),
        "relationships": ("space_id", "firmware_update_info_id"),
    },
    "controllers": {
        "settings": ("name", "description"),
        "controls": ("remote_sensor_mode", "unknown_remote_sensor_mode"),
        "state": (*_CONTROLLER_REPORT_FIELDS, "state_empty"),
        "relationships": ("space_id", "software_update_info_id", "firmware_update_info_id"),
        "hosted_wifi_state": _CONTROLLER_WIFI_FIELDS,
        "local_comms_health": _LOCAL_COMMS_FIELDS,
    },
    "quilt_smart_modules": {
        "controls": ("led_color_code",),
        "relationships": ("software_update_info_id", "firmware_update_info_id"),
        "local_comms_health": _LOCAL_COMMS_FIELDS,
    },
    "remote_sensors": {
        "controls": ("control_mode", "unknown_control_mode"),
        "state": _SENSOR_REPORT_FIELDS,
        "relationships": ("indoor_unit_id",),
    },
    "controller_remote_sensors": {
        "controls": ("control_mode", "unknown_control_mode"),
        "state": _SENSOR_REPORT_FIELDS,
        "relationships": ("controller_id",),
    },
}

_HARDWARE_FIELDS = ("model_sku", "serial_number", "firmware_version", "manufactured_at")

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
        *_HARDWARE_FIELDS,
        "unit_serial_number",
        "smart_module_serial_number",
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


# How far ahead of the local clock a change may be dated and still be believed.
_CLOCK_TOLERANCE = timedelta(seconds=10)

# A block dated this much later than its header was not written along with it. A smaller gap
# can be the wrong clock (or time zone) of whoever changed it.
_HEADER_GAP = timedelta(days=1)

# The date a block carries itself, for each path in ``_DATED_PARTS`` that is a header date.
# (Only presets have ``attributes_updated_at``; for others ``updated_at`` stands alone.)
_OWN_DATES = {
    "controls_written_at": "controls_updated_at",
    "settings_written_at": "settings_updated_at",
    "updated_at": "attributes_updated_at",
}


def _date(entity: object, path: str) -> datetime | None:
    value: Any = entity
    for name in path.split("."):
        value = getattr(value, name, None)
    return cast("datetime | None", value)


def _is_newer(previous: datetime | None, current: datetime | None) -> bool:
    """True if ``previous`` is the later date; False if either is missing."""
    return previous is not None and current is not None and previous > current


def _believable(changed: datetime | None) -> bool:
    """False for a date in the future: the clock that set it is wrong."""
    return changed is not None and changed <= datetime.now(UTC) + _CLOCK_TOLERANCE


def _stored_at(written: datetime | None, changed: datetime | None) -> datetime | None:
    """When a block was stored: its header's date, unless that isn't about this block.

    An automatic change, such as a room returning from Away, can bring back a header date from
    long before. The block's own date is then the only one that says when it changed.
    """
    if (
        written is not None
        and changed is not None
        and changed - written > _HEADER_GAP
        and _believable(changed)
    ):
        return changed
    return written


def _is_newer_part(path: str, previous: object, current: object) -> bool:
    """True if ``previous`` has the later version of the part dated by ``path``.

    A header date decides when it differs, unless it isn't about its block (see ``_stored_at``)
    and the blocks' own dates don't confirm the order. Automatic changes may not
    advance the header date, so for equal ones the block's own date decides, unless it lies in
    the future: it would then outrank every later change.
    """
    before, now = _date(previous, path), _date(current, path)
    own = _OWN_DATES.get(path)
    if own is None:
        return _is_newer(before, now)
    changed_before, changed_now = _date(previous, own), _date(current, own)
    if before != now:
        newer = _is_newer(before, now)
        own_dates_agree = (
            _is_newer(changed_before, changed_now)
            if newer
            else _is_newer(changed_now, changed_before)
        )
        if own_dates_agree:
            return newer
        return _is_newer(_stored_at(before, changed_before), _stored_at(now, changed_now))
    return (
        before is not None
        and _is_newer(changed_before, changed_now)
        and _believable(changed_before)
    )


def _newer_parts(kind: str, previous: object, current: object) -> dict[str, Any]:
    """The parts of ``previous`` with a later date than in ``current``.

    A part without a date on either side is never kept: an absent state means offline.
    """
    kept: dict[str, Any] = {}
    for path, names in _DATED_PARTS[kind]:
        if _is_newer_part(path, previous, current):
            every = (f.name for f in fields(cast("Any", previous)) if f.init)
            kept.update({name: getattr(previous, name) for name in names or every})
    return kept


def _merged[T](kind: str, previous: T, update: T) -> T:
    """``update`` with what it lacks, or has an older version of, taken from ``previous``."""
    old, new = cast("Any", previous), cast("Any", update)
    kept = _newer_parts(kind, old, new)
    names = [name for name in _KEPT_IF_NONE[kind] if getattr(new, name) is None]
    for block in new.missing_blocks:
        names += _BLOCK_FIELDS[kind][block]
    if not getattr(new, "system_id", True):
        names.append("system_id")
    kept.update({name: getattr(old, name) for name in names})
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
        ``settings_written_at``, and presets by ``updated_at``, which the server sets. They go
        by their own date (``controls_updated_at``, ``settings_updated_at``,
        ``attributes_updated_at``) if the server's dates are equal, or if the two orders differ
        and their own is over a day later than the server's. The set of devices always comes
        from this snapshot, as does a device it reports with no state (offline).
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

    def _apply[T](self, kind: str, entity: T) -> T:
        """Merge (or add) an update; returns the object as the snapshot now has it.

        Devices, sensors and rooms are merged: blocks the update leaves out, or has an older
        version of, keep their value. Other objects are sent whole, so they are replaced,
        unless the update is an older copy.
        """
        entity_id = cast("Any", entity).id
        if self._is_removed(kind, entity_id):
            return entity
        attr = _SNAPSHOT_LISTS[kind]
        items: list[T] = getattr(self, attr)
        for i, existing in enumerate(items):
            if cast("Any", existing).id != entity_id:
                continue
            if attr in _BLOCK_FIELDS:
                entity = _merged(attr, existing, entity)
            elif _newer_parts(attr, existing, entity):
                return existing
            items[i] = entity
            return entity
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
