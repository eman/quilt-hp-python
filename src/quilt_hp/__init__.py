"""quilt_hp — Async Python client for Quilt mini-split HVAC systems."""

from quilt_hp.auth import OtpCallback
from quilt_hp.bluetooth import BluetoothControlClient, discover_dials
from quilt_hp.client import QuiltClient
from quilt_hp.const import Environment
from quilt_hp.exceptions import (
    QuiltActionError,
    QuiltAuthError,
    QuiltBluetoothError,
    QuiltConnectionError,
    QuiltError,
    QuiltNotFoundError,
    QuiltPreconditionError,
    QuiltStreamError,
)
from quilt_hp.services.streaming import NotifierStream, StreamEvent
from quilt_hp.tokens import (
    CachedTokens,
    LegacyTokenStore,
    MemoryTokenStore,
    RefreshFailureAction,
    TokenRefreshContext,
    TokenRefreshHooks,
    TokenRefreshPolicy,
    TokenRefreshReason,
    TokenStore,
)

__version__ = "0.7.5"

__all__ = [
    "BluetoothControlClient",
    "CachedTokens",
    "Environment",
    "LegacyTokenStore",
    "MemoryTokenStore",
    "NotifierStream",
    "OtpCallback",
    "QuiltActionError",
    "QuiltAuthError",
    "QuiltBluetoothError",
    "QuiltClient",
    "QuiltConnectionError",
    "QuiltError",
    "QuiltNotFoundError",
    "QuiltPreconditionError",
    "QuiltStreamError",
    "RefreshFailureAction",
    "StreamEvent",
    "TokenRefreshContext",
    "TokenRefreshHooks",
    "TokenRefreshPolicy",
    "TokenRefreshReason",
    "TokenStore",
    "discover_dials",
]
