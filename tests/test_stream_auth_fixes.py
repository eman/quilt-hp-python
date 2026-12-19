"""Regression tests: debounced diffs, stream token refresh, run_forever/stop, token storage."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import grpc
import grpc.aio
import pytest
from botocore.exceptions import EndpointConnectionError

import quilt_hp.auth as auth
from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp._proto import quilt_notifier_pb2 as notifier
from quilt_hp._proto import quilt_notifier_pb2_grpc as notifier_grpc
from quilt_hp.client import QuiltClient
from quilt_hp.exceptions import QuiltAuthError, QuiltConnectionError, QuiltStreamError
from quilt_hp.models.controller import Controller
from quilt_hp.models.enums import HVACMode
from quilt_hp.models.space import Space
from quilt_hp.models.system import SystemSnapshot
from quilt_hp.services.streaming import NotifierStream, _coalesce
from quilt_hp.tokens import CachedTokens


def _space(**controls: Any) -> hds.Space:
    s = hds.Space()
    s.header.object_id = "s1"
    s.header.system_id = "sys"
    s.relationships.parent_space_id = "root"
    for name, value in controls.items():
        setattr(s.controls, name, value)
    return s


def _event(space: hds.Space) -> notifier.NotifierEvent:
    note = hds.Notification(notification_type=hds.NOTIFICATION_TYPE_UPDATED)
    note.payload.space.CopyFrom(space)
    evt = notifier.NotifierEvent(topic="hds/space/s1")
    evt.payload.value = note.SerializeToString()
    return evt


# ─── Debounce ────────────────────────────────────────────────────────────────


async def test_debounce_merges_sparse_diffs() -> None:
    stream = NotifierStream.create(MagicMock(), [], debounce_s=0.02)
    snapshot = SystemSnapshot.from_proto(
        hds.HomeDatastoreSystem(spaces=[_space(hvac_mode=hds.HVAC_MODE_HEAT)])
    )
    calls: list[object] = []
    stream.on_space_update(lambda s: calls.append(snapshot.apply_space(s)))

    # Real diffs carry whole blocks: a controls change, then a state-only report.
    controls = _space(hvac_mode=hds.HVAC_MODE_COOL, cooling_temperature_setpoint_c=23.0)
    state = _space()
    state.state.ambient_temperature_c = 22.5
    for diff in (controls, state):
        parsed = stream._parse_event(_event(diff))
        assert parsed is not None
        await stream._dispatch_parsed_event(parsed)
    await asyncio.sleep(0.08)

    assert len(calls) == 1
    merged = snapshot.spaces[0].controls
    assert merged.hvac_mode == HVACMode.COOL
    assert merged.cooling_setpoint_c == 23.0
    assert snapshot.spaces[0].state.ambient_temperature_c == 22.5


async def test_debounce_later_field_wins() -> None:
    stream = NotifierStream.create(MagicMock(), [], debounce_s=0.02)
    seen: list[Any] = []
    stream.on_space_update(seen.append)
    for heat in (19.0, 21.0):
        parsed = stream._parse_event(_event(_space(heating_temperature_setpoint_c=heat)))
        assert parsed is not None
        await stream._dispatch_parsed_event(parsed)
    await asyncio.sleep(0.08)
    assert len(seen) == 1
    assert seen[0].controls.heating_setpoint_c == 21.0


# ─── Stream reconnect and token refresh (local gRPC server) ───────────────────


class _Notifier(notifier_grpc.NotifierServiceServicer):
    async def Subscribe(
        self, request_iterator: AsyncIterator[notifier.SubscribeRequest], context: Any
    ) -> AsyncIterator[notifier.SubscribeResponse]:
        async for _request in request_iterator:
            response = notifier.SubscribeResponse()
            response.event.notifier_events.append(_event(_space()))
            yield response


async def _serve() -> tuple[grpc.aio.Server, Any]:
    server = grpc.aio.server()
    notifier_grpc.add_NotifierServiceServicer_to_server(_Notifier(), server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    return server, grpc.aio.insecure_channel(f"127.0.0.1:{port}")


def _rejecting_stream(
    refresh: Callable[[], Awaitable[None]],
) -> tuple[NotifierStream, list[None]]:
    """A stream whose every connection is UNAUTHENTICATED, and the list of connections made.

    Not a local server: for a call it aborts at once, gRPC sometimes reports INTERNAL instead.
    """
    calls: list[None] = []

    async def rejected() -> AsyncIterator[notifier.SubscribeResponse]:
        calls.append(None)
        raise grpc.aio.AioRpcError(
            grpc.StatusCode.UNAUTHENTICATED, grpc.aio.Metadata(), grpc.aio.Metadata(), "rejected"
        )
        yield

    stream = NotifierStream.create(MagicMock(), ["t"], authenticate=refresh, reconnect_delay_s=10)
    stream._stub = MagicMock(Subscribe=lambda *_args, **_kwargs: rejected())
    return stream, calls


def _skip_waits(stream: NotifierStream, *, stop_after: int) -> list[float]:
    """Record the waits before reconnecting instead of sleeping; the last one stops the stream."""
    waits: list[float] = []

    async def wait_for_stop(delay: float) -> bool:
        waits.append(delay)
        return len(waits) == stop_after

    stream._wait_for_stop = wait_for_stop  # type: ignore[method-assign]
    return waits


async def test_repeated_unauthenticated_backs_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("quilt_hp.services.streaming.random.uniform", lambda _low, _high: 1.0)
    refreshes = 0

    async def refresh() -> None:
        nonlocal refreshes
        refreshes += 1

    stream, calls = _rejecting_stream(refresh)
    waits = _skip_waits(stream, stop_after=5)
    await asyncio.wait_for(stream.run_forever(), 30)
    # At once after the first refresh, then backing off: without that it was thousands of
    # connections per second.
    assert waits == [0, 20, 40, 60, 60]
    assert refreshes == len(calls) == 5


async def test_transient_refresh_failure_keeps_stream_retrying() -> None:
    errors: list[BaseException] = []

    async def refresh() -> None:
        raise QuiltConnectionError("sign-in service unreachable")

    stream, calls = _rejecting_stream(refresh)
    stream.on_error(errors.append)
    waits = _skip_waits(stream, stop_after=3)
    await asyncio.wait_for(stream.run_forever(), 30)
    assert errors == []
    assert stream.stream_state != "error"
    assert len(calls) == 3
    assert all(wait > 0 for wait in waits)


async def test_rejected_refresh_stops_stream_with_stream_error() -> None:
    errors: list[BaseException] = []

    async def refresh() -> None:
        raise QuiltAuthError("refresh token revoked")

    stream, calls = _rejecting_stream(refresh)
    stream.on_error(errors.append)
    await asyncio.wait_for(stream.run_forever(), 30)
    assert len(calls) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], QuiltStreamError)
    assert isinstance(errors[0].__cause__, QuiltAuthError)


async def test_run_forever_returns_when_stopped_from_another_task() -> None:
    server, channel = await _serve()
    stream = NotifierStream.create(channel, ["t"])
    task = asyncio.create_task(stream.run_forever())
    try:
        for _ in range(50):
            if stream.stream_state == "connected":
                break
            await asyncio.sleep(0.02)
        assert stream.stream_state == "connected"
        await stream.stop()
        await asyncio.wait_for(task, 2)  # raised CancelledError before the fix
        assert stream.stream_state == "stopped"
    finally:
        task.cancel()
        await channel.close()
        await server.stop(0)


async def test_run_forever_still_cancellable() -> None:
    server, channel = await _serve()
    stream = NotifierStream.create(channel, ["t"])
    task = asyncio.create_task(stream.run_forever())
    try:
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        await channel.close()
        await server.stop(0)


# ─── Token storage and Cognito network faults ─────────────────────────────────


async def test_client_without_store_can_refresh() -> None:
    # An IdToken that has already run out, as it does an hour after login.
    login = AsyncMock(return_value={"IdToken": "a", "RefreshToken": "r", "ExpiresIn": 0})
    refresh = AsyncMock(return_value={"IdToken": "b", "ExpiresIn": 3600})
    with (
        patch.object(auth, "_do_otp_login", login),
        patch.object(auth, "_do_refresh", refresh),
    ):
        client = QuiltClient("user@example.com")
        await client.login(lambda _email: "123456")
        await client.refresh_token()
        await client.close()
    refresh.assert_awaited_once_with("r")


class _Store:
    async def load(self, email: str) -> CachedTokens | None:
        return CachedTokens("old", "refresh", time.time() - 10)

    async def save(self, email: str, tokens: CachedTokens) -> None:
        pass


def _offline_cognito() -> MagicMock:
    cognito = MagicMock()
    cognito.initiate_auth.side_effect = EndpointConnectionError(endpoint_url="https://cognito")
    return cognito


async def test_refresh_network_fault_is_connection_error_and_reported() -> None:
    hooks = MagicMock()
    hooks.on_refresh_start = AsyncMock()
    hooks.on_refresh_failure = AsyncMock()
    otp = MagicMock(return_value="123456")
    with (
        patch.object(auth, "_make_cognito_client", _offline_cognito),
        pytest.raises(QuiltConnectionError, match="sign-in service"),
    ):
        await auth.authenticate("user@example.com", otp, _Store(), refresh_hooks=hooks)
    hooks.on_refresh_failure.assert_awaited_once()
    otp.assert_not_called()  # the refresh token is fine; don't ask for a new code


async def test_login_network_fault_is_connection_error() -> None:
    with (
        patch.object(auth, "_make_cognito_client", _offline_cognito),
        pytest.raises(QuiltConnectionError),
    ):
        await auth.authenticate("user@example.com", lambda _email: "123456")


async def test_debounce_keeps_latest_whole_schedule_day() -> None:
    """Merging would keep the events the newer copy removed."""
    stream = NotifierStream.create(MagicMock(), [], debounce_s=0.02)
    seen: list[Any] = []
    stream.on_schedule_day_update(seen.append)
    first = hds.ScheduleDay()
    first.header.object_id = "d1"
    first.events.add(start_s=3600)
    second = hds.ScheduleDay()
    second.header.object_id = "d1"  # all events removed
    for day in (first, second):
        note = hds.Notification(notification_type=hds.NOTIFICATION_TYPE_UPDATED)
        note.payload.schedule_day.CopyFrom(day)
        evt = notifier.NotifierEvent(topic="hds/schedule_day/d1")
        evt.payload.value = note.SerializeToString()
        parsed = stream._parse_event(evt)
        assert parsed is not None
        await stream._dispatch_parsed_event(parsed)
    await asyncio.sleep(0.08)
    assert len(seen) == 1
    assert seen[0].events == []


def _dated(space: hds.Space, seconds: float) -> hds.Space:
    space.header.updated_ts.FromNanoseconds(int(seconds * 1e9))
    return space


def test_coalesce_keeps_each_blocks_own_date() -> None:
    """A state-only diff must not re-date the controls kept from an earlier diff."""
    controls = _dated(
        _space(hvac_mode=hds.HVAC_MODE_COOL, cooling_temperature_setpoint_c=23.0), 100
    )
    state = _dated(_space(), 200)
    state.state.ambient_temperature_c = 22.5
    merged = _coalesce("space", Space.from_proto(controls), Space.from_proto(state))
    assert merged.controls.hvac_mode == HVACMode.COOL
    assert merged.controls_written_at == Space.from_proto(controls).controls_written_at
    assert merged.state.ambient_temperature_c == 22.5


def test_coalesce_an_older_block_arriving_late_does_not_win() -> None:
    newer = _dated(_space(hvac_mode=hds.HVAC_MODE_COOL), 200)
    older = _dated(_space(hvac_mode=hds.HVAC_MODE_HEAT), 150)
    merged = _coalesce("space", Space.from_proto(newer), Space.from_proto(older))
    assert merged.controls.hvac_mode == HVACMode.COOL


def test_coalesce_block_reset_to_defaults_wins() -> None:
    older = _space()
    older.state.ambient_temperature_c = 21.0
    older.state.updated_ts.FromNanoseconds(1_000_500_000_000)  # 1000.5 s
    newer = _space()
    newer.state.updated_ts.FromSeconds(1001)  # ambient reset to its default, 0
    merged = _coalesce("space", Space.from_proto(older), Space.from_proto(newer))
    assert merged.state.ambient_temperature_c == 0.0
    assert merged.state.updated_at == Space.from_proto(newer).state.updated_at


def test_coalesce_keeps_an_offline_dials_empty_state() -> None:
    older = hds.Controller()
    older.header.object_id = "c1"
    older.state.calculated_ambient_temperature_c = 20.0
    older.state.updated_ts.FromSeconds(1000)
    newer = hds.Controller()
    newer.header.object_id = "c1"
    newer.state.SetInParent()  # an offline Dial: state present but empty
    merged = _coalesce("controller", Controller.from_proto(older), Controller.from_proto(newer))
    assert merged.state_empty


def _ctrl(
    seconds: int, *, ambient: float | None = None, empty_state: bool = False
) -> hds.Controller:
    c = hds.Controller()
    c.header.object_id = "c1"
    c.header.updated_ts.FromSeconds(seconds)
    if ambient is not None:
        c.state.calculated_ambient_temperature_c = ambient
        c.state.updated_ts.FromSeconds(seconds)
    if empty_state:
        c.state.SetInParent()
    return c


def test_offline_dial_stays_offline_when_debounced_with_a_stateless_diff() -> None:
    """Empty state, then a diff without state: combined must clear readings like one by one."""
    offline = Controller.from_proto(_ctrl(200, empty_state=True))
    renamed = _ctrl(201)
    renamed.settings.name = "Dial"
    merged = _coalesce("controller", offline, Controller.from_proto(renamed))
    assert merged.state_empty

    one_by_one = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    one_by_one.controllers = [Controller.from_proto(_ctrl(100, ambient=20.0))]
    combined = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    combined.controllers = list(one_by_one.controllers)

    one_by_one.apply_controller(offline)
    one_by_one.apply_controller(Controller.from_proto(renamed))
    combined.apply_controller(merged)
    for snap in (one_by_one, combined):
        dial = snap.controllers[0]
        assert dial.calibrated_ambient_c is None
        assert dial.state_updated_at is None
        assert dial.state_empty


def test_debounced_qsm_keeps_the_older_updates_blocks() -> None:
    from quilt_hp.models.qsm import QuiltSmartModule

    wifi = hds.QuiltSmartModule()
    wifi.header.object_id = "q1"
    wifi.header.updated_ts.FromSeconds(100)
    wifi.hosted_wifi_state.ssid = "home"
    sensors = hds.QuiltSmartModule()
    sensors.header.object_id = "q1"
    sensors.header.updated_ts.FromSeconds(101)
    sensors.state.als_illuminance_raw = 42
    merged = _coalesce(
        "qsm", QuiltSmartModule.from_proto(wifi), QuiltSmartModule.from_proto(sensors)
    )
    assert merged.hosted_wifi is not None
    assert merged.hosted_wifi.ssid == "home"


def _cognito_error(code: str, status: int) -> MagicMock:
    from botocore.exceptions import ClientError

    cognito = MagicMock()
    cognito.initiate_auth.side_effect = ClientError(
        {
            "Error": {"Code": code, "Message": "nope"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "InitiateAuth",
    )
    return cognito


@pytest.mark.parametrize(
    ("code", "status"),
    [("TooManyRequestsException", 400), ("InternalErrorException", 500), ("Other", 503)],
)
async def test_busy_cognito_is_a_connection_error_not_a_rejection(code: str, status: int) -> None:
    """Throttling and server faults say nothing about the token: the stream should retry."""
    otp = MagicMock(return_value="123456")
    with (
        patch.object(auth, "_make_cognito_client", lambda: _cognito_error(code, status)),
        pytest.raises(QuiltConnectionError, match="unavailable"),
    ):
        await auth.authenticate("user@example.com", otp, _Store())
    otp.assert_not_called()


async def test_rejected_refresh_token_is_still_an_auth_error() -> None:
    with (
        patch.object(
            auth, "_make_cognito_client", lambda: _cognito_error("NotAuthorizedException", 400)
        ),
        pytest.raises(QuiltAuthError, match="NotAuthorizedException"),
    ):
        await auth.authenticate("user@example.com", None, _Store())
