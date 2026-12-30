from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import IntEnum

from quilt_hp.const import DEVICE_ONLINE_WINDOW, PROTO_TIMESTAMP_UNSET_SECONDS


def enum_or[E: IntEnum](cls: type[E], value: int, default: E) -> E:
    """``cls(value)``, or ``default`` for a value this library version doesn't know yet."""
    try:
        return cls(value)
    except ValueError:
        return default


def unknown_value(cls: type[IntEnum], value: int) -> int:
    """``value`` if this library version doesn't know it, else 0.

    Kept beside an enum that is written back to the server: ``enum_or`` reads an unknown value
    as UNSPECIFIED, and writing that would erase the real setting.
    """
    try:
        cls(value)
    except ValueError:
        return value or 0
    return 0


def local_comms_last_session_change(local_comms_status: object) -> datetime | None:
    """Return ``LocalCommsStatus.last_session_change_ts`` as an aware datetime.

    Returns ``None`` when the status message or timestamp is absent.
    """
    ts = getattr(local_comms_status, "last_session_change_ts", None)
    seconds = getattr(ts, "seconds", 0) if ts is not None else 0
    if not seconds:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC)


def proto_has_field(proto: object, name: str) -> bool:
    """Return True when a message-typed field is present on the wire.

    Works with generated protobuf messages (via ``HasField``) and with
    lightweight test stubs (attribute exists and is not ``None``).  proto3
    scalar fields without presence semantics (``HasField`` raises
    ``ValueError``) fall back to the attribute check.

    This is the only reliable proto3 absence test: truthiness does not work
    because an unset sub-message returns a truthy default instance, and
    ``getattr(msg, field, None)`` never returns ``None`` for real protos.
    """
    has_field = getattr(proto, "HasField", None)
    if callable(has_field):
        try:
            return bool(has_field(name))
        except ValueError:
            pass  # field without explicit presence — fall back to attribute check
    return getattr(proto, name, None) is not None


def present_submsg(proto: object, name: str) -> object | None:
    """Return the sub-message when present on the wire, else ``None``."""
    return getattr(proto, name) if proto_has_field(proto, name) else None


def missing_blocks(proto: object, *names: str) -> frozenset[str]:
    """The sub-messages among ``names`` that are absent from the wire."""
    return frozenset(name for name in names if not proto_has_field(proto, name))


def filled_controls(proto: object) -> object | None:
    """The ``controls`` of a room or indoor unit, or None if absent or holding only a date.

    Real controls always say more, such as the mode. Taking an empty block for values would
    blank the snapshot, and the next write would send those blanks.
    """
    controls = present_submsg(proto, "controls")
    list_fields = getattr(controls, "ListFields", None)
    if callable(list_fields) and all(f.name == "updated_ts" for f, _ in list_fields()):
        return None
    return controls


def timestamp_or_none(ts: object) -> datetime | None:
    """Convert a proto Timestamp to a datetime, or None when unset/absent."""
    if ts is None:
        return None
    seconds = getattr(ts, "seconds", PROTO_TIMESTAMP_UNSET_SECONDS)
    if seconds == PROTO_TIMESTAMP_UNSET_SECONDS:
        return None
    # Microseconds matter for ordering: two updates can land in the same second.
    return datetime.fromtimestamp(seconds, tz=UTC).replace(
        microsecond=getattr(ts, "nanos", 0) // 1000
    )


def written_at(proto: object, part: str) -> datetime | None:
    """``header.updated_ts`` if the message carries ``part`` (controls or settings), else None."""
    if not proto_has_field(proto, part):
        return None
    return header_updated_at(proto)


def header_updated_at(proto: object) -> datetime | None:
    """``header.updated_ts``: when the server last stored this object."""
    return timestamp_or_none(getattr(getattr(proto, "header", None), "updated_ts", None))


def block_updated_at(proto: object, part: str) -> datetime | None:
    """``updated_ts`` of the block ``part`` itself, or None when it is absent."""
    return timestamp_or_none(getattr(present_submsg(proto, part), "updated_ts", None))


def reported_recently(updated_at: datetime | None, received_at: datetime | None = None) -> bool:
    """True if a device's last state report is within ``DEVICE_ONLINE_WINDOW``.

    ``received_at`` replaces the date of a report from a device whose clock is fast; otherwise
    the device would count as online until that date. One with no report timestamp is offline.
    """
    if updated_at is None:
        return False
    return datetime.now(tz=UTC) - (received_at or updated_at) < DEVICE_ONLINE_WINDOW


# How far apart we can get two reports that crossed, one fetched while the other was streamed. A
# fetch takes less, and it is short enough that a device whose clock was set back isn't ignored
# for long.
_MAX_CROSSING = timedelta(seconds=60)


def crossed(a_received_at: datetime | None, b_received_at: datetime | None) -> bool:
    """True if two reports with future dates came so close together that they may have crossed.

    When we got them then doesn't tell their order. Their own dates do, though wrong, if both come
    from the same device. The arguments are None for a report without a future date.
    """
    if a_received_at is None or b_received_at is None:
        return False
    return abs(a_received_at - b_received_at) <= _MAX_CROSSING


def _id_variant_keys(raw: str) -> tuple[str, ...]:
    """Return ID variant keys in deterministic priority order (exact → tail → casefold)."""
    tail_slash = raw.rsplit("/", 1)[-1]
    tail_colon = raw.rsplit(":", 1)[-1]
    return (
        raw,
        tail_slash,
        tail_colon,
        raw.casefold(),
        tail_slash.casefold(),
        tail_colon.casefold(),
    )


def _id_variants(value: str | None) -> set[str]:
    """Return raw and normalized ID variants for matching resource IDs."""
    if not value:
        return set()
    raw = value.strip()
    if not raw:
        return set()
    return {v for v in _id_variant_keys(raw) if v}


def lookup_hardware(hw_map: dict[str, object], hardware_id: str | None) -> object | None:
    """Resolve hardware objects across common ID formats.

    Keys are tried in deterministic priority order: exact → tail (after last
    ``/`` or ``:`` separator) → casefold variants, matching the behaviour of
    the original implementation.
    """
    if not hardware_id:
        return None
    raw = hardware_id.strip()
    if not raw:
        return None
    for key in _id_variant_keys(raw):
        hw = hw_map.get(key)
        if hw is not None:
            return hw
    return None


def parse_wifi_state(
    proto: object,
) -> tuple[str | None, str | None, int | None, str | None, int | None]:
    """Extract WiFi fields while preserving explicit zero signal values.

    Returns ``(ssid, ip, signal_dbm, bssid, frequency_mhz)``. ``bssid`` and
    ``frequency_mhz`` are wire-present on the shared ``WifiState`` message
    used by both QSM and Controller hosted-wifi state (confirmed via raw
    proto capture 2026-07-03) and identify which physical AP radio/band a
    device is associated with.
    """
    ssid = getattr(proto, "ssid", "") or None
    ip = getattr(proto, "ipv4_address", None) or None
    signal = getattr(proto, "signal_level_dbm", None)
    bssid = getattr(proto, "bssid", "") or None
    frequency_mhz = getattr(proto, "frequency_mhz", None) or None
    return ssid, ip, (signal if signal is not None else None), bssid, frequency_mhz
