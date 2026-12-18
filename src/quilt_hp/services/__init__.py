"""Service layer — thin async wrappers around gRPC stubs."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import grpc
import grpc.aio

from quilt_hp.exceptions import (
    QuiltConnectionError,
    QuiltError,
    QuiltNotFoundError,
    QuiltPreconditionError,
)

logger = logging.getLogger(__name__)

_ERRORS_BY_CODE: dict[grpc.StatusCode, type[QuiltError]] = {
    grpc.StatusCode.UNAVAILABLE: QuiltConnectionError,
    grpc.StatusCode.DEADLINE_EXCEEDED: QuiltConnectionError,
    grpc.StatusCode.NOT_FOUND: QuiltNotFoundError,
    grpc.StatusCode.FAILED_PRECONDITION: QuiltPreconditionError,
}


def _translate(operation: str, exc: Exception) -> QuiltError:
    if isinstance(exc, QuiltError):
        return exc
    if isinstance(exc, grpc.aio.AioRpcError):
        error = _ERRORS_BY_CODE.get(exc.code(), QuiltError)
        return error(f"{operation} failed: {exc.details()}")
    logger.debug("Unexpected error in %s: %s", operation, exc)
    return QuiltError(f"{operation} failed: {exc}")


@asynccontextmanager
async def grpc_call(operation: str) -> AsyncIterator[None]:
    """Raise a gRPC error, or any other unexpected one, as the matching ``QuiltError``.

    Usage::

        async with grpc_call("UpdateSpace"):
            result = await stub.UpdateSpace(request)
    """
    try:
        yield
    # Not BaseException: swallowing cancellation would break asyncio.timeout() and task
    # cancellation for the caller.
    except Exception as exc:
        translated = _translate(operation, exc)
        if translated is exc:
            raise
        raise translated from exc
