"""Constants for the Quilt cloud API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import Enum


class Environment(Enum):
    """Quilt API environment."""

    PROD = "prod"
    STAGING = "staging"
    DEV = "dev"


@dataclass(frozen=True, slots=True)
class _EndpointConfig:
    grpc_host: str
    token_host: str


_ENDPOINTS: dict[Environment, _EndpointConfig] = {
    Environment.PROD: _EndpointConfig(
        grpc_host="api.prod.quilt.cloud:443",
        token_host="token.prod.quilt.cloud",
    ),
    Environment.STAGING: _EndpointConfig(
        grpc_host="api.staging.quilt.cloud:443",
        token_host="token.staging.quilt.cloud",
    ),
    Environment.DEV: _EndpointConfig(
        grpc_host="api.dev.quilt.cloud:443",
        token_host="token.dev.quilt.cloud",
    ),
}


def grpc_host(env: Environment) -> str:
    """Return the gRPC host:port for the given environment."""
    return _ENDPOINTS[env].grpc_host


# AWS Cognito configuration (confirmed from live capture)
COGNITO_REGION = "us-west-2"
COGNITO_CLIENT_ID = "6lef74vtc8p7pgu47nmqubd9vn"

# App version sent with every gRPC call: the one the protos were last synced from
APP_VERSION = "1.0.35"

# Common placeholder / sentinel values seen in app and wire data.
EMPTY_COMFORT_SETTING_ID_SENTINEL: str = ""
UNSPECIFIED_HEAT_SETPOINT_SENTINEL_C: float = 0.0
UNSPECIFIED_COOL_SETPOINT_SENTINEL_C: float = 0.0
LOUVER_FIXED_POSITION_SENTINEL: float = 0.0
UNSET_MAX_FAN_SPEED_RPM_SENTINEL: float = 0.0
ABSENT_FAN_SPEED_MODE_SENTINEL: int = 0
PROTO_TIMESTAMP_UNSET_SECONDS: int = 0
UNKNOWN_SCHEDULE_SORT_ORDER_SENTINEL: int = 2_147_483_647

# Sentinel setpoint values used by the STANDBY comfort setting type.
# When a space is in STANDBY, heat/cool setpoints are meaningless (the unit
# is off).  The app fills them with these extreme out-of-range values rather
# than omitting the fields.  Any UI should treat these as "no real setpoint"
# and suppress display of the numeric values.
# Source: ComfortSettings.kt — ComfortSettingType.STANDBY default attributes.
STANDBY_HEAT_SENTINEL_C: float = 8.0
STANDBY_COOL_SENTINEL_C: float = 40.0

# Setpoints used when a room is turned on from Standby (whose stored setpoints are the
# sentinels above) and it has no usable Active preset to take them from.
DEFAULT_HEAT_SETPOINT_C: float = 20.0
DEFAULT_COOL_SETPOINT_C: float = 26.0

# How long after its last state report an indoor unit or Dial still counts as online.
# An idle system reports every 300 s (measured live 2026-12), with reports up to ~8 s old on
# arrival, so a 5-minute limit marks healthy devices offline just before each report. This
# allows two intervals plus a margin: one missed report is tolerated, two are not.
DEVICE_ONLINE_WINDOW = timedelta(minutes=11)

# How long one request may take. Keepalive catches a dead connection, but not a server that
# accepts a request and never answers it. Does not apply to the notifier stream.
RPC_TIMEOUT_S = 30.0

# How long the notifier stream may stay silent before it is reconnected. Devices report every
# 300 s, so this allows two missed reports. The server may still be there with nothing to say
# (every device offline), so silence only causes a reconnect, never an error.
STREAM_SILENCE_LIMIT_S = DEVICE_ONLINE_WINDOW.total_seconds()

# gRPC keepalive settings
GRPC_CHANNEL_OPTIONS: list[tuple[str, int]] = [
    ("grpc.keepalive_time_ms", 30_000),
    ("grpc.keepalive_timeout_ms", 10_000),
    ("grpc.keepalive_permit_without_calls", 1),
    ("grpc.http2.max_pings_without_data", 0),
]
