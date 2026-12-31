"""Controller (Quilt Dial thermostat) model."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from google.protobuf.message import Message

from quilt_hp.models._helpers import (
    block_updated_at,
    enum_or,
    local_comms_last_session_change,
    lookup_hardware,
    missing_blocks,
    parse_wifi_state,
    present_submsg,
    reported_recently,
    timestamp_or_none,
    unknown_value,
    written_at,
)
from quilt_hp.models.enums import (
    ControllerOrientation,
    ControllerViewState,
    LocalCommsHealthReason,
    LocalCommsHealthStatus,
    RemoteSensorControlMode,
)
from quilt_hp.models.qsm import WifiInfo


@dataclass(slots=True)
class Controller:
    """A Quilt controller (Dial thermostat)."""

    id: str
    system_id: str
    space_id: str
    name: str
    # Temperatures are None when the ``state`` sub-message was absent from a
    # sparse stream diff; SystemSnapshot.apply_controller preserves them.
    raw_thermistor_c: float | None  # ambient_temperature_c from raw Dial thermistor
    pcb_temperature_a_c: float | None  # encoder_temperature_c — encoder board temp (~30–50°C)
    pcb_temperature_b_c: float | None  # soc_temperature_c — SoC temp (~45–52°C)
    calibrated_ambient_c: (
        float | None
    )  # calculated_ambient_temperature_c — calibrated ambient sent to IDU
    wifi_ssid: str | None
    wifi_ip: str | None
    wifi_signal_dbm: int | None
    wifi_freq_mhz: int | None = None  # e.g. 5745 → 5 GHz; 2437 → 2.4 GHz
    wifi_bssid: str | None = None  # AP MAC address the Dial is associated with
    wifi_last_seen: datetime | None = (
        None  # WifiState.updated_ts — when the dial last checked in over WiFi
    )
    ap_wifi: WifiInfo | None = None  # AP-mode interface (device provisioning)
    p2p_wifi: WifiInfo | None = None  # peer-to-peer / Wi-Fi Direct
    remote_sensor_mode: RemoteSensorControlMode = RemoteSensorControlMode.UNSPECIFIED
    """Whether the room is controlled to this Dial's temperature (the app's "Temperature
    sensor" setting); DISABLED means the indoor unit's own sensor is used."""
    description: str | None = None
    """``ControllerSettings.description``; None when ``settings`` was absent from a diff."""
    software_update_info_id: str | None = None
    firmware_update_info_id: str | None = None
    serial_number: str | None = None  # ControllerHardware.attributes.serial_number
    model_sku: str | None = None  # ControllerHardware.attributes.model_sku
    firmware_version: str | None = None  # ControllerHardware.attributes.firmware_version
    state_updated_at: datetime | None = None  # ControllerState.updated_ts (field 15)
    local_comms_health: LocalCommsHealthStatus = LocalCommsHealthStatus.UNSPECIFIED
    """Local mesh health (proto field 9). Available on app 1.0.26+.

    Gate: ``mobile_local_control_health_enabled``.  UNSPECIFIED means the
    server has not yet reported a health value (pre-1.0.26 firmware or the
    gate is off).
    """
    local_comms_visible_devices: int | None = None
    """``LocalCommsStatus.visible_devices_count`` (proto field 3) — the number
    of mesh peers this node currently sees.  APK-confirmed (1.0.29).
    """
    local_comms_expected_devices: int | None = None
    """``LocalCommsStatus.expected_devices_count`` (proto field 4) — the number
    of mesh peers expected on this system.  APK-confirmed (1.0.29).
    """
    local_comms_reason: LocalCommsHealthReason = LocalCommsHealthReason.UNSPECIFIED
    """``LocalCommsStatus.reason`` (proto field 6) — diagnostic reason for the
    current ``local_comms_health`` status (e.g. ``PARTIAL_VISIBILITY`` when
    some but not all expected peers are visible).  APK-confirmed (1.0.29).
    """
    local_comms_last_session_change: datetime | None = None
    """``LocalCommsStatus.last_session_change_ts`` (proto field 5) — when the
    local mesh session last changed.
    """
    # Display, radar and light telemetry (ControllerState fields 6–22). All are None /
    # UNSPECIFIED when the ``state`` sub-message was absent (SystemSnapshot.apply_controller
    # preserves the previous values).
    view_state: ControllerViewState = ControllerViewState.UNSPECIFIED
    """What the display is showing: SLEEP, GLANCE, ACTIVE or INTERACTING."""
    screen_brightness: float | None = None
    """Display brightness, 0.0–1.0 (0.0 while asleep)."""
    radar_target_detected: bool | None = None
    """The Dial's own mmWave radar reports a target (``mmwave_target_detect``).

    This radar is separate from the indoor unit's (``IndoorUnit.presence``).
    """
    radar_phase_detected: bool | None = None
    """The Dial radar's phase channel (``mmwave_phase_detect``); not yet seen true live."""
    ambient_light_lux: float | None = None
    """Calibrated ambient light at the Dial, in lux (``als_illuminance_calib_lx``)."""
    orientation: ControllerOrientation = ControllerOrientation.UNSPECIFIED
    """Wall-mounted (VERTICAL) or lying flat (HORIZONTAL)."""
    humidity_percent: float | None = None
    """Relative humidity from the Dial's SHT4x sensor; None on Dials that don't report it."""
    power_w: float | None = None
    """The Dial's own power draw (``power_meter_w``), ~0.85–1.2 W observed."""
    main_board_temperature_c: float | None = None
    power_board_temperature_c: float | None = None
    accelerometer_raw: tuple[int, int, int] | None = None
    """Raw accelerometer X/Y/Z counts."""
    hosted_wifi: WifiInfo | None = None
    """The home-network Wi-Fi link in full (the ``wifi_*`` fields are the common parts of it)."""
    manufactured_at: datetime | None = None
    """``ControllerHardware.production_ts``."""
    created_at: datetime | None = None
    """When this Dial was added to the system."""
    local_comms_updated_at: datetime | None = None
    controls_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with controls. The server sets it when controls
    or settings are written; automatic changes, such as auto-away, may not advance it."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: set by whoever made the change, so it depends on their clock."""
    settings_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with settings."""
    settings_updated_at: datetime | None = None
    """``settings.updated_ts``: the date of the last settings change."""
    unknown_remote_sensor_mode: int = (
        0  # wire value of remote_sensor_mode if not known here, else 0
    )
    state_empty: bool = False
    """The server sent a ``state`` with nothing in it: the Dial is offline and has no readings."""
    state_received_at: datetime | None = field(default=None, compare=False, repr=False)
    """When the snapshot first got the current state, if the state is dated later than that (the
    device's clock is fast). ``is_online`` then goes by this."""
    relationships_updated_at: datetime | None = None
    """``relationships.updated_ts``: when the links to other objects last changed."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``settings``, ``controls``, ``state``, ``relationships``, ``hosted_wifi_state``, ``local_comms_health``.
    The fields they hold are then placeholders, not values."""

    @property
    def ambient_temperature_c(self) -> float | None:
        """Calibrated ambient temperature used for system control.

        Use this for display and logic.  See also ``raw_thermistor_c`` for the
        uncorrected on-chip reading (biased high by self-heating).  ``None``
        when no state reading is available (e.g. unmerged stream diff).
        """
        return self.calibrated_ambient_c

    @property
    def uses_dial_temperature(self) -> bool | None:
        """True when the room is controlled to this Dial's temperature; None if unknown."""
        if self.remote_sensor_mode == RemoteSensorControlMode.UNSPECIFIED:
            return None
        return self.remote_sensor_mode == RemoteSensorControlMode.ENABLED

    @property
    def display_on(self) -> bool | None:
        """True unless the display is asleep; None when the view state is unknown."""
        if self.view_state == ControllerViewState.UNSPECIFIED:
            return None
        return self.view_state != ControllerViewState.SLEEP

    @property
    def presence_detected(self) -> bool | None:
        """True if the Dial's radar sees someone (target or phase channel).

        None when no state reading is available. Independent of the indoor unit's
        radar (see ``IndoorUnit.presence_detected``).
        """
        if self.radar_target_detected is None:
            return None
        return bool(self.radar_target_detected or self.radar_phase_detected)

    @property
    def wifi_band(self) -> str | None:
        """'5 GHz' or '2.4 GHz' based on frequency, or None if unknown."""
        if self.wifi_freq_mhz is None:
            return None
        return "5 GHz" if self.wifi_freq_mhz > 5000 else "2.4 GHz"

    @property
    def is_online(self) -> bool:
        """True if the Dial has reported its state within ``const.DEVICE_ONLINE_WINDOW``.

        Uses ``ControllerState.updated_ts`` (proto field 15), as the app does
        (``Controller.isOnline``). The app allows 5 minutes, but an idle system reports only
        every 5 minutes, so this allows 11. An offline Dial's timestamp stops advancing. A
        Dial with no state timestamp at all is offline: the server sends an offline Dial
        with no ``state``, or an empty one. (A sparse stream diff without ``state`` keeps the previous timestamp
        through ``SystemSnapshot.apply_controller``.)
        """
        return reported_recently(self.state_updated_at, self.state_received_at)

    @classmethod
    def from_proto(cls, proto: object, hw_map: dict[str, object] | None = None) -> Controller:
        """Construct from a protobuf Controller message.

        ``hw_map`` maps hardware_id → ControllerHardware proto, built once from
        ``HomeDatastoreSystem.controller_hardware`` and passed in at snapshot
        load time.  Stream diffs won't have it; fields default to None.
        """
        p = cast("Any", proto)
        st = cast("Any", present_submsg(proto, "state"))
        state_empty = isinstance(st, Message) and st.ByteSize() == 0
        if state_empty:
            st = None  # offline: its zeros are not readings
        lc = present_submsg(proto, "local_comms_health")
        updated_at = timestamp_or_none(getattr(st, "updated_ts", None)) if st is not None else None

        w = cast("Any", present_submsg(proto, "hosted_wifi_state"))
        wifi_last_seen = (
            timestamp_or_none(getattr(w, "updated_ts", None)) if w is not None else None
        )

        def _wifi(wstate: object | None) -> WifiInfo | None:
            if wstate is None:
                return None
            info = WifiInfo.from_proto(wstate)
            return info if info.reported else None  # keeps DISCONNECTED, SCANNING, …

        if w is not None:
            wifi_ssid, wifi_ip, wifi_signal_dbm, wifi_bssid, wifi_freq_mhz = parse_wifi_state(w)
        else:
            wifi_ssid, wifi_ip, wifi_signal_dbm = None, None, None
            wifi_bssid, wifi_freq_mhz = None, None

        rel = cast("Any", present_submsg(proto, "relationships"))
        controls = cast("Any", present_submsg(proto, "controls"))
        settings = cast("Any", present_submsg(proto, "settings"))

        serial: str | None = None
        model_sku: str | None = None
        fw_ver: str | None = None
        manufactured_at: datetime | None = None
        if hw_map and rel is not None:
            hw = lookup_hardware(hw_map, rel.hardware_id)
            if hw is not None:
                a = cast("Any", hw).attributes
                serial = a.serial_number or None
                model_sku = a.model_sku or None
                fw_ver = a.firmware_version or None
                manufactured_at = timestamp_or_none(getattr(a, "production_ts", None))

        return cls(
            id=p.header.object_id,
            system_id=p.header.system_id,
            space_id=rel.space_id if rel is not None else "",
            name=settings.name if settings is not None else "",
            description=getattr(settings, "description", "") if settings is not None else None,
            hosted_wifi=_wifi(w),
            manufactured_at=manufactured_at,
            created_at=timestamp_or_none(getattr(p.header, "created_ts", None)),
            controls_written_at=written_at(p, "controls"),
            settings_written_at=written_at(p, "settings"),
            settings_updated_at=block_updated_at(p, "settings"),
            controls_updated_at=block_updated_at(p, "controls"),
            raw_thermistor_c=st.sht4x_temperature_c if st is not None else None,
            pcb_temperature_a_c=st.encoder_temperature_c if st is not None else None,
            pcb_temperature_b_c=st.soc_temperature_c if st is not None else None,
            calibrated_ambient_c=st.calculated_ambient_temperature_c if st is not None else None,
            wifi_ssid=wifi_ssid,
            wifi_ip=wifi_ip,
            wifi_signal_dbm=wifi_signal_dbm,
            wifi_freq_mhz=wifi_freq_mhz,
            wifi_bssid=wifi_bssid,
            wifi_last_seen=wifi_last_seen,
            ap_wifi=_wifi(present_submsg(proto, "ap_wifi_state")),
            p2p_wifi=_wifi(present_submsg(proto, "p2p_wifi_state")),
            remote_sensor_mode=(
                enum_or(
                    RemoteSensorControlMode,
                    controls.remote_sensor_control_mode,
                    RemoteSensorControlMode.UNSPECIFIED,
                )
                if controls is not None
                else RemoteSensorControlMode.UNSPECIFIED
            ),
            software_update_info_id=(
                (rel.software_update_info_id or None) if rel is not None else None
            ),
            firmware_update_info_id=(
                (rel.firmware_update_info_id or None) if rel is not None else None
            ),
            serial_number=serial,
            model_sku=model_sku,
            firmware_version=fw_ver,
            state_updated_at=updated_at,
            state_empty=state_empty,
            unknown_remote_sensor_mode=(
                unknown_value(RemoteSensorControlMode, controls.remote_sensor_control_mode)
                if controls is not None
                else 0
            ),
            local_comms_health=enum_or(
                LocalCommsHealthStatus,
                getattr(lc, "status", 0),
                LocalCommsHealthStatus.UNSPECIFIED,
            ),
            local_comms_visible_devices=getattr(lc, "visible_devices_count", None),
            local_comms_expected_devices=getattr(lc, "expected_devices_count", None),
            local_comms_reason=enum_or(
                LocalCommsHealthReason,
                getattr(lc, "reason", 0),
                LocalCommsHealthReason.UNSPECIFIED,
            ),
            local_comms_last_session_change=local_comms_last_session_change(lc),
            local_comms_updated_at=timestamp_or_none(getattr(lc, "updated_ts", None)),
            relationships_updated_at=block_updated_at(proto, "relationships"),
            missing_blocks=missing_blocks(
                proto,
                "settings",
                "controls",
                "state",
                "relationships",
                "hosted_wifi_state",
                "local_comms_health",
            ),
            **_display_fields(st),
        )


def _display_fields(st: Any | None) -> dict[str, Any]:
    """Map ControllerState fields 6–22 to model fields (empty when state was absent)."""
    if st is None:
        return {}

    def g(name: str, default: Any = 0) -> Any:
        return getattr(st, name, default)

    return {
        "view_state": enum_or(
            ControllerViewState, g("view_state"), ControllerViewState.UNSPECIFIED
        ),
        "screen_brightness": g("screen_brightness", 0.0),
        "radar_target_detected": bool(g("mmwave_target_detect", False)),
        "radar_phase_detected": bool(g("mmwave_phase_detect", False)),
        "ambient_light_lux": g("als_illuminance_calib_lx", 0.0),
        "orientation": enum_or(
            ControllerOrientation, g("orientation"), ControllerOrientation.UNSPECIFIED
        ),
        # 0 % RH is not a real indoor reading: Dials without the sensor send 0.
        "humidity_percent": g("sht4x_humidity_percent", 0.0) or None,
        "power_w": g("power_meter_w", 0.0),
        "main_board_temperature_c": g("main_board_temperature_c", 0.0),
        "power_board_temperature_c": g("power_board_temperature_c", 0.0),
        "accelerometer_raw": (g("accel_x_raw"), g("accel_y_raw"), g("accel_z_raw")),
    }
