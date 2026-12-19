"""Cognito authentication — email OTP login and token refresh.

The OTP callback is injectable so that library consumers can provide their own
UI (CLI prompt, web form, etc.) without depending on stdin.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from typing import cast

from quilt_hp import _cognito
from quilt_hp.const import COGNITO_CLIENT_ID
from quilt_hp.exceptions import QuiltAuthError, QuiltConnectionError
from quilt_hp.tokens import (
    CachedTokens,
    RefreshFailureAction,
    TokenRefreshContext,
    TokenRefreshHooks,
    TokenRefreshPolicy,
    TokenRefreshReason,
    TokenStoreLike,
)

# Type for the OTP callback: receives the email, returns the OTP code.
# Supports both sync and async callables.
type OtpCallback = Callable[[str], str | Awaitable[str]]
type CognitoAuthResult = dict[str, str | int]

logger = logging.getLogger(__name__)


async def _resolve_otp(callback: OtpCallback, email: str) -> str:
    """Call the OTP callback, handling both sync and async variants."""
    result = callback(email)
    if isinstance(result, str):
        return result
    return await result


def _require_str(result: CognitoAuthResult, key: str) -> str:
    value = result.get(key)
    if isinstance(value, str):
        return value
    raise QuiltAuthError(f"Authentication response missing valid {key!r}.")


def _expires_in_s(result: CognitoAuthResult) -> int:
    value = result.get("ExpiresIn")
    if isinstance(value, int):
        return value
    logger.warning("Authentication response missing valid ExpiresIn; using default")
    return 3600


async def _do_otp_login(email: str, otp_callback: OtpCallback) -> CognitoAuthResult:
    """Full OTP flow. Returns Cognito AuthenticationResult dict."""
    # Step 1: Initiate CUSTOM_AUTH
    resp = await _cognito.call(
        "InitiateAuth",
        {
            "AuthFlow": "CUSTOM_AUTH",
            "AuthParameters": {"USERNAME": email},
            "ClientId": COGNITO_CLIENT_ID,
            "ClientMetadata": {},
        },
        "Auth failed",
    )
    if resp.get("ChallengeName") != "CUSTOM_CHALLENGE":
        raise QuiltAuthError(f"Unexpected challenge: {resp.get('ChallengeName')}")

    session = resp.get("Session")
    if not isinstance(session, str):
        raise QuiltAuthError("Authentication challenge missing valid Session.")

    # Step 2: Get OTP from the caller
    otp = await _resolve_otp(otp_callback, email)

    # Step 3: Respond to challenge
    resp2 = await _cognito.call(
        "RespondToAuthChallenge",
        {
            "ClientId": COGNITO_CLIENT_ID,
            "ChallengeName": "CUSTOM_CHALLENGE",
            "Session": session,
            "ChallengeResponses": {"USERNAME": email, "ANSWER": otp},
            "ClientMetadata": {},
        },
        "OTP challenge failed",
    )
    auth_result = resp2.get("AuthenticationResult")
    if not isinstance(auth_result, dict):
        raise QuiltAuthError("Authentication response missing AuthenticationResult.")
    return cast("CognitoAuthResult", auth_result)


async def _do_refresh(refresh_token: str) -> CognitoAuthResult:
    """Use a refresh token to get a new IdToken."""
    resp = await _cognito.call(
        "InitiateAuth",
        {
            "AuthFlow": "REFRESH_TOKEN_AUTH",
            "AuthParameters": {"REFRESH_TOKEN": refresh_token},
            "ClientId": COGNITO_CLIENT_ID,
        },
        "Token refresh failed",
    )
    auth_result = resp.get("AuthenticationResult")
    if not isinstance(auth_result, dict):
        raise QuiltAuthError("Refresh response missing AuthenticationResult.")
    return cast("CognitoAuthResult", auth_result)


async def load_tokens(token_store: TokenStoreLike, email: str) -> CachedTokens | None:
    load = token_store.load
    if inspect.iscoroutinefunction(load):
        return await cast("Callable[[str], Awaitable[CachedTokens | None]]", load)(email)
    sync_load = cast("Callable[[str], CachedTokens | None]", load)
    return await asyncio.to_thread(sync_load, email)


async def _save_tokens(token_store: TokenStoreLike, email: str, tokens: CachedTokens) -> None:
    save = token_store.save
    if inspect.iscoroutinefunction(save):
        await cast(
            "Callable[[str, CachedTokens], Awaitable[None]]",
            save,
        )(email, tokens)
        return
    sync_save = cast("Callable[[str, CachedTokens], None]", save)
    await asyncio.to_thread(sync_save, email, tokens)


async def authenticate(
    email: str,
    otp_callback: OtpCallback | None = None,
    token_store: TokenStoreLike | None = None,
    *,
    refresh_context: TokenRefreshContext | None = None,
    refresh_hooks: TokenRefreshHooks | None = None,
    refresh_policy: TokenRefreshPolicy | None = None,
) -> str:
    """Return a valid Cognito IdToken (JWT) for the given email.

    1. If *token_store* has a valid cached token → return it.
    2. If *token_store* has a refresh token → use REFRESH_TOKEN_AUTH.
    3. Fall back to the full OTP flow (requires *otp_callback*).

    Token persistence is delegated to *token_store*. Pass ``None`` for
    purely in-memory/stateless operation (caller handles caching).

    When *refresh_context* indicates the server rejected the current token
    (transport/stream ``UNAUTHENTICATED``), the locally cached IdToken is
    not trusted even if unexpired — a refresh is forced.  Otherwise a
    revoked-but-unexpired token would be returned right back to the caller.
    """
    cached = await load_tokens(token_store, email) if token_store is not None else None
    server_rejected_token = refresh_context is not None and refresh_context.reason in (
        TokenRefreshReason.TRANSPORT_UNAUTHENTICATED,
        TokenRefreshReason.STREAM_UNAUTHENTICATED,
    )

    # 1. Valid cached IdToken
    if cached is not None and not cached.is_expired and not server_rejected_token:
        logger.debug("Using cached token")
        return cached.id_token

    # 2. Refresh token
    if cached is not None and cached.refresh_token:
        logger.debug("Starting token refresh")
        context = refresh_context or TokenRefreshContext(
            reason=TokenRefreshReason.EXPIRED_CACHED_TOKEN,
            source="authenticate",
        )
        if refresh_hooks is not None:
            await refresh_hooks.on_refresh_start(context)
        try:
            result = await _do_refresh(cached.refresh_token)
        except QuiltConnectionError as exc:
            # The refresh token wasn't rejected, the service couldn't be reached or is busy:
            # report it, but don't ask for a new OTP (that would need the same service).
            if refresh_hooks is not None:
                await refresh_hooks.on_refresh_failure(context, exc)
            raise
        except QuiltAuthError as exc:
            if refresh_hooks is not None:
                await refresh_hooks.on_refresh_failure(context, exc)
            action = (
                refresh_policy.on_refresh_failure(context, exc)
                if refresh_policy is not None
                else RefreshFailureAction.FALLBACK_TO_OTP
            )
            if action == RefreshFailureAction.RAISE or otp_callback is None:
                raise
            logger.warning("Refresh failed; falling back to OTP")
        else:
            # Cognito user pools may rotate the refresh token; persist the
            # new one or the stored token dies after first use.
            rotated = result.get("RefreshToken")
            tokens = CachedTokens(
                id_token=_require_str(result, "IdToken"),
                refresh_token=(
                    rotated if isinstance(rotated, str) and rotated else cached.refresh_token
                ),
                expires_at=time.time() + _expires_in_s(result),
            )
            if token_store is not None:
                await _save_tokens(token_store, email, tokens)
            if refresh_hooks is not None:
                await refresh_hooks.on_refresh_success(context, tokens)
            logger.info("Token refresh succeeded")
            return tokens.id_token

    # 3. Full OTP login
    if otp_callback is None:
        raise QuiltAuthError(
            "No valid cached token and no otp_callback provided. "
            "Call authenticate() with an otp_callback to perform the "
            "OTP login flow."
        )

    result = await _do_otp_login(email, otp_callback)
    # Expiry is measured from token receipt — the user may take minutes to
    # enter the OTP code.
    tokens = CachedTokens(
        id_token=_require_str(result, "IdToken"),
        refresh_token=_require_str(result, "RefreshToken") if "RefreshToken" in result else "",
        expires_at=time.time() + _expires_in_s(result),
    )
    if token_store is not None:
        await _save_tokens(token_store, email, tokens)
    logger.info("OTP login succeeded")
    return tokens.id_token
