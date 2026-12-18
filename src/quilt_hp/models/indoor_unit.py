"""Indoor unit model — wall-mounted mini-split head."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, cast

from quilt_hp.const import (
    ABSENT_FAN_SPEED_MODE_SENTINEL,
    LOUVER_FIXED_POSITION_SENTINEL,
)
from quilt_hp.models._helpers import (
    controls_updated_at,
    enum_or,
    lookup_hardware,
    missing_blocks,
    present_submsg,
    reported_recently,
    timestamp_or_none,
    unknown_value,
    written_at,
)
from quilt_hp.models.enums import (
    AmbientTemperatureSource,
    ConditionState,
    FallbackControlCommand,
    FanSpeed,
    HvacControllerType,
    HVACMode,
    HVACState,
    IndoorUnitTestCoordination,
    IndoorUnitTestMode,
    IndoorUnitTestPhase,
    LedAnimation,
    LightState,
    LouverMode,
    Presence,
)


@dataclass(slots=True)
class IndoorUnitControls:
    """Controllable settings for an indoor unit."""

    fan_speed: FanSpeed
    louver_mode: LouverMode
    louver_fixed_position: float
    led_color_code: int
    led_brightness: float  # stored brightness 0.0-1.0; preserved when led_state=OFF
    led_animation: LedAnimation
    led_state: LightState = LightState.UNSPECIFIED  # explicit ON/OFF (proto field 13)
    # Raw wire FAN_SPEED_MODE value (0=absent/proto3-default, 1=AUTO,
    # 2=SETPOINT). Needed because FanSpeed.from_wire(0, 0.0) and
    # from_wire(1, 0.0) both return FanSpeed.AUTO.
    fan_speed_mode_raw: int = 0
    fan_speed_percent_raw: float = 0.0
    unknown_louver_mode: int = 0  # wire value of louver_mode if not known here, else 0
    unknown_led_animation: int = 0  # wire value of led_animation if not known here, else 0
    unknown_led_state: int = 0  # wire value of led_state if not known here, else 0

    @property
    def light_on(self) -> bool:
        """True when the LED intent is ON.

        When ``led_state`` is explicit (mobile_led_scheduling_enabled gate on):
        - ON  → True
        - OFF → False (brightness is preserved server-side, so > 0 does not
          mean on)
        Fallback when UNSPECIFIED: uses brightness-based detection —
        isOn = led_color_code != 0 and brightness > 0.
        """
        if self.led_state == LightState.ON:
            return True
        if self.led_state == LightState.OFF:
            return False
        # UNSPECIFIED: legacy brightness-based detection
        return self.led_color_code != 0 and self.led_brightness > 0.0

    @property
    def fan_speed_is_placeholder(self) -> bool:
        """True when fan speed fields are absent (proto3 default sentinel mode=0)."""
        return self.fan_speed_mode_raw == ABSENT_FAN_SPEED_MODE_SENTINEL

    @property
    def louver_position_is_placeholder(self) -> bool:
        """True when fixed position is a non-applicable 0.0 placeholder."""
        return (
            self.louver_mode != LouverMode.FIXED
            and self.louver_fixed_position == LOUVER_FIXED_POSITION_SENTINEL
        )


@dataclass(slots=True)
class IndoorUnitSettings:
    """Configuration/calibration settings for an indoor unit."""

    name: str
    description: str
    light_brightness_default_percent: float
    presence_fence_left_m: float  # detection zone left boundary (0 = unconfigured/max range)
    presence_fence_right_m: float  # detection zone right boundary
    presence_fence_forward_m: float  # detection zone forward boundary (depth)
    radar_sensor_distance_from_floor_m: float  # mounting height calibration
    outdoor_unit_port_raw: int = 0  # assigned_outdoor_unit_terminal_port


@dataclass(slots=True)
class IndoorUnitState:
    """Read-only state for an indoor unit."""

    hvac_mode: HVACMode
    hvac_state: HVACState
    ambient_temperature_c: float
    ambient_humidity_percent: float
    fan_speed_rpm: float
    fan_speed_setpoint_rpm: float  # 0 while the fan is on auto, even if it is running
    presence_detection_level: float
    # Additional state fields (proto fields 2, 7, 9, 10, 13, 14)
    temperature_setpoint_c: float = 0.0
    # Proto field 7. Seen at 0 with the light on; use IndoorUnit.led_on instead.
    light_brightness_percent: float = 0.0
    inlet_temperature_c: float = 0.0
    outlet_temperature_c: float = 0.0
    calculated_ambient_temperature_c: float = 0.0
    louver_angle_up_down_degrees: float = 0.0
    # proto field 1: timestamp of last state update (used for online detection)
    updated_at: datetime | None = None
    test_mode: IndoorUnitTestMode = (
        IndoorUnitTestMode.UNSPECIFIED
    )  # see IndoorUnit.effective_test_mode


@dataclass(slots=True)
class IndoorUnitPerformanceData:
    """Raw IDU sensor measurements (updated every ~5 seconds)."""

    measurement_interval_s: float
    energy_measurement_j: float
    hvac_mode: HVACMode
    hvac_state: HVACState
    actual_fan_speed_rpm: float
    outlet_temperature_c: float
    inlet_temperature_c: float
    inlet_humidity_pct: float
    coil_temperature_c: float
    gas_pipe_temperature_c: float
    liquid_pipe_temperature_c: float
    updated_at: datetime | None = None

    @property
    def energy_kwh(self) -> float:
        """Energy for this interval in kWh."""
        return self.energy_measurement_j / 3_600_000


@dataclass(slots=True)
class IndoorUnitPerformanceMetrics:
    """Computed efficiency metrics (only populated when unit is running)."""

    capacity_w: float
    coefficient_of_performance: float
    hvac_power_w: float
    led_power_w: float  # not a sign that the light is on: seen at 5.7 W with it off
    hvac_mode: HVACMode
    hvac_state: HVACState
    measurement_duration_s: float = 0.0
    energy_total_j: float = 0.0  # hvac_energy_j + led_energy_j, so it has the same flaw
    hvac_energy_j: float = 0.0
    led_energy_j: float = 0.0
    odu_usage_fraction: float = 0.0
    """Share of the outdoor unit attributed to this indoor unit (0.0–1.0).

    Observed live in standby as an even split among the indoor units on one outdoor unit
    (0.5 / 0.5 for two, 1.0 for one). Use it to apportion outdoor-unit energy per room.
    0.0 means not reported (the proto3 default), as with the other metrics here.
    """
    updated_at: datetime | None = None


@dataclass(slots=True)
class IndoorUnitHvacInputs:
    """HVAC controller inputs — what the controller sends to the IDU."""

    external_ambient_temperature_c: float
    ambient_temperature_source: AmbientTemperatureSource
    """Which reading drives the unit: its own sensor (DEFAULT) or the Dial's (CONTROL)."""
    temperature_setpoint_c: float
    hvac_mode: HVACMode
    hvac_state: HVACState
    hvac_controller_type: HvacControllerType = HvacControllerType.UNSPECIFIED
    updated_at: datetime | None = None


@dataclass(slots=True)
class IndoorUnitCommands:
    """IDU fallback control command (sent during cloud connectivity loss)."""

    fallback_control_command: FallbackControlCommand


def _safe_condition_state(value: int) -> ConditionState:
    """``ConditionState`` for a raw wire value, tolerating unknown integers.

    proto3 preserves unknown enum integers, so a firmware/backend that adds a
    new condition state would otherwise make ``ConditionState(value)`` raise.
    Mirrors the defensive fallback used elsewhere (e.g. ``OutdoorUnit.hvac_state``).
    """
    try:
        return ConditionState(value)
    except ValueError:
        return ConditionState.UNSPECIFIED


@dataclass(slots=True)
class IndoorUnitConditions:
    """IDU diagnostic conditions (ODU-linked conditions included).

    Each field is a raw ``ConditionState`` wire value (``UNSPECIFIED=0``,
    ``INACTIVE=1``, ``ACTIVE=2``). Several conditions describe the outdoor
    unit / refrigerant system as reported through the indoor unit — e.g.
    ``outdoor_unit_communication_error``, ``defrost_cycle``, ``oil_return``.
    """

    #: All condition field names, in wire order. Shared by the helpers below.
    FIELD_NAMES: ClassVar[tuple[str, ...]] = (
        "mode_conflict",
        "anti_cold_wind",
        "abnormal_outdoor_air_temperature",
        "hvac_mode_switching_delay",
        "defrost_cycle",
        "safety_heating",
        "oil_return",
        "modbus_communication_error",
        "coil_preheat",
        "mode_conflict_avoidance",
        "outdoor_unit_communication_error",
        "compressor_minimum_run_time",
    )

    #: Conditions that are part of running normally, such as defrosting; not faults.
    NORMAL_OPERATION: ClassVar[frozenset[str]] = frozenset(
        {
            "anti_cold_wind",
            "hvac_mode_switching_delay",
            "defrost_cycle",
            "safety_heating",
            "oil_return",
            "coil_preheat",
            "mode_conflict_avoidance",
            "compressor_minimum_run_time",
        }
    )

    mode_conflict: int
    anti_cold_wind: int
    abnormal_outdoor_air_temperature: int
    hvac_mode_switching_delay: int
    defrost_cycle: int
    safety_heating: int
    oil_return: int
    modbus_communication_error: int
    coil_preheat: int
    mode_conflict_avoidance: int
    outdoor_unit_communication_error: int
    compressor_minimum_run_time: int = 0
    updated_at: datetime | None = None

    def states(self) -> dict[str, ConditionState]:
        """Every condition mapped to its :class:`ConditionState`.

        Unknown wire values (proto3 preserves them) fall back to
        ``UNSPECIFIED`` rather than raising.
        """
        return {name: _safe_condition_state(getattr(self, name)) for name in self.FIELD_NAMES}

    @property
    def active(self) -> list[str]:
        """Names of the conditions currently ``ACTIVE``, normal operation included."""
        return [name for name in self.FIELD_NAMES if getattr(self, name) == ConditionState.ACTIVE]

    @property
    def faults(self) -> list[str]:
        """Names of the ``ACTIVE`` conditions that are problems, not ``NORMAL_OPERATION``."""
        return [name for name in self.active if name not in self.NORMAL_OPERATION]

    @property
    def any_active(self) -> bool:
        """True if any condition is ACTIVE (value 2)."""
        return bool(self.active)


@dataclass(slots=True)
class IndoorUnitPresence:
    """Realtime radar presence — binary DETECTED / UNDETECTED per channel.

    The IDU has a single mm-wave radar with two detection channels; the two
    fields are those channels, not two physical sensors.  Which channel maps
    to which radar measurement is unconfirmed, and in practice they move in
    lockstep.  The vendor app never distinguishes them — it ORs both into one
    room-presence value (see :attr:`IndoorUnit.presence_detected`).

    These flip within seconds of someone entering or leaving the detection
    fence.  For the slow auto-away decision, see :class:`IndoorUnitOccupancy`.
    """

    sensor0_presence: Presence
    sensor1_presence: Presence
    updated_at: datetime | None = None


@dataclass(slots=True)
class IndoorUnitOccupancy:
    """Derived occupancy — the server's auto-away engine decision.

    Unlike the realtime :class:`IndoorUnitPresence` channels, this is a
    debounced state: it needs roughly ``occupied_timeout_s`` (default 3 min)
    of sustained presence to become DETECTED and ``unoccupied_timeout_s``
    (default 20 min) of absence to clear.  It drives HVAC away/return setback,
    so short walk-throughs do not move it.
    """

    occupancy_state: int
    updated_at: datetime | None = None


@dataclass(slots=True)
class IndoorUnitClimate:
    """Climate readings the indoor unit derives from its sensors (``IndoorUnit.climate_state``).

    Updated every few seconds. Observed dew points are consistent with the unit's own
    temperature and humidity (e.g. 25.9 °C at 54 % RH → 15.9 °C).
    """

    is_valid: bool
    inlet_dew_point_c: float
    calculated_ambient_temperature_c: float
    updated_at: datetime | None = None


@dataclass(slots=True)
class IndoorUnitTestState:
    """Commissioning / health-check progress (``IndoorUnit.test_state``)."""

    test_mode: IndoorUnitTestMode
    test_coordination: IndoorUnitTestCoordination
    test_phase: IndoorUnitTestPhase
    updated_at: datetime | None = None
    test_mode_changed_at: datetime | None = None
    """When ``test_mode`` last changed (proto field 5, new in app 1.0.35); None if not reported."""


@dataclass(slots=True)
class IndoorUnit:
    """A Quilt indoor unit (wall-mounted mini-split head)."""

    id: str
    system_id: str
    space_id: str
    outdoor_unit_id: str | None  # linked outdoor unit, if any
    hardware_id: str
    qsm_id: str | None  # QuiltSmartModule embedded in this unit
    settings: IndoorUnitSettings
    controls: IndoorUnitControls
    state: IndoorUnitState
    hvac_inputs: IndoorUnitHvacInputs | None
    conditions: IndoorUnitConditions | None
    performance_data: IndoorUnitPerformanceData | None
    performance_metrics: IndoorUnitPerformanceMetrics | None
    presence: IndoorUnitPresence | None
    occupancy: IndoorUnitOccupancy | None
    firmware_update_info_id: str | None = None
    commands: IndoorUnitCommands | None = None
    model_sku: str | None = None  # IndoorUnitHardware.attributes.model_sku
    serial_number: str | None = (
        None  # IndoorUnitHardware serial: the built-in Smart Module's (QS1-…)
    )
    firmware_version: str | None = None  # IndoorUnitHardware.attributes.firmware_version
    climate: IndoorUnitClimate | None = None
    test_state: IndoorUnitTestState | None = None
    unit_serial_number: str | None = None
    """The indoor unit's own serial (``QN1-…``). ``serial_number`` is its Smart Module's."""
    smart_module_serial_number: str | None = None
    """The serial of the Smart Module built into the unit (``QS1-…``)."""
    manufactured_at: datetime | None = None
    """``IndoorUnitHardware.production_ts``."""
    created_at: datetime | None = None
    """When this indoor unit was added to the system."""
    controls_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with controls. The server sets it when controls
    or settings are written; automatic changes, such as auto-away, may not advance it."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: set by whoever made the change, so it depends on their clock."""
    settings_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with settings."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``settings``, ``controls``, ``state``, ``relationships``.
    The fields they hold are then placeholders, not values."""

    @property
    def dew_point_c(self) -> float | None:
        """Dew point at the unit's air inlet, or None when unknown or flagged invalid."""
        if self.climate is None or not self.climate.is_valid:
            return None
        return self.climate.inlet_dew_point_c

    @property
    def effective_test_mode(self) -> IndoorUnitTestMode:
        """The unit's current test mode, from ``test_state`` or ``state``, whichever is newer.

        The server reports the mode in both places, and a snapshot merged from sparse stream
        diffs can hold an older copy of one of them, so the more recently updated source wins.
        A source that reports UNSPECIFIED (absent) is ignored.
        """
        ts = self.test_state
        ts_mode = ts.test_mode if ts is not None else IndoorUnitTestMode.UNSPECIFIED
        st_mode = self.state.test_mode
        if ts_mode == IndoorUnitTestMode.UNSPECIFIED:
            return st_mode
        if st_mode == IndoorUnitTestMode.UNSPECIFIED:
            return ts_mode
        ts_at = ts.updated_at if ts is not None else None
        st_at = self.state.updated_at
        if ts_at is not None and st_at is not None and st_at > ts_at:
            return st_mode
        return ts_mode

    @property
    def is_under_test(self) -> bool:
        """True while the unit runs a health check, commissioning or another test.

        During a test the unit's behaviour is driven by the test, not by the room's controls.
        Uses ``effective_test_mode``, so it works when only ``state.test_mode`` is reported.
        """
        return self.effective_test_mode not in (
            IndoorUnitTestMode.UNSPECIFIED,
            IndoorUnitTestMode.INACTIVE,
        )

    @classmethod
    def from_proto(cls, proto: object, hw_map: dict[str, object] | None = None) -> IndoorUnit:
        """Construct from a protobuf IndoorUnit message.

        ``hw_map`` maps hardware_id → IndoorUnitHardware proto, built once from
        ``HomeDatastoreSystem.indoor_unit_hardware`` and passed in at snapshot
        load time.  Stream diffs won't have it; hardware fields default to None.
        """
        return _idu_from_proto(proto, hw_map)

    @property
    def is_online(self) -> bool:
        """True if the IDU has reported its state within ``const.DEVICE_ONLINE_WINDOW``.

        The window is 11 minutes, because an idle system reports only every 5 minutes.
        An offline IDU may have stale controls data — treat LED as off.
        """
        return reported_recently(self.state.updated_at)

    @property
    def led_on(self) -> bool:
        """True if the LED is currently illuminated.

        Applies the online gate: offline IDUs have stale controls data and
        must not be used for LED state.
        """
        return self.is_online and self.controls.light_on

    @property
    def effective_occupancy_state(self) -> int | None:
        """Occupancy state proto value, or None if the IDU is offline.

        An offline IDU's last-known ``occupancy_state`` is stale and must not
        be displayed as current. Returns None when offline or no occupancy data.
        """
        if not self.is_online or self.occupancy is None:
            return None
        return self.occupancy.occupancy_state

    @property
    def presence_detected(self) -> bool | None:
        """Realtime room presence — True if either radar channel detects someone.

        Mirrors the vendor app's ``combinedSensorPresence`` (OR of the two
        channels).  Flips within seconds; use :attr:`effective_occupancy_state`
        for the debounced auto-away decision instead.  Returns None when the
        IDU is offline, has no presence data, or neither channel has reported
        (both UNSPECIFIED).
        """
        if not self.is_online or self.presence is None:
            return None
        channels = (self.presence.sensor0_presence, self.presence.sensor1_presence)
        if Presence.DETECTED in channels:
            return True
        if Presence.UNDETECTED in channels:
            return False
        return None


def _idu_from_proto(proto: object, hw_map: dict[str, object] | None = None) -> IndoorUnit:
    """Internal: convert a proto IndoorUnit to our model.

    Sub-messages absent from a sparse stream diff parse to ``None`` (for
    optional model fields) or to placeholder values named in ``missing_blocks``,
    so ``SystemSnapshot.apply_indoor_unit`` keeps the existing data.  Presence is detected with ``HasField`` — proto3
    truthiness cannot detect absent sub-messages.
    """
    from quilt_hp.models.enums import HVACMode, HVACState

    pd = present_submsg(proto, "performance_data")
    perf_data = None
    if pd is not None:
        pd = cast("Any", pd)
        perf_data = IndoorUnitPerformanceData(
            measurement_interval_s=pd.measurement_interval_s,
            energy_measurement_j=pd.energy_measurement_j,
            hvac_mode=enum_or(HVACMode, pd.hvac_mode, HVACMode.UNSPECIFIED),
            hvac_state=enum_or(HVACState, pd.hvac_state, HVACState.UNSPECIFIED),
            actual_fan_speed_rpm=pd.actual_fan_speed_rpm,
            outlet_temperature_c=pd.outlet_temperature_c,
            inlet_temperature_c=pd.inlet_temperature_c,
            inlet_humidity_pct=pd.inlet_humidity_pct,
            coil_temperature_c=pd.coil_temperature_c,
            gas_pipe_temperature_c=pd.gas_pipe_temperature_c,
            liquid_pipe_temperature_c=pd.liquid_pipe_temperature_c,
            updated_at=timestamp_or_none(getattr(pd, "updated_ts", None)),
        )

    pm = present_submsg(proto, "performance_metrics")
    perf_metrics = None
    if pm is not None:
        pm = cast("Any", pm)
        perf_metrics = IndoorUnitPerformanceMetrics(
            capacity_w=pm.capacity_w,
            coefficient_of_performance=pm.coefficient_of_performance,
            hvac_power_w=pm.hvac_power_w,
            led_power_w=pm.led_power_w,
            hvac_mode=enum_or(HVACMode, pm.hvac_mode, HVACMode.UNSPECIFIED),
            hvac_state=enum_or(HVACState, pm.hvac_state, HVACState.UNSPECIFIED),
            measurement_duration_s=pm.measurement_duration_s,
            energy_total_j=pm.energy_total_j,
            hvac_energy_j=pm.hvac_energy_j,
            led_energy_j=pm.led_energy_j,
            odu_usage_fraction=getattr(pm, "odu_usage_fraction", 0.0),
            updated_at=timestamp_or_none(getattr(pm, "updated_ts", None)),
        )

    hvac_inputs = None
    hi = present_submsg(proto, "hvac_inputs")
    if hi is not None:
        hi = cast("Any", hi)
        hvac_inputs = IndoorUnitHvacInputs(
            external_ambient_temperature_c=hi.external_ambient_temperature_c,
            ambient_temperature_source=enum_or(
                AmbientTemperatureSource,
                hi.ambient_temperature_source,
                AmbientTemperatureSource.UNSPECIFIED,
            ),
            temperature_setpoint_c=hi.temperature_setpoint_c,
            hvac_mode=enum_or(HVACMode, hi.hvac_mode, HVACMode.UNSPECIFIED),
            hvac_state=enum_or(HVACState, hi.hvac_state, HVACState.UNSPECIFIED),
            hvac_controller_type=enum_or(
                HvacControllerType, hi.hvac_controller_type, HvacControllerType.UNSPECIFIED
            ),
            updated_at=timestamp_or_none(getattr(hi, "updated_ts", None)),
        )

    commands = None
    cmd = present_submsg(proto, "commands")
    if cmd is not None:
        cmd = cast("Any", cmd)
        commands = IndoorUnitCommands(
            fallback_control_command=enum_or(
                FallbackControlCommand,
                cmd.fallback_control_command,
                FallbackControlCommand.UNSPECIFIED,
            ),
        )

    conditions = None
    co = present_submsg(proto, "conditions")
    if co is not None:
        co = cast("Any", co)
        conditions = IndoorUnitConditions(
            mode_conflict=co.mode_conflict,
            anti_cold_wind=co.anti_cold_wind,
            abnormal_outdoor_air_temperature=co.abnormal_outdoor_air_temperature,
            hvac_mode_switching_delay=co.hvac_mode_switching_delay,
            defrost_cycle=co.defrost_cycle,
            safety_heating=co.safety_heating,
            oil_return=co.oil_return,
            modbus_communication_error=co.modbus_communication_error,
            coil_preheat=co.coil_preheat,
            mode_conflict_avoidance=co.mode_conflict_avoidance,
            outdoor_unit_communication_error=co.outdoor_unit_communication_error,
            compressor_minimum_run_time=co.compressor_minimum_run_time,
            updated_at=timestamp_or_none(getattr(co, "updated_ts", None)),
        )

    presence_state = None
    pres = present_submsg(proto, "presence")
    if pres is not None:
        pres = cast("Any", pres)
        presence_state = IndoorUnitPresence(
            sensor0_presence=enum_or(Presence, pres.sensor_0_presence, Presence.UNSPECIFIED),
            sensor1_presence=enum_or(Presence, pres.sensor_1_presence, Presence.UNSPECIFIED),
            updated_at=timestamp_or_none(getattr(pres, "updated_ts", None)),
        )

    occupancy_state = None
    occ = present_submsg(proto, "occupancy")
    if occ is not None:
        occ = cast("Any", occ)
        occupancy_state = IndoorUnitOccupancy(
            occupancy_state=occ.occupancy_state,
            updated_at=timestamp_or_none(getattr(occ, "updated_ts", None)),
        )

    st = present_submsg(proto, "settings")
    if st is not None:
        st = cast("Any", st)
        settings = IndoorUnitSettings(
            name=st.name,
            description=st.description,
            light_brightness_default_percent=st.light_brightness_default_percent,
            presence_fence_left_m=st.presence_fence_left_m,
            presence_fence_right_m=st.presence_fence_right_m,
            presence_fence_forward_m=st.presence_fence_forward_m,
            radar_sensor_distance_from_floor_m=st.radar_sensor_distance_from_floor_m,
            outdoor_unit_port_raw=getattr(st, "assigned_outdoor_unit_terminal_port", 0),
        )
    else:
        settings = IndoorUnitSettings(
            name="",
            description="",
            light_brightness_default_percent=0.0,
            presence_fence_left_m=0.0,
            presence_fence_right_m=0.0,
            presence_fence_forward_m=0.0,
            radar_sensor_distance_from_floor_m=0.0,
        )

    c = present_submsg(proto, "controls")
    if c is not None:
        c = cast("Any", c)
        controls = IndoorUnitControls(
            fan_speed=FanSpeed.from_wire(c.fan_speed_mode, c.fan_speed_percent),
            fan_speed_mode_raw=c.fan_speed_mode,
            fan_speed_percent_raw=c.fan_speed_percent,
            unknown_louver_mode=unknown_value(LouverMode, c.louver_mode),
            unknown_led_animation=unknown_value(LedAnimation, c.led_animation),
            unknown_led_state=unknown_value(LightState, c.led_state),
            louver_mode=(
                enum_or(LouverMode, c.louver_mode, LouverMode.UNSPECIFIED)
                if c.louver_mode is not None
                else LouverMode.UNSPECIFIED
            ),
            louver_fixed_position=c.louver_fixed_position,
            led_color_code=c.led_color_code,
            led_brightness=c.led_color_brightness_percent,
            led_animation=enum_or(LedAnimation, c.led_animation, LedAnimation.UNSPECIFIED),
            led_state=enum_or(LightState, c.led_state, LightState.UNSPECIFIED),
        )
    else:
        controls = IndoorUnitControls(
            fan_speed=FanSpeed.from_wire(0, 0.0),
            louver_mode=LouverMode.UNSPECIFIED,
            louver_fixed_position=LOUVER_FIXED_POSITION_SENTINEL,
            led_color_code=0,
            led_brightness=0.0,
            led_animation=LedAnimation.UNSPECIFIED,
        )

    s = present_submsg(proto, "state")
    if s is not None:
        s = cast("Any", s)
        state = IndoorUnitState(
            hvac_mode=enum_or(HVACMode, s.hvac_mode, HVACMode.UNSPECIFIED),
            hvac_state=enum_or(HVACState, s.hvac_state, HVACState.UNSPECIFIED),
            ambient_temperature_c=s.ambient_temperature_c,
            ambient_humidity_percent=s.ambient_humidity_percent,
            fan_speed_rpm=s.fan_speed_rpm,
            fan_speed_setpoint_rpm=s.fan_speed_setpoint_rpm,
            presence_detection_level=s.presence_detection_level,
            temperature_setpoint_c=s.temperature_setpoint_c,
            light_brightness_percent=s.light_brightness_percent,
            inlet_temperature_c=s.inlet_temperature_c,
            outlet_temperature_c=s.outlet_temperature_c,
            calculated_ambient_temperature_c=s.calculated_ambient_temperature_c,
            louver_angle_up_down_degrees=s.louver_angle_up_down_degrees,
            test_mode=enum_or(
                IndoorUnitTestMode, getattr(s, "test_mode", 0), IndoorUnitTestMode.UNSPECIFIED
            ),
            updated_at=timestamp_or_none(getattr(s, "updated_ts", None)),
        )
    else:
        state = IndoorUnitState(
            hvac_mode=HVACMode.UNSPECIFIED,
            hvac_state=HVACState.UNSPECIFIED,
            ambient_temperature_c=0.0,
            ambient_humidity_percent=0.0,
            fan_speed_rpm=0.0,
            fan_speed_setpoint_rpm=0.0,
            presence_detection_level=0.0,
        )

    climate = None
    cs = present_submsg(proto, "climate_state")
    if cs is not None:
        cs = cast("Any", cs)
        climate = IndoorUnitClimate(
            is_valid=bool(cs.is_valid),
            inlet_dew_point_c=cs.inlet_dew_point_c,
            calculated_ambient_temperature_c=cs.calculated_ambient_temperature_c,
            updated_at=timestamp_or_none(getattr(cs, "updated_ts", None)),
        )

    test_state = None
    ts = present_submsg(proto, "test_state")
    if ts is not None:
        ts = cast("Any", ts)
        test_state = IndoorUnitTestState(
            test_mode=enum_or(IndoorUnitTestMode, ts.test_mode, IndoorUnitTestMode.UNSPECIFIED),
            test_coordination=enum_or(
                IndoorUnitTestCoordination,
                ts.test_coordination,
                IndoorUnitTestCoordination.UNSPECIFIED,
            ),
            test_phase=enum_or(
                IndoorUnitTestPhase, ts.test_phase, IndoorUnitTestPhase.UNSPECIFIED
            ),
            updated_at=timestamp_or_none(getattr(ts, "updated_ts", None)),
            test_mode_changed_at=timestamp_or_none(getattr(ts, "test_mode_changed_ts", None)),
        )

    rel = cast("Any", present_submsg(proto, "relationships"))
    p = cast("Any", proto)

    model_sku: str | None = None
    serial_number: str | None = None
    firmware_version: str | None = None
    hardware: dict[str, Any] = {}
    if hw_map and rel is not None:
        hw = lookup_hardware(hw_map, rel.hardware_id)
        if hw is not None:
            a = cast("Any", hw).attributes
            model_sku = a.model_sku or None
            serial_number = a.serial_number or None
            firmware_version = a.firmware_version or None
            hardware = {
                "unit_serial_number": getattr(a, "indoor_unit_serial_number", "") or None,
                "smart_module_serial_number": getattr(a, "quilt_smart_module_serial_number", "")
                or None,
                "manufactured_at": timestamp_or_none(getattr(a, "production_ts", None)),
            }

    return IndoorUnit(
        id=p.header.object_id,
        system_id=p.header.system_id,
        space_id=rel.space_id if rel is not None else "",
        outdoor_unit_id=(rel.outdoor_unit_id or None) if rel is not None else None,
        hardware_id=rel.hardware_id if rel is not None else "",
        qsm_id=(rel.quilt_smart_module_id or None) if rel is not None else None,
        settings=settings,
        controls=controls,
        state=state,
        hvac_inputs=hvac_inputs,
        conditions=conditions,
        performance_data=perf_data,
        performance_metrics=perf_metrics,
        presence=presence_state,
        occupancy=occupancy_state,
        firmware_update_info_id=(
            (rel.firmware_update_info_id or None) if rel is not None else None
        ),
        commands=commands,
        model_sku=model_sku,
        serial_number=serial_number,
        firmware_version=firmware_version,
        climate=climate,
        test_state=test_state,
        created_at=timestamp_or_none(getattr(p.header, "created_ts", None)),
        controls_written_at=written_at(p, "controls"),
        settings_written_at=written_at(p, "settings"),
        controls_updated_at=controls_updated_at(p),
        missing_blocks=missing_blocks(p, "settings", "controls", "state", "relationships"),
        **hardware,
    )
