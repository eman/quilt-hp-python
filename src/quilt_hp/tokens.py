"""Token types and storage protocols for Quilt authentication.

The core library defines the data types and an async-first ``TokenStore``
protocol. Persistence is the caller's responsibility — the CLI provides
``FileStore`` in ``quilt_hp.cli.store``.
"""

from __future__ import annotations

import inspect
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, cast

_TOKEN_BUFFER_S = 300  # treat tokens as expired 5 min before actual expiry

# Cache whether a refresh callback accepts a TokenRefreshContext argument,
# so inspect.signature is only called once per unique callable.
_REFRESH_CALLBACK_HAS_PARAMS: weakref.WeakKeyDictionary[object, bool] = weakref.WeakKeyDictionary()


@dataclass(slots=True)
class CachedTokens:
    """A Cognito IdToken plus its refresh token and expiry timestamp."""

    id_token: str
    refresh_token: str
    expires_at: float  # unix timestamp

    @property
    def is_expired(self) -> bool:
        """True if the IdToken has expired (with a 5-minute safety buffer)."""
        return time.time() > self.expires_at - _TOKEN_BUFFER_S


class TokenStore(Protocol):
    """Async-first protocol for token persistence.

    Implement this to integrate with any storage backend
    (filesystem, HA secure storage, database, keychain, …).
    """

    async def load(self, email: str) -> CachedTokens | None:
        """Return cached tokens for *email*, or None if absent / invalid."""
        ...

    async def save(self, email: str, tokens: CachedTokens) -> None:
        """Persist *tokens* for *email*."""
        ...


class MemoryTokenStore:
    """Keeps tokens in memory only: they are lost when the process exits.

    ``QuiltClient`` uses one when no ``token_store`` is given, so the refresh token
    from login is kept and the session can be renewed when the IdToken expires.
    """

    def __init__(self) -> None:
        self._tokens: dict[str, CachedTokens] = {}

    async def load(self, email: str) -> CachedTokens | None:
        """Return the tokens saved for *email*, if any."""
        return self._tokens.get(email)

    async def save(self, email: str, tokens: CachedTokens) -> None:
        """Keep *tokens* for *email*."""
        self._tokens[email] = tokens


class LegacyTokenStore(Protocol):
    """Compatibility protocol for existing synchronous token stores."""

    def load(self, email: str) -> CachedTokens | None:
        """Return cached tokens for *email*, or None if absent / invalid."""
        ...

    def save(self, email: str, tokens: CachedTokens) -> None:
        """Persist *tokens* for *email*."""
        ...


type TokenStoreLike = TokenStore | LegacyTokenStore
type TokenPersistenceBackend = TokenStoreLike


class CurrentTokenProvider(Protocol):
    """Protocol for objects that can provide the current auth token."""

    def get_current_token(self) -> str:
        """Return the current authorization token."""
        ...


class TokenRefreshReason(StrEnum):
    """Why a token refresh is being attempted."""

    EXPIRED_CACHED_TOKEN = "expired_cached_token"
    TRANSPORT_UNAUTHENTICATED = "transport_unauthenticated"
    STREAM_UNAUTHENTICATED = "stream_unauthenticated"


@dataclass(slots=True, frozen=True)
class TokenRefreshContext:
    """Context describing a token refresh attempt."""

    reason: TokenRefreshReason
    source: str
    attempt: int = 1
    rejected_token: str | None = field(default=None, repr=False, compare=False)
    """The IdToken the server rejected, if known. A secret: don't log it."""


class RefreshFailureAction(StrEnum):
    """Policy decision for handling refresh failures."""

    FALLBACK_TO_OTP = "fallback_to_otp"
    RAISE = "raise"


class TokenRefreshHooks(Protocol):
    """Optional lifecycle hooks invoked around token refresh attempts."""

    async def on_refresh_start(self, context: TokenRefreshContext) -> None:
        """Called before attempting token refresh."""
        ...

    async def on_refresh_success(self, context: TokenRefreshContext, tokens: CachedTokens) -> None:
        """Called when refresh succeeds and new tokens are produced."""
        ...

    async def on_refresh_failure(self, context: TokenRefreshContext, error: Exception) -> None:
        """Called when refresh fails."""
        ...


class TokenRefreshPolicy(Protocol):
    """Host-defined policy for deciding what to do after refresh failure."""

    def on_refresh_failure(
        self, context: TokenRefreshContext, error: Exception
    ) -> RefreshFailureAction:
        """Return fallback strategy when refresh fails."""
        ...


type _RefreshCallback = (
    Callable[[], Awaitable[None]] | Callable[[TokenRefreshContext], Awaitable[None]]
)


async def invoke_refresh_callback(
    refresh_callback: _RefreshCallback, context: TokenRefreshContext
) -> None:
    """Invoke a refresh callback, passing context only if it accepts a parameter.

    Whether each callback accepts a ``TokenRefreshContext`` argument is cached
    per underlying function in a WeakKeyDictionary so that
    ``inspect.signature`` is only called once per callback.  Bound methods are
    cached by their ``__func__`` — each attribute access creates a new bound
    method object, which would never hit an identity-keyed cache; the
    parameter count (computed from the bound signature, which excludes
    ``self``) is identical for all instances of the same class.
    """
    cache_key = getattr(refresh_callback, "__func__", refresh_callback)
    try:
        has_params = _REFRESH_CALLBACK_HAS_PARAMS.get(cache_key)
    except TypeError:
        has_params = None  # non-weakrefable callable — skip cache
    if has_params is None:
        try:
            has_params = bool(inspect.signature(refresh_callback).parameters)
        except TypeError, ValueError:
            has_params = False
        try:
            _REFRESH_CALLBACK_HAS_PARAMS[cache_key] = has_params
        except TypeError:
            pass  # non-weakrefable callable — skip caching
    if has_params:
        await cast("Callable[[TokenRefreshContext], Awaitable[None]]", refresh_callback)(context)
        return
    await cast("Callable[[], Awaitable[None]]", refresh_callback)()
