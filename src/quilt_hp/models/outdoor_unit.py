"""Outdoor unit model — compressor/condenser."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from quilt_hp.models._helpers import (
    block_updated_at,
    enum_or,
    lookup_hardware,
    missing_blocks,
    present_submsg,
    timestamp_or_none,
    unknown_value,
)
from quilt_hp.models.enums import HVACState


@dataclass(slots=True)
class OutdoorUnitPerformanceData:
    """Raw ODU compressor telemetry."""

    measurement_interval_s: float
    energy_measurement_j: float
    compressor_frequency_hz: float
    ambient_temperature_c: float
    coil_temperature_c: float
    exhaust_temperature_c: float
    high_pressure_kpa: float
    low_pressure_kpa: float
    updated_at: datetime | None = None


@dataclass(slots=True)
class OutdoorUnit:
    """A Quilt outdoor unit (compressor)."""

    id: str
    system_id: str
    space_id: str
    hvac_state: HVACState
    model_sku: str | None
    serial_number: str | None
    firmware_version: str | None
    firmware_update_info_id: str | None
    performance_data: OutdoorUnitPerformanceData | None
    port_count: int | None = None
    """How many indoor units the outdoor unit can serve (``OutdoorUnitHardware.num_ports``)."""
    manufactured_at: datetime | None = None
    """``OutdoorUnitHardware.production_ts``."""
    created_at: datetime | None = None
    """When this outdoor unit was added to the system."""
    unknown_hvac_state: int = 0  # wire value of hvac_state if not known here, else 0
    state_updated_at: datetime | None = None
    """When ``hvac_state`` was reported."""
    relationships_updated_at: datetime | None = None
    """``relationships.updated_ts``: when the links to other objects last changed."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``state``, ``relationships``.
    The fields they hold are then placeholders, not values."""

    @classmethod
    def from_proto(cls, proto: object, hw_map: dict[str, object] | None = None) -> OutdoorUnit:
        """Construct from a protobuf OutdoorUnit message."""
        rel = cast("Any", present_submsg(proto, "relationships"))
        hw_id = rel.hardware_id if rel is not None else None
        hw = lookup_hardware(hw_map, hw_id) if hw_map and hw_id else None

        pd = None
        p = cast("Any", present_submsg(proto, "performance_data"))
        if p is not None:
            pd = OutdoorUnitPerformanceData(
                measurement_interval_s=p.measurement_interval_s,
                energy_measurement_j=p.energy_measurement_j,
                compressor_frequency_hz=p.compressor_frequency_hz,
                ambient_temperature_c=p.ambient_temperature_c,
                coil_temperature_c=p.coil_temperature_c,
                exhaust_temperature_c=p.exhaust_temperature_c,
                high_pressure_kpa=p.high_pressure_kpa,
                low_pressure_kpa=p.low_pressure_kpa,
                updated_at=timestamp_or_none(getattr(p, "updated_ts", None)),
            )

        st = cast("Any", present_submsg(proto, "state"))
        raw_state = st.hvac_state if st is not None else 0

        return cls(
            id=cast("Any", proto).header.object_id,
            system_id=cast("Any", proto).header.system_id,
            space_id=rel.space_id if rel is not None else "",
            hvac_state=enum_or(HVACState, raw_state, HVACState.UNSPECIFIED),
            unknown_hvac_state=unknown_value(HVACState, raw_state),
            state_updated_at=timestamp_or_none(getattr(st, "updated_ts", None)),
            model_sku=(cast("Any", hw).attributes.model_sku or None) if hw else None,
            serial_number=(cast("Any", hw).attributes.serial_number or None) if hw else None,
            firmware_version=(cast("Any", hw).attributes.firmware_version or None) if hw else None,
            firmware_update_info_id=(
                (rel.firmware_update_info_id or None) if rel is not None else None
            ),
            performance_data=pd,
            port_count=(getattr(cast("Any", hw).attributes, "num_ports", 0) or None)
            if hw
            else None,
            manufactured_at=(
                timestamp_or_none(getattr(cast("Any", hw).attributes, "production_ts", None))
                if hw
                else None
            ),
            created_at=timestamp_or_none(getattr(cast("Any", proto).header, "created_ts", None)),
            relationships_updated_at=block_updated_at(proto, "relationships"),
            missing_blocks=missing_blocks(proto, "state", "relationships"),
        )
