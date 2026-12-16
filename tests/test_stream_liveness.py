"""When the stream counts as connected, and when it must reconnect. Uses a real gRPC server."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import grpc
import grpc.aio

from quilt_hp._proto import quilt_notifier_pb2 as notifier
from quilt_hp.exceptions import QuiltStreamError
from quilt_hp.services import streaming
from quilt_hp.services.streaming import NotifierStream

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import pytest

    Script = Callable[[int], AsyncIterator[notifier.SubscribeResponse]]


def _control(kind: int) -> notifier.SubscribeResponse:
    response = notifier.SubscribeResponse()
    response.event.control_events.add(type=kind, topics=["t"])  # type: ignore[arg-type]
    return response


ANSWER = _control(notifier.CONTROL_EVENT_TYPE_TOPIC_APPENDED)


class _Server(grpc.GenericRpcHandler):  # type: ignore[misc]
    """Runs ``script(n)`` for the n-th stream."""

    def __init__(self, script: Script) -> None:
        self.script = script
        self.calls = 0

    def service(self, handler_call_details: object) -> object:
        async def handler(requests: object, context: object) -> Any:
            self.calls += 1
            async for response in self.script(self.calls):
                yield response

        return grpc.stream_stream_rpc_method_handler(
            handler, response_serializer=notifier.SubscribeResponse.SerializeToString
        )


@contextlib.asynccontextmanager
async def _connected_stream(script: Script, connects: int, **kwargs: Any) -> Any:
    """Run a stream against ``script`` until it has connected ``connects`` times."""
    handler, server = _Server(script), grpc.aio.server()
    server.add_generic_rpc_handlers((handler,))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    reached = asyncio.Event()
    count = 0

    def on_connected() -> None:
        nonlocal count
        count += 1
        if count == connects:
            reached.set()

    errors: list[Exception] = []
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            stream = NotifierStream.create(channel, ["t"], reconnect_delay_s=0.01, **kwargs)
            stream.on_error(errors.append)
            stream.on_connected(on_connected)
            async with stream:
                await asyncio.wait_for(reached.wait(), 5)
                yield stream, handler
        assert errors == []
    finally:
        await server.stop(0)


async def test_reconnects_after_a_close_without_error() -> None:
    async def script(n: int) -> AsyncIterator[notifier.SubscribeResponse]:
        yield ANSWER
        if n == 3:
            await asyncio.sleep(60)

    async with _connected_stream(script, 3) as (stream, handler):
        assert handler.calls == 3
        assert stream.is_connected
    assert stream.stream_state == "stopped"


async def test_repeated_closes_exhaust_the_budget_and_report_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with grpc.aio.insecure_channel("127.0.0.1:1") as channel:
        stream = NotifierStream.create(channel, ["t"], max_reconnects=2, reconnect_delay_s=0.001)
        run = AsyncMock(return_value=None)
        monkeypatch.setattr(stream, "_run_one_stream", run)
        errors: list[Exception] = []
        stream.on_error(errors.append)
        await stream.run_forever()
    assert run.await_count == 3
    assert stream.stream_state == "error"
    assert isinstance(errors[0], QuiltStreamError)


async def test_reconnects_when_the_server_asks() -> None:
    async def script(n: int) -> AsyncIterator[notifier.SubscribeResponse]:
        yield ANSWER
        if n == 1:
            yield _control(notifier.CONTROL_EVENT_TYPE_RECONNECT_REQUEST)
        await asyncio.sleep(60)

    async with _connected_stream(script, 2) as (_, handler):
        assert handler.calls == 2


async def test_reconnects_after_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(streaming, "STREAM_SILENCE_LIMIT_S", 0.2)

    async def script(n: int) -> AsyncIterator[notifier.SubscribeResponse]:
        yield ANSWER
        while n == 2:  # regular traffic, for longer than the limit
            await asyncio.sleep(0.02)
            yield notifier.SubscribeResponse()
        await asyncio.sleep(60)

    async with _connected_stream(script, 2) as (stream, handler):
        await asyncio.sleep(0.5)
        assert stream.is_connected
        assert handler.calls == 2


async def test_not_connected_until_the_server_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(streaming, "RPC_TIMEOUT_S", 0.2)
    states: list[str] = []

    async def script(n: int) -> AsyncIterator[notifier.SubscribeResponse]:
        if n == 1:
            await asyncio.sleep(60)  # accepted, never answered
        states.append(stream_ref[0].stream_state)
        yield ANSWER
        await asyncio.sleep(60)

    stream_ref: list[NotifierStream] = []
    original = NotifierStream.start

    async def start(self: NotifierStream) -> None:
        stream_ref.append(self)
        await original(self)

    monkeypatch.setattr(NotifierStream, "start", start)
    async with _connected_stream(script, 1) as (stream, handler):
        assert handler.calls == 2
        assert states == ["connecting"]
        assert stream.is_connected


async def test_refused_topic_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    async def script(n: int) -> AsyncIterator[notifier.SubscribeResponse]:
        yield _control(notifier.CONTROL_EVENT_TYPE_PERMISSION_DENIED)
        yield ANSWER
        await asyncio.sleep(60)

    async with _connected_stream(script, 1):
        await asyncio.sleep(0.05)
    assert "refused 1 stream topic(s): permission denied" in caplog.text


async def test_server_that_never_answers_exhausts_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even when waiting for the answer takes as long as a healthy connection."""
    monkeypatch.setattr(streaming, "RPC_TIMEOUT_S", 0.1)
    monkeypatch.setattr(streaming, "_HEALTHY_CONNECTION_S", 0.1)

    async def script(n: int) -> AsyncIterator[notifier.SubscribeResponse]:
        await asyncio.sleep(60)
        yield ANSWER

    handler, server = _Server(script), grpc.aio.server()
    server.add_generic_rpc_handlers((handler,))
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    errors: list[Exception] = []
    try:
        async with grpc.aio.insecure_channel(f"127.0.0.1:{port}") as channel:
            stream = NotifierStream.create(
                channel, ["t"], max_reconnects=2, reconnect_delay_s=0.01
            )
            stream.on_error(errors.append)
            await asyncio.wait_for(stream.run_forever(), 5)
    finally:
        await server.stop(0)
    assert stream.stream_state == "error"
    assert isinstance(errors[0], QuiltStreamError)
