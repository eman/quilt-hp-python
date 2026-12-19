"""Closing, token refresh, duplicate topics and damaged sign-in settings."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpc
import pytest

from quilt_hp import auth, transport
from quilt_hp.cli.store import FileStore
from quilt_hp.client import QuiltClient
from quilt_hp.exceptions import QuiltConnectionError, QuiltError
from quilt_hp.services.streaming import NotifierStream
from quilt_hp.tokens import CachedTokens, MemoryTokenStore, TokenRefreshContext, TokenRefreshReason
from tests.client_harness import connect
from tests.tui_harness import load_snapshot

EMAIL = "user@example.com"


async def test_closed_client_does_not_answer_from_the_cache() -> None:
    client = QuiltClient(EMAIL, snapshot_ttl_s=60)
    client._system_id = "sys"
    connect(client, hds=MagicMock(get_system=AsyncMock(return_value=load_snapshot())))
    assert await client.get_snapshot() is await client.get_snapshot()
    await client.close()
    with pytest.raises(QuiltError, match="not connected"):
        await client.get_snapshot()


# --- late rejections ---


def _rejected(token: str | None) -> TokenRefreshContext:
    return TokenRefreshContext(
        reason=TokenRefreshReason.TRANSPORT_UNAUTHENTICATED,
        source="test",
        rejected_token=token,
    )


async def test_late_rejection_of_a_replaced_token_does_not_refresh_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refresh = AsyncMock(return_value="third")
    monkeypatch.setattr("quilt_hp.client.authenticate", refresh)
    client = QuiltClient(EMAIL)
    client._token = "second"
    await client.refresh_token(_rejected("first"))
    refresh.assert_not_awaited()
    assert client._token == "second"
    # The current token, or an unknown one, is refreshed.
    await client.refresh_token(_rejected("second"))
    assert client._token == "third"
    await client.refresh_token(_rejected(None))
    assert refresh.await_count == 2


@pytest.mark.parametrize(
    ("stored", "lifetime", "expected"),
    [
        ("second", 3600, "second"),
        ("second", -10, "third"),
        # Another client sharing the store has replaced "second".
        ("other", 3600, "other"),
        ("other", -10, "third"),
        ("first", 3600, "second"),  # the rejected one: the store wasn't updated
    ],
)
async def test_a_replacement_that_has_expired_too_is_replaced(
    monkeypatch: pytest.MonkeyPatch, stored: str, lifetime: float, expected: str
) -> None:
    store = MemoryTokenStore()
    await store.save(EMAIL, CachedTokens(stored, "r", time.time() + lifetime))
    refresh = AsyncMock(return_value={"IdToken": "third", "ExpiresIn": 3600})
    monkeypatch.setattr(auth, "_do_refresh", refresh)
    client = QuiltClient(EMAIL, token_store=store)
    client._token = "second"
    # Callers rejected at the same time share one refresh.
    await asyncio.gather(*(client.refresh_token(_rejected("first")) for _ in range(3)))
    assert client._token == expected
    assert refresh.await_count == (expected == "third")


def test_rejected_token_is_not_shown() -> None:
    assert "secret" not in repr(_rejected("secret"))


class _Unauthenticated(grpc.aio.AioRpcError):
    def __init__(self) -> None:
        pass

    def code(self) -> grpc.StatusCode:  # type: ignore[override]
        return grpc.StatusCode.UNAUTHENTICATED


class _Call:
    def __init__(self, fail: bool) -> None:
        self._fail = fail

    async def wait_for_connection(self) -> str:
        if self._fail:
            raise _Unauthenticated
        return "ok"

    def __await__(self) -> Any:
        return self.wait_for_connection().__await__()


@pytest.mark.parametrize("own_metadata", [None, [("Authorization", "first"), ("x", "1")]])
@pytest.mark.parametrize("method", ["intercept_unary_unary", "intercept_unary_stream"])
async def test_interceptor_reports_the_rejected_token_and_retries_with_the_new_one(
    method: str, own_metadata: list[tuple[str, str]] | None
) -> None:
    token = "first"
    contexts: list[TokenRefreshContext] = []

    async def refresh(context: TokenRefreshContext) -> None:
        contexts.append(context)

    sent: list[str | None] = []

    async def continuation(details: grpc.aio.ClientCallDetails, _request: object) -> _Call:
        nonlocal token
        sent.append(transport.sent_token(details.metadata))
        token = "second"  # replaced while the call was under way
        return _Call(fail=len(sent) == 1)

    details = grpc.aio.ClientCallDetails("/m", None, own_metadata, None, None)
    interceptor = transport._AuthInterceptor(lambda: token, refresh)
    await getattr(interceptor, method)(continuation, details, object())
    assert [c.rejected_token for c in contexts] == ["first"]
    assert sent == ["first", "second"]


async def test_stream_reports_the_token_it_was_opened_with() -> None:
    contexts: list[TokenRefreshContext] = []

    async def refresh(context: TokenRefreshContext) -> None:
        contexts.append(context)
        stream._running = False

    stream = NotifierStream.create(
        MagicMock(),
        ["t"],
        metadata_provider=lambda: [("authorization", "first")],
        authenticate=refresh,
        reconnect_delay_s=0,
    )

    async def responses() -> Any:
        raise _Unauthenticated
        yield

    stream._stub = MagicMock(Subscribe=lambda *_a, **_k: responses())
    await stream.run_forever()
    assert [c.rejected_token for c in contexts] == ["first"]
    assert "first" not in repr(stream)


async def _run_stream(client: QuiltClient, accepted: str, **kwargs: Any) -> list[str]:
    """Run a stream until a connection with ``accepted`` is made; the tokens it tried."""
    tried: list[str] = []

    async def responses(token: str) -> Any:
        tried.append(token)
        if token != accepted:
            raise _Unauthenticated
        stream._running = False
        return
        yield

    def subscribe(*_args: Any, metadata: Any) -> Any:
        return responses(str(transport.sent_token(metadata)))

    stream = NotifierStream.create(
        MagicMock(),
        ["t"],
        metadata_provider=lambda: transport.auth_metadata(client),
        authenticate=client.refresh_token,
        reconnect_delay_s=0,
        **kwargs,
    )
    stream._stub = MagicMock(Subscribe=subscribe)
    await asyncio.wait_for(stream.run_forever(), 5)
    return tried


async def test_stream_that_outlived_two_tokens_reconnects_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = MemoryTokenStore()
    await store.save(EMAIL, CachedTokens("second", "r", time.time() - 10))
    client = QuiltClient(EMAIL, token_store=store)
    client._token = "first"

    async def refresh(_refresh_token: str) -> dict[str, Any]:
        return {"IdToken": "third", "ExpiresIn": 3600}

    monkeypatch.setattr(auth, "_do_refresh", refresh)
    real = client.refresh_token

    async def replaced_meanwhile(context: TokenRefreshContext) -> None:
        if client._token == "first":
            client._token = "second"  # by another call, long ago: it has expired since
        await real(context)

    monkeypatch.setattr(client, "refresh_token", replaced_meanwhile)
    assert await _run_stream(client, "third", max_reconnects=1) == ["first", "third"]


async def test_stream_survives_a_briefly_unreadable_aws_config(
    broken_aws: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MemoryTokenStore()
    await store.save(EMAIL, CachedTokens("first", "r", time.time() - 10))
    client = QuiltClient(EMAIL, token_store=store)
    client._token = "first"
    make = auth._make_cognito_client
    attempts = 0

    def repaired_after_one_failure() -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return make()  # raises
        return MagicMock(
            initiate_auth=lambda **_: {
                "AuthenticationResult": {"IdToken": "second", "ExpiresIn": 3600}
            }
        )

    monkeypatch.setattr(auth, "_make_cognito_client", repaired_after_one_failure)
    assert await _run_stream(client, "second") == ["first", "first", "second"]


# --- topics ---


async def test_a_topic_subscribed_twice_is_gone_after_one_unsubscribe() -> None:
    stream = NotifierStream.create(MagicMock(), ["a", "b", "a"])
    await stream.subscribe(["b", "c", "c"])
    assert stream.topics == ("a", "b", "c")
    await stream.unsubscribe(["a", "c"])
    assert stream.topics == ("b",)


# --- damaged settings ---


@pytest.fixture
def aws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "aws-config"
    config.write_text("[default]\n")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "none"))
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    return config


def test_unknown_aws_profile_does_not_stop_signing_in(
    aws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AWS_PROFILE", "no-such-profile")
    client: Any = auth._make_cognito_client()
    assert client.meta.region_name == auth.COGNITO_REGION


@pytest.fixture
def broken_aws(aws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    aws.write_text("not an ini file")


def test_unreadable_aws_config_is_a_quilt_error(broken_aws: None) -> None:
    with pytest.raises(QuiltConnectionError, match="Could not set up the sign-in client"):
        auth._make_cognito_client()


@pytest.mark.parametrize(
    "entry",
    [
        {"id_token": "i", "refresh_token": "r", "expires_at": "tomorrow"},
        {"id_token": "i", "refresh_token": "r", "expires_at": float("nan")},
        {"id_token": "i", "refresh_token": "r", "expires_at": float("inf")},
        {"id_token": "i", "refresh_token": "r", "expires_at": 10**400},
        {"id_token": "i", "refresh_token": "r", "expires_at": True},
        {"id_token": "", "refresh_token": "r", "expires_at": 9999999999},
        {"id_token": None, "refresh_token": "r", "expires_at": 1},
        {"id_token": "i"},
    ],
)
async def test_malformed_token_entry_can_be_replaced_by_logging_in(entry: dict[str, Any]) -> None:
    store = FileStore()
    good = CachedTokens("id", "ref", 5.0)
    await store.save("other@example.com", good)
    path = store._token_path()
    path.write_text(json.dumps(json.loads(path.read_text()) | {EMAIL: entry}))
    assert await store.load(EMAIL) is None
    await store.save(EMAIL, good)
    assert await store.load(EMAIL) == good
    assert await store.load("other@example.com") == good


async def test_expired_entry_keeps_its_refresh_token() -> None:
    store = FileStore()
    for tokens in (CachedTokens("id", "ref", 0), CachedTokens("id", "", 0.0)):
        await store.save(EMAIL, tokens)
        assert await store.load(EMAIL) == tokens


async def test_token_file_that_is_not_utf8_is_moved_aside() -> None:
    store = FileStore()
    path = store._token_path()
    path.write_bytes(b"\xff\xfe\x00bad")
    assert await store.load(EMAIL) is None
    assert store.list_emails() == []
    assert [p.read_bytes() for p in path.parent.glob("*.corrupt-*")] == [b"\xff\xfe\x00bad"]


class _DictStore(dict[str, CachedTokens]):
    """Falsy while empty, as any store with ``__len__``."""

    async def load(self, email: str) -> CachedTokens | None:
        return self.get(email)

    async def save(self, email: str, tokens: CachedTokens) -> None:
        self[email] = tokens


async def test_empty_store_with_a_length_is_still_a_store(monkeypatch: pytest.MonkeyPatch) -> None:
    result = {"IdToken": "id", "RefreshToken": "ref", "ExpiresIn": 3600}
    monkeypatch.setattr(auth, "_do_otp_login", AsyncMock(return_value=result))
    store = _DictStore()
    assert await auth.authenticate(EMAIL, lambda _email: "123456", store) == "id"
    assert store[EMAIL].refresh_token == "ref"
