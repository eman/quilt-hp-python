"""Space model — room-level HVAC zone."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from quilt_hp.const import (
    EMPTY_COMFORT_SETTING_ID_SENTINEL,
    STANDBY_COOL_SENTINEL_C,
    STANDBY_HEAT_SENTINEL_C,
)
from quilt_hp.models._helpers import (
    block_updated_at,
    enum_or,
    filled_controls,
    header_updated_at,
    missing_blocks,
    present_submsg,
    timestamp_or_none,
    unknown_value,
    written_at,
)
from quilt_hp.models.enums import (
    BoostMode,
    ComfortSettingOverride,
    ComfortSettingType,
    HvacControllerType,
    HVACMode,
    HVACState,
    OccupancyMode,
    OccupancyState,
    SafetyHeatingMode,
)


@dataclass(slots=True)
class SpaceSettings:
    """Per-space automation and safety settings."""

    name: str  # space display name (needed to round-trip UpdateSpace settings)
    timezone: str  # IANA timezone string (e.g. "America/Los_Angeles")
    occupancy_mode: OccupancyMode
    occupied_timeout_s: float  # seconds of presence before "returned"; default 180s
    unoccupied_timeout_s: float  # seconds of no-presence before "away"; default 1200s
    safety_heating: SafetyHeatingMode
    hvac_controller_type: HvacControllerType = HvacControllerType.UNSPECIFIED
    unknown_occupancy_mode: int = 0  # wire value of occupancy_mode if not known here, else 0
    unknown_hvac_controller_type: int = (
        0  # wire value of hvac_controller_type if not known here, else 0
    )
    description: str = ""
    unknown_safety_heating: int = 0  # wire value of safety_heating if not known here, else 0


@dataclass(slots=True)
class SpaceControls:
    """Current HVAC control settings for a space.

    ``heating_setpoint_c`` and ``cooling_setpoint_c`` always reflect the
    *active* comfort preset's setpoints — which change when the system
    switches between presets (Active → Away → Sleep, etc.).  When a room is
    in away mode (``space.is_away is True``), these fields hold the Away
    preset's setpoints, not the normal occupancy setpoints.  Use
    ``SystemSnapshot.away_comfort_setting(space)`` to read or modify the Away
    preset's setpoints without the room needing to be in away mode.

    When ``hvac_mode`` is ``STANDBY``, the server fills the setpoint fields
    with sentinel values (``STANDBY_HEAT_SENTINEL_C = 8.0 °C``,
    ``STANDBY_COOL_SENTINEL_C = 40.0 °C``) rather than omitting them.
    These are **not** real temperature targets.  Check
    ``has_standby_sentinel_setpoints`` before displaying setpoint values.

    ``comfort_setting_id`` uses an empty-string sentinel for "no active comfort
    preset bound to this space" (manual control / direct override mode).
    Use ``has_linked_comfort_setting`` and ``comfort_setting_id_or_none`` for
    UI-safe handling.
    """

    hvac_mode: HVACMode
    temperature_setpoint_c: float
    cooling_setpoint_c: float
    heating_setpoint_c: float
    comfort_setting_id: str
    comfort_setting_override: ComfortSettingOverride
    boost_mode: BoostMode = BoostMode.UNSPECIFIED
    unknown_hvac_mode: int = 0  # wire value of hvac_mode if not known here, else 0
    unknown_boost_mode: int = 0  # wire value of boost_mode if not known here, else 0

    def display_setpoint_str(self, use_f: bool = False) -> str:
        """Human-readable setpoint string respecting °C/°F preference."""

        def fmt(val_c: float) -> str:
            if use_f:
                return f"{val_c * 9 / 5 + 32:.1f}°F"
            return f"{val_c:.1f}°C"

        mode = self.hvac_mode
        if mode in (HVACMode.STANDBY, HVACMode.UNSPECIFIED, HVACMode.FAN, HVACMode.DRY):
            # DRY has no user-configurable setpoint; temperature_setpoint_c may
            # hold a stale mirror value in that mode.
            return "--"
        if mode == HVACMode.COOL:
            return fmt(self.cooling_setpoint_c)
        if mode == HVACMode.HEAT:
            return fmt(self.heating_setpoint_c)
        if mode == HVACMode.AUTO:
            return f"{fmt(self.heating_setpoint_c)}–{fmt(self.cooling_setpoint_c)}"
        return fmt(self.temperature_setpoint_c)

    @property
    def has_standby_sentinel_setpoints(self) -> bool:
        """True when setpoints carry STANDBY sentinel values (8 °C / 40 °C).

        The server stores ``STANDBY_HEAT_SENTINEL_C`` (8.0 °C) and
        ``STANDBY_COOL_SENTINEL_C`` (40.0 °C) in the setpoint fields whenever
        the active comfort preset is of type STANDBY.  These are placeholder
        values, not real temperature targets.  UIs should suppress numeric
        setpoint display when this returns True.
        """
        return (
            self.heating_setpoint_c == STANDBY_HEAT_SENTINEL_C
            and self.cooling_setpoint_c == STANDBY_COOL_SENTINEL_C
        )

    @property
    def has_linked_comfort_setting(self) -> bool:
        """True when ``comfort_setting_id`` points to a real comfort setting."""
        return self.comfort_setting_id != EMPTY_COMFORT_SETTING_ID_SENTINEL

    @property
    def comfort_setting_id_or_none(self) -> str | None:
        """Comfort-setting ID, or None when the empty-string sentinel is present."""
        return self.comfort_setting_id if self.has_linked_comfort_setting else None

    @property
    def display_setpoint(self) -> str:
        """Human-readable setpoint string in °C.

        Use display_setpoint_str(use_f) for unit-aware formatting.
        """
        return self.display_setpoint_str(use_f=False)


@dataclass(slots=True)
class SpaceState:
    """Read-only state for a space."""

    ambient_temperature_c: float | None
    hvac_state: HVACState
    setpoint_c: float | None
    comfort_setting_id: str
    updated_at: datetime | None = None

    @property
    def has_missing_ambient_temperature(self) -> bool:
        """True when ambient temperature is missing (None or NaN sentinel)."""
        return self.ambient_temperature_c is None or math.isnan(self.ambient_temperature_c)

    @property
    def has_missing_setpoint(self) -> bool:
        """True when setpoint is missing (None or NaN sentinel)."""
        return self.setpoint_c is None or math.isnan(self.setpoint_c)


@dataclass(slots=True)
class SpaceOccupancy:
    """The room's auto-away decision (``Space.occupancy``, proto field 76).

    This is the value the space's away/return setback acts on: DETECTED after
    ``occupied_timeout_s`` of sustained presence, UNDETECTED after ``unoccupied_timeout_s`` of
    absence. It matches the room's indoor-unit occupancy in live data and is absent for spaces
    the engine hasn't evaluated (the home's root space, rooms whose radar isn't reporting).
    """

    occupancy_state: OccupancyState
    updated_at: datetime | None = None
    occupancy_state_changed_at: datetime | None = None
    """When ``occupancy_state`` last changed (proto field 3, new in app 1.0.35); None if not reported.

    The away/return transition itself. ``updated_at`` can equal it, and did in every room
    checked live, so don't rely on ``updated_at`` advancing between transitions.
    """


@dataclass(slots=True)
class Space:
    """A Quilt space (room / zone)."""

    id: str
    system_id: str
    name: str
    parent_space_id: str | None
    settings: SpaceSettings
    controls: SpaceControls
    state: SpaceState
    # Resolved from controls.comfort_setting_id at snapshot build time.
    # None if the space was received via a stream update without enrichment.
    active_comfort_setting_type: ComfortSettingType | None = field(default=None)
    occupancy: SpaceOccupancy | None = None
    created_at: datetime | None = None
    """When this room was added to the system."""
    controls_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with controls. The server sets it when controls
    or settings are written; automatic changes, such as auto-away, may not advance it."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: set by whoever made the change, so it depends on their clock."""
    settings_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with settings."""
    settings_updated_at: datetime | None = None
    """``settings.updated_ts``: the date of the last settings change."""
    relationships_updated_at: datetime | None = None
    """``relationships.updated_ts``: when the links to other objects last changed."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``settings``, ``controls``, ``state``, ``relationships``.
    The fields they hold are then placeholders, not values. ``controls`` with nothing but a
    date count as left out."""

    @property
    def occupancy_state(self) -> OccupancyState | None:
        """The room's auto-away occupancy (DETECTED / UNDETECTED), or None if not reported."""
        return self.occupancy.occupancy_state if self.occupancy is not None else None

    @property
    def is_room(self) -> bool:
        """True if this is a leaf space (room), not the root home space."""
        return self.parent_space_id is not None and self.parent_space_id != ""

    @property
    def is_off(self) -> bool:
        """True when the user has explicitly set this space to STANDBY.

        The room will stay off regardless of occupancy or schedule.
        """
        return self.controls.hvac_mode == HVACMode.STANDBY and not self.is_away

    @property
    def is_away(self) -> bool:
        """True when occupancy automation has temporarily suppressed an active mode.

        Determined by active comfort setting type AWAY. The room
        will re-activate automatically when someone enters.

        When ``is_away`` is True, ``controls.heating_setpoint_c`` and
        ``controls.cooling_setpoint_c`` reflect the Away comfort preset's
        setpoints — not the user's normal occupancy setpoints.  To read or
        update the Away preset setpoints (regardless of current occupancy
        state), use ``SystemSnapshot.away_comfort_setting(space)``.

        Falls back to comparing controls vs state hvac values when no comfort
        setting type is available (e.g. raw stream updates).
        """
        if self.active_comfort_setting_type is not None:
            return self.active_comfort_setting_type == ComfortSettingType.AWAY
        # Fallback: occupancy override shows STANDBY state while controls
        # hold an active mode.
        return self.state.hvac_state == HVACState.STANDBY and self.controls.hvac_mode not in (
            HVACMode.STANDBY,
            HVACMode.UNSPECIFIED,
        )

    @property
    def ambient_temperature_f(self) -> float | None:
        """Ambient temperature in °F, or None if unavailable."""
        if self.state.ambient_temperature_c is None:
            return None
        return self.state.ambient_temperature_c * 9 / 5 + 32

    @classmethod
    def from_proto(cls, proto: object) -> Space:
        """Construct a Space from a protobuf Space message."""
        return _space_from_proto(proto)


def _space_from_proto(proto: object) -> Space:
    """Internal: convert a proto Space to our model.

    Sub-messages absent from a sparse stream diff parse to placeholder values and are named
    in ``missing_blocks``, so ``SystemSnapshot.apply_space`` keeps the existing data.
    """
    p = cast("Any", proto)

    sg = cast("Any", present_submsg(p, "settings"))
    if sg is not None:
        settings = SpaceSettings(
            name=sg.name,
            timezone=sg.timezone,
            unknown_occupancy_mode=unknown_value(OccupancyMode, sg.occupancy),
            unknown_hvac_controller_type=unknown_value(
                HvacControllerType, sg.hvac_controller_type
            ),
            description=getattr(sg, "description", ""),
            unknown_safety_heating=unknown_value(SafetyHeatingMode, sg.safety_heating),
            occupancy_mode=enum_or(OccupancyMode, sg.occupancy, OccupancyMode.UNSPECIFIED),
            occupied_timeout_s=sg.occupied_timeout_s,
            unoccupied_timeout_s=sg.unoccupied_timeout_s,
            safety_heating=enum_or(
                SafetyHeatingMode, sg.safety_heating, SafetyHeatingMode.UNSPECIFIED
            ),
            hvac_controller_type=enum_or(
                HvacControllerType, sg.hvac_controller_type, HvacControllerType.UNSPECIFIED
            ),
        )
    else:
        settings = SpaceSettings(
            name="",
            timezone="",
            occupancy_mode=OccupancyMode.UNSPECIFIED,
            occupied_timeout_s=0.0,
            unoccupied_timeout_s=0.0,
            safety_heating=SafetyHeatingMode.UNSPECIFIED,
        )

    c = cast("Any", filled_controls(p))
    if c is not None:
        controls = SpaceControls(
            hvac_mode=enum_or(HVACMode, c.hvac_mode, HVACMode.UNSPECIFIED),
            unknown_hvac_mode=unknown_value(HVACMode, c.hvac_mode),
            unknown_boost_mode=unknown_value(BoostMode, c.boost_mode),
            temperature_setpoint_c=c.temperature_setpoint_c,
            cooling_setpoint_c=c.cooling_temperature_setpoint_c,
            heating_setpoint_c=c.heating_temperature_setpoint_c,
            comfort_setting_id=c.comfort_setting_id_string,
            comfort_setting_override=enum_or(
                ComfortSettingOverride,
                c.comfort_setting_override,
                ComfortSettingOverride.UNSPECIFIED,
            ),
            boost_mode=enum_or(BoostMode, c.boost_mode, BoostMode.UNSPECIFIED),
        )
    else:
        controls = SpaceControls(
            hvac_mode=HVACMode.UNSPECIFIED,
            temperature_setpoint_c=0.0,
            cooling_setpoint_c=0.0,
            heating_setpoint_c=0.0,
            comfort_setting_id="",
            comfort_setting_override=ComfortSettingOverride.UNSPECIFIED,
        )

    st = cast("Any", present_submsg(p, "state"))
    if st is not None:
        state = SpaceState(
            ambient_temperature_c=st.ambient_temperature_c,
            hvac_state=enum_or(HVACState, st.hvac_state, HVACState.UNSPECIFIED),
            setpoint_c=st.temperature_setpoint_c,
            comfort_setting_id=st.comfort_setting_id,
            updated_at=timestamp_or_none(getattr(st, "updated_ts", None)),
        )
    else:
        state = SpaceState(
            ambient_temperature_c=None,
            hvac_state=HVACState.UNSPECIFIED,
            setpoint_c=None,
            comfort_setting_id="",
        )

    occ = cast("Any", present_submsg(p, "occupancy"))
    occupancy = None
    if occ is not None:
        occupancy_state = enum_or(OccupancyState, occ.occupancy_state, OccupancyState.UNSPECIFIED)
        occupancy = SpaceOccupancy(
            occupancy_state=occupancy_state,
            updated_at=timestamp_or_none(getattr(occ, "updated_ts", None)),
            occupancy_state_changed_at=timestamp_or_none(
                getattr(occ, "occupancy_state_changed_ts", None)
            ),
        )

    rel = cast("Any", present_submsg(p, "relationships"))
    return Space(
        id=p.header.object_id,
        system_id=p.header.system_id,
        name=settings.name,
        parent_space_id=(rel.parent_space_id or None) if rel is not None else None,
        settings=settings,
        controls=controls,
        state=state,
        occupancy=occupancy,
        created_at=timestamp_or_none(getattr(p.header, "created_ts", None)),
        controls_written_at=header_updated_at(p) if c is not None else None,
        settings_written_at=written_at(p, "settings"),
        settings_updated_at=block_updated_at(p, "settings"),
        controls_updated_at=timestamp_or_none(getattr(c, "updated_ts", None)),
        relationships_updated_at=block_updated_at(p, "relationships"),
        missing_blocks=missing_blocks(p, "settings", "state", "relationships")
        | ({"controls"} if c is None else frozenset()),
    )
