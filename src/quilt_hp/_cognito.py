"""The two AWS Cognito calls that signing in needs, as plain HTTPS requests.

Neither call is signed or needs AWS credentials, so the AWS SDK isn't used: importing it took
most of the library's start-up time, and it let AWS profiles and config files break sign-in.
"""

from __future__ import annotations

import asyncio
import functools
import http.client
import json
import logging
import random
import ssl
import urllib.error
import urllib.request
from typing import Any, Final, cast

import certifi

from quilt_hp.const import COGNITO_REGION
from quilt_hp.exceptions import QuiltAuthError, QuiltConnectionError

logger = logging.getLogger(__name__)

_ENDPOINT = f"https://cognito-idp.{COGNITO_REGION}.amazonaws.com/"
_CONNECT_TIMEOUT_S: Final = 5
_READ_TIMEOUT_S: Final = 15
_MAX_ATTEMPTS: Final = 5
_BACKOFF_S = 1.0  # the longest first delay; doubles for every attempt

# Cognito errors that say nothing about the credentials: the request may succeed if retried.
_QUOTA_CODE = "LimitExceededException"  # not within seconds, though
_TRANSIENT_CODES = frozenset(
    {
        "TooManyRequestsException",
        "ThrottlingException",
        _QUOTA_CODE,
        "InternalErrorException",
        "ServiceUnavailable",
        "RequestTimeout",
        "RequestTimeoutException",
    }
)


class _Connection(http.client.HTTPSConnection):
    """Gives up sooner on connecting than on waiting for the answer."""

    def connect(self) -> None:
        self.timeout = _CONNECT_TIMEOUT_S
        super().connect()
        self.sock.settimeout(_READ_TIMEOUT_S)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self._ssl_context = context

    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_Connection, req, context=self._ssl_context)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Cognito never redirects: one comes from something else, e.g. a captive portal."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        return None


@functools.cache  # about 1 MB each, and urllib's reference cycles would keep old ones a while
def _ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()  # the system's certificates, e.g. a company's own
    context.load_verify_locations(certifi.where())  # some Python builds find none of those
    return context


def _check_proxy(host: str) -> None:
    """Refuse a proxy that is itself reached over TLS.

    ``urllib`` would talk to it unencrypted, and so send it any proxy password in the clear.
    """
    proxy = urllib.request.getproxies().get("https", "")
    if proxy.lower().startswith("https:") and not urllib.request.proxy_bypass(host):
        raise ValueError("proxies with an https:// address aren't supported, only http:// ones")


def _post(operation: str, payload: dict[str, object]) -> tuple[int, bytes]:
    """Send one request and return the HTTP status and body. Blocks: run it in a thread."""
    request = urllib.request.Request(
        _ENDPOINT,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{operation}",
            "User-Agent": "quilt-hp-python",
        },
    )
    # Uses the proxy that the environment names, if any.
    _check_proxy(request.host)
    opener = urllib.request.build_opener(_HTTPSHandler(_ssl_context()), _NoRedirect())
    try:
        with opener.open(request, timeout=_READ_TIMEOUT_S) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read()


def _parse(body: bytes) -> dict[str, Any] | None:
    try:
        parsed = json.loads(body)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def call(operation: str, payload: dict[str, object], failure: str) -> dict[str, object]:
    """Call a Cognito operation, retrying while it can't be reached or is busy.

    Raises ``QuiltAuthError``, starting with ``failure``, when Cognito rejects the request,
    and ``QuiltConnectionError`` when the outcome says nothing about the credentials.
    """
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            return await _attempt(operation, payload, failure)
        except _RetryableError as exc:
            if attempt == _MAX_ATTEMPTS:
                raise QuiltConnectionError(str(exc)) from exc.__cause__
            logger.debug("Sign-in service call failed, retrying: %s", exc)
        await asyncio.sleep(random.random() * _BACKOFF_S * 2 ** (attempt - 1))
    raise AssertionError("unreachable")


class _RetryableError(Exception):
    """A failure that a later attempt may not have."""


async def _attempt(operation: str, payload: dict[str, object], failure: str) -> dict[str, object]:
    try:
        status, body = await asyncio.to_thread(_post, operation, payload)
    except (OSError, http.client.HTTPException, ValueError) as exc:  # ValueError: bad proxy URL
        message = f"Could not reach the Quilt sign-in service: {exc}"
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (ssl.SSLCertVerificationError, ValueError)):
            raise QuiltConnectionError(message) from exc
        raise _RetryableError(message) from exc

    answer = _parse(body)
    if (
        status == 200
        and answer
        and ("AuthenticationResult" in answer or "ChallengeName" in answer)
    ):
        return cast("dict[str, object]", answer)

    error = answer or {}
    code = str(error.get("__type") or "").rsplit("#", 1)[-1]
    detail = error.get("message") or error.get("Message") or ""
    if code in _TRANSIENT_CODES or status == 429 or status >= 500:
        message = f"The Quilt sign-in service is unavailable [{code or status}]: {detail}"
        if code == _QUOTA_CODE:
            raise QuiltConnectionError(message)
        raise _RetryableError(message)
    if not code:  # not Cognito's answer, so it can't have judged the credentials
        raise QuiltConnectionError(
            f"Unexpected answer from the Quilt sign-in service (HTTP {status}); "
            "a proxy or a network sign-in page may have sent it"
        )
    raise QuiltAuthError(f"{failure} [{code}]: {detail}")
