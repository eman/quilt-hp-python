"""Remote sensor and ControllerRemoteSensor models.

RemoteSensor: standalone BLE temperature/humidity puck linked to an IndoorUnit.
  - Proto field 12 in HomeDatastoreSystem (empty if no sensors paired).

ControllerRemoteSensor: sensor capability of a Controller (Dial) for zones.
  - Proto field 16 in HomeDatastoreSystem (empty if sensor mode not configured).
  - Shares RemoteSensorState and RemoteSensorAttributes with RemoteSensor.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, NamedTuple, cast

from quilt_hp.models._helpers import (
    block_updated_at,
    enum_or,
    missing_blocks,
    present_submsg,
    timestamp_or_none,
    unknown_value,
)
from quilt_hp.models.enums import RemoteSensorControlMode


class _SensorReadings(NamedTuple):
    ambient_temperature_c: float | None = None
    humidity_percent: float | None = None
    battery_level_percent: float | None = None
    signal_level_dbm: int | None = None
    measurement_changed_at: datetime | None = None
    sequence_number: int | None = None
    updated_at: datetime | None = None


def _parse_state(s: object | None) -> _SensorReadings:
    """Return the readings in a ``RemoteSensorState``.

    ``s`` is ``None`` when the ``state`` sub-message was absent from the wire
    (sparse stream diff) — all readings are then ``None`` so that
    ``SystemSnapshot.apply_*`` preserves existing values.
    """
    if s is None:
        return _SensorReadings()
    return _SensorReadings(
        ambient_temperature_c=getattr(s, "ambient_temperature_c", None),
        humidity_percent=getattr(s, "humidity_percent", None),
        battery_level_percent=getattr(s, "battery_level_percent", None),
        signal_level_dbm=getattr(s, "signal_level_dbm", None),
        measurement_changed_at=timestamp_or_none(getattr(s, "measurement_changed_ts", None)),
        # proto3 int32 has no presence: an unset counter reads 0, reported here as None
        sequence_number=getattr(s, "sequence_number", 0) or None,
        updated_at=timestamp_or_none(getattr(s, "updated_ts", None)),
    )


def _parse_control_mode(proto: object) -> RemoteSensorControlMode:
    controls = cast("Any", present_submsg(proto, "controls"))
    if controls is None:
        return RemoteSensorControlMode.UNSPECIFIED
    return enum_or(
        RemoteSensorControlMode, controls.control_mode, RemoteSensorControlMode.UNSPECIFIED
    )


def _parse_unknown_control_mode(proto: object) -> int:
    controls = cast("Any", present_submsg(proto, "controls"))
    if controls is None:
        return 0
    return unknown_value(RemoteSensorControlMode, controls.control_mode)


def _parse_mac(proto: object) -> str | None:
    attributes = cast("Any", present_submsg(proto, "attributes"))
    if attributes is None:
        return None
    return attributes.mac or None


@dataclass(slots=True)
class RemoteSensor:
    """A standalone BLE remote sensor linked to an IndoorUnit."""

    id: str
    indoor_unit_id: str
    mac: str | None
    ambient_temperature_c: float | None
    humidity_percent: float | None
    battery_level_percent: float | None
    signal_level_dbm: int | None
    control_mode: RemoteSensorControlMode
    measurement_changed_at: datetime | None = None
    """When the sensor last reported a new reading (``RemoteSensorState.measurement_changed_ts``).

    Unlike the state's ``updated_ts``, this does not advance when the cloud re-publishes an
    unchanged reading. None when not reported.
    """
    sequence_number: int | None = None
    """The sensor's report counter (``RemoteSensorState.sequence_number``); None when not reported."""
    unknown_control_mode: int = 0  # wire value of control_mode if not known here, else 0
    updated_at: datetime | None = None
    """When the readings were last published (``RemoteSensorState.updated_ts``)."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: when ``control_mode`` last changed."""
    relationships_updated_at: datetime | None = None
    """``relationships.updated_ts``: when the links to other objects last changed."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``state``, ``controls``, ``relationships``.
    The fields they hold are then placeholders, not values."""

    @classmethod
    def from_proto(cls, proto: object) -> RemoteSensor:
        """Construct from a protobuf RemoteSensor message."""
        st = _parse_state(present_submsg(proto, "state"))
        rel = cast("Any", present_submsg(proto, "relationships"))
        return cls(
            id=cast("Any", proto).header.object_id,
            indoor_unit_id=rel.indoor_unit_id if rel is not None else "",
            mac=_parse_mac(proto),
            ambient_temperature_c=st.ambient_temperature_c,
            humidity_percent=st.humidity_percent,
            battery_level_percent=st.battery_level_percent,
            signal_level_dbm=st.signal_level_dbm,
            control_mode=_parse_control_mode(proto),
            unknown_control_mode=_parse_unknown_control_mode(proto),
            measurement_changed_at=st.measurement_changed_at,
            sequence_number=st.sequence_number,
            updated_at=st.updated_at,
            controls_updated_at=block_updated_at(proto, "controls"),
            relationships_updated_at=block_updated_at(proto, "relationships"),
            missing_blocks=missing_blocks(proto, "state", "controls", "relationships"),
        )


@dataclass(slots=True)
class ControllerRemoteSensor:
    """The remote-sensor capability of a Controller (Dial).

    When a Dial's remote_sensor_control_mode is ENABLED, the system creates a
    ControllerRemoteSensor entity to expose its temperature/humidity readings
    as a zone control input. Linked to a Controller via controller_id.
    """

    id: str
    controller_id: str
    mac: str | None
    ambient_temperature_c: float | None
    humidity_percent: float | None
    battery_level_percent: float | None
    signal_level_dbm: int | None
    control_mode: RemoteSensorControlMode
    measurement_changed_at: datetime | None = None
    """When the sensor last reported a new reading (``RemoteSensorState.measurement_changed_ts``).

    Unlike the state's ``updated_ts``, this does not advance when the cloud re-publishes an
    unchanged reading. None when not reported.
    """
    sequence_number: int | None = None
    """The sensor's report counter (``RemoteSensorState.sequence_number``); None when not reported."""
    unknown_control_mode: int = 0  # wire value of control_mode if not known here, else 0
    updated_at: datetime | None = None
    """When the readings were last published (``RemoteSensorState.updated_ts``)."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: when ``control_mode`` last changed."""
    relationships_updated_at: datetime | None = None
    """``relationships.updated_ts``: when the links to other objects last changed."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``state``, ``controls``, ``relationships``.
    The fields they hold are then placeholders, not values."""

    @classmethod
    def from_proto(cls, proto: object) -> ControllerRemoteSensor:
        """Construct from a protobuf ControllerRemoteSensor message."""
        st = _parse_state(present_submsg(proto, "state"))
        rel = cast("Any", present_submsg(proto, "relationships"))
        return cls(
            id=cast("Any", proto).header.object_id,
            controller_id=rel.controller_id if rel is not None else "",
            mac=_parse_mac(proto),
            ambient_temperature_c=st.ambient_temperature_c,
            humidity_percent=st.humidity_percent,
            battery_level_percent=st.battery_level_percent,
            signal_level_dbm=st.signal_level_dbm,
            control_mode=_parse_control_mode(proto),
            unknown_control_mode=_parse_unknown_control_mode(proto),
            measurement_changed_at=st.measurement_changed_at,
            sequence_number=st.sequence_number,
            updated_at=st.updated_at,
            controls_updated_at=block_updated_at(proto, "controls"),
            relationships_updated_at=block_updated_at(proto, "relationships"),
            missing_blocks=missing_blocks(proto, "state", "controls", "relationships"),
        )
