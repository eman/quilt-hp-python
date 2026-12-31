"""QuiltSmartModule (QSM) model — the WiFi compute module embedded in each IDU.

Each indoor unit contains one QSM that handles:
- Cloud connectivity + local Zenoh mesh connectivity (three WiFi interfaces:
  hosted, AP, P2P)
- Presence detection (phase + target radar channels)
- Ambient light sensing (ALS: illuminance, IR, combined)
- Accelerometer (X/Y/Z — detects unit tilt/movement)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from quilt_hp.models._helpers import (
    block_updated_at,
    enum_or,
    local_comms_last_session_change,
    missing_blocks,
    parse_wifi_state,
    present_submsg,
    timestamp_or_none,
    written_at,
)
from quilt_hp.models.enums import (
    LocalCommsHealthReason,
    LocalCommsHealthStatus,
    WifiConnectionState,
)


@dataclass(slots=True)
class WifiInfo:
    """WiFi interface snapshot (one of three on a QSM)."""

    ssid: str | None
    ip: str | None
    signal_dbm: int | None
    bssid: str | None = None
    frequency_mhz: int | None = None
    connection_state: WifiConnectionState = WifiConnectionState.UNSPECIFIED
    noise_dbm: int | None = None
    """Noise floor; signal minus noise is the link's signal-to-noise ratio."""
    rx_invalid_fragments: int | None = None
    tx_excessive_retries: int | None = None
    ipv6: str | None = None
    updated_at: datetime | None = None

    @property
    def snr_db(self) -> int | None:
        """Signal-to-noise ratio, when both are reported."""
        if self.signal_dbm is None or self.noise_dbm is None:
            return None
        return self.signal_dbm - self.noise_dbm

    @property
    def connected(self) -> bool:
        """Connected to a network: the reported connection phase is COMPLETED.

        Older payloads without a connection phase count as connected when they name a network.
        """
        if self.connection_state == WifiConnectionState.UNSPECIFIED:
            return bool(self.ssid)
        return self.connection_state == WifiConnectionState.COMPLETED

    @property
    def reported(self) -> bool:
        """The interface reported anything (a network or a connection phase)."""
        return bool(self.ssid) or self.connection_state != WifiConnectionState.UNSPECIFIED

    @property
    def band(self) -> str | None:
        """'5 GHz' or '2.4 GHz' based on frequency, or None if unknown."""
        if self.frequency_mhz is None:
            return None
        return "5 GHz" if self.frequency_mhz > 5000 else "2.4 GHz"

    @classmethod
    def from_proto(cls, proto: object) -> WifiInfo:
        ssid, ip, signal_dbm, bssid, frequency_mhz = parse_wifi_state(proto)
        p = cast("Any", proto)
        return cls(
            ssid=ssid,
            ip=ip,
            signal_dbm=signal_dbm,
            bssid=bssid,
            frequency_mhz=frequency_mhz,
            connection_state=enum_or(
                WifiConnectionState,
                getattr(p, "wifi_state", 0),
                WifiConnectionState.UNSPECIFIED,
            ),
            noise_dbm=getattr(p, "noise_level_dbm", 0) or None,
            rx_invalid_fragments=getattr(p, "rx_invalid_frag", None),
            tx_excessive_retries=getattr(p, "tx_excessive_retries", None),
            ipv6=getattr(p, "ipv6_address", "") or None,
            updated_at=timestamp_or_none(getattr(p, "updated_ts", None)),
        )


@dataclass(slots=True)
class QsmSensors:
    """Raw sensor data from the QSM (updated every few seconds)."""

    # Radar presence sensor (mm-wave)
    phase_detected_raw: float  # phase-channel detection strength
    target_detected_raw: float  # target-channel detection strength

    # Ambient light sensor
    als_illuminance_raw: int  # broadband illuminance
    als_ir_raw: int  # IR channel
    als_both_raw: int  # combined

    # Accelerometer (detects unit orientation/tilt)
    accel_x_raw: int
    accel_y_raw: int
    accel_z_raw: int
    updated_at: datetime | None = None


@dataclass(slots=True)
class QuiltSmartModule:
    """A QSM — the WiFi compute module embedded in every Quilt indoor unit."""

    id: str
    system_id: str
    led_color_code: int
    sensors: QsmSensors | None
    hosted_wifi: WifiInfo | None  # normal station mode (connects to home network)
    ap_wifi: WifiInfo | None  # access-point mode (direct device provisioning)
    p2p_wifi: WifiInfo | None  # peer-to-peer / Wi-Fi Direct (usually empty)
    software_update_info_id: str | None = None
    firmware_update_info_id: str | None = None
    local_comms_health: LocalCommsHealthStatus = field(default=LocalCommsHealthStatus.UNSPECIFIED)
    """Local mesh health (proto field 8). Available on app 1.0.26+.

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
    created_at: datetime | None = None
    """When this module was added to the system."""
    local_comms_updated_at: datetime | None = None
    controls_written_at: datetime | None = None
    """``header.updated_ts`` of the last update with controls. The server sets it when controls
    or settings are written; automatic changes, such as auto-away, may not advance it."""
    controls_updated_at: datetime | None = None
    """``controls.updated_ts``: set by whoever made the change, so it depends on their clock."""
    relationships_updated_at: datetime | None = None
    """``relationships.updated_ts``: when the links to other objects last changed."""
    missing_blocks: frozenset[str] = field(default=frozenset(), compare=False, repr=False)
    """The blocks the server's message left out, as a partial stream update does, of:
    ``controls``, ``relationships``, ``local_comms_health``.
    The fields they hold are then placeholders, not values."""

    @property
    def controls_absent(self) -> bool:
        """True for a partial update without controls; ``led_color_code`` is then meaningless."""
        return "controls" in self.missing_blocks

    @classmethod
    def from_proto(cls, proto: object) -> QuiltSmartModule:
        """Construct from a protobuf QuiltSmartModule message.

        Sub-messages absent from a sparse stream diff parse to ``None`` /
        sentinel defaults; ``SystemSnapshot.apply_qsm`` preserves existing
        snapshot data for them.
        """
        p = cast("Any", proto)
        c = cast("Any", present_submsg(proto, "controls"))
        s = cast("Any", present_submsg(proto, "state"))

        sensors: QsmSensors | None = None
        if s is not None:
            sensors = QsmSensors(
                phase_detected_raw=s.phase_detected_raw,
                target_detected_raw=s.target_detected_raw,
                als_illuminance_raw=s.als_illuminance_raw,
                als_ir_raw=s.als_ir_raw,
                als_both_raw=s.als_both_raw,
                accel_x_raw=s.accel_x_raw,
                accel_y_raw=s.accel_y_raw,
                accel_z_raw=s.accel_z_raw,
                updated_at=timestamp_or_none(getattr(s, "updated_ts", None)),
            )

        def _wifi(w: object | None) -> WifiInfo | None:
            if w is None:
                return None
            info = WifiInfo.from_proto(w)
            return info if info.reported else None  # keeps DISCONNECTED, SCANNING, …

        rel = cast("Any", present_submsg(proto, "relationships"))
        lc = present_submsg(proto, "local_comms_health")
        return cls(
            id=p.header.object_id,
            created_at=timestamp_or_none(getattr(p.header, "created_ts", None)),
            controls_written_at=written_at(p, "controls"),
            controls_updated_at=block_updated_at(p, "controls"),
            system_id=p.header.system_id,
            led_color_code=c.led_color_code if c is not None else 0,
            sensors=sensors,
            hosted_wifi=_wifi(present_submsg(proto, "hosted_wifi_state")),
            ap_wifi=_wifi(present_submsg(proto, "ap_wifi_state")),
            p2p_wifi=_wifi(present_submsg(proto, "p2p_wifi_state")),
            software_update_info_id=(
                (rel.software_update_info_id or None) if rel is not None else None
            ),
            firmware_update_info_id=(
                (rel.firmware_update_info_id or None) if rel is not None else None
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
                proto, "controls", "relationships", "local_comms_health"
            ),
        )
