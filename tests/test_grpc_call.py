from __future__ import annotations

import asyncio

import grpc
import pytest

from quilt_hp.exceptions import (
    QuiltConnectionError,
    QuiltError,
    QuiltNotFoundError,
    QuiltPreconditionError,
)
from quilt_hp.services import grpc_call


class _FakeRpcError(grpc.aio.AioRpcError):
    def __init__(self, code: grpc.StatusCode, details: str = "") -> None:
        self._code = code
        self._details = details

    def code(self) -> grpc.StatusCode:  # type: ignore[override]
        return self._code

    def details(self) -> str:  # type: ignore[override]
        return self._details


@pytest.mark.asyncio
async def test_grpc_call_translates_transient_errors() -> None:
    with pytest.raises(QuiltConnectionError, match="ListSystems failed: down"):
        async with grpc_call("ListSystems"):
            raise _FakeRpcError(grpc.StatusCode.UNAVAILABLE, "down")


@pytest.mark.parametrize(
    ("code", "error"),
    [
        (grpc.StatusCode.DEADLINE_EXCEEDED, QuiltConnectionError),
        (grpc.StatusCode.NOT_FOUND, QuiltNotFoundError),
        (grpc.StatusCode.FAILED_PRECONDITION, QuiltPreconditionError),
        (grpc.StatusCode.UNKNOWN, QuiltError),
    ],
)
async def test_grpc_call_raises_the_error_for_the_status(
    code: grpc.StatusCode, error: type[QuiltError]
) -> None:
    with pytest.raises(QuiltError, match="UpdateSpace failed: boom") as caught:
        async with grpc_call("UpdateSpace"):
            raise _FakeRpcError(code, "boom")
    assert type(caught.value) is error
    assert isinstance(caught.value.__cause__, _FakeRpcError)


async def test_grpc_call_lets_cancellation_through() -> None:
    with pytest.raises(asyncio.CancelledError):
        async with grpc_call("UpdateSpace"):
            raise asyncio.CancelledError


async def test_grpc_call_preserves_existing_quilt_errors() -> None:
    original = QuiltError("already wrapped")
    with pytest.raises(QuiltError) as caught:
        async with grpc_call("UpdateSpace"):
            raise original
    assert caught.value is original
