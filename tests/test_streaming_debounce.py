from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as _ns
from unittest.mock import MagicMock, patch

import pytest
import time_machine

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.models.indoor_unit import IndoorUnit
from quilt_hp.models.system import SystemSnapshot
from quilt_hp.services.streaming import NotifierStream, StreamEvent


def _make_stream(*, debounce_s: float) -> NotifierStream:
    with patch("quilt_hp.services.streaming.notifier_grpc.NotifierServiceStub"):
        return NotifierStream.create(
            MagicMock(),
            ["hds/space/space-1"],
            debounce_s=debounce_s,
        )


def _response() -> object:
    return _ns(event=_ns(control_events=[], notifier_events=[object()]))


@pytest.mark.asyncio
async def test_debounce_zero_dispatches_immediately() -> None:
    stream = _make_stream(debounce_s=0.0)
    seen: list[int] = []
    stream.on_space_update(lambda space: seen.append(space.value))
    stream._parse_event = MagicMock(
        return_value=StreamEvent(topic="topic", space=_ns(id="space-1", value=72))
    )

    async def _iter() -> AsyncIterator[object]:
        yield _response()

    stream._stub = MagicMock(Subscribe=lambda *_args, **_kwargs: _iter())

    await stream._run_one_stream()

    assert seen == [72]


@pytest.mark.asyncio
async def test_debounce_coalesces_rapid_events() -> None:
    stream = _make_stream(debounce_s=0.05)
    seen: list[int] = []
    stream.on_space_update(lambda space: seen.append(space.value))
    stream._parse_event = MagicMock(
        side_effect=[
            StreamEvent(topic="topic", space=_ns(id="space-1", value=70)),
            StreamEvent(topic="topic", space=_ns(id="space-1", value=71)),
            StreamEvent(topic="topic", space=_ns(id="space-1", value=72)),
        ]
    )

    async def _iter() -> AsyncIterator[object]:
        yield _response()
        yield _response()
        yield _response()

    stream._stub = MagicMock(Subscribe=lambda *_args, **_kwargs: _iter())

    await stream._run_one_stream()
    assert seen == []

    await asyncio.sleep(0.07)

    assert seen == [72]


@pytest.mark.asyncio
async def test_debounce_dispatches_final_value_after_quiet_period() -> None:
    stream = _make_stream(debounce_s=0.05)
    seen: list[int] = []
    stream.on_space_update(lambda space: seen.append(space.value))
    stream._parse_event = MagicMock(
        side_effect=[
            StreamEvent(topic="topic", space=_ns(id="space-1", value=68)),
            StreamEvent(topic="topic", space=_ns(id="space-1", value=69)),
        ]
    )

    async def _iter() -> AsyncIterator[object]:
        yield _response()
        await asyncio.sleep(0.03)
        yield _response()

    stream._stub = MagicMock(Subscribe=lambda *_args, **_kwargs: _iter())

    await stream._run_one_stream()
    assert seen == []

    await asyncio.sleep(0.03)
    assert seen == []

    await asyncio.sleep(0.04)
    assert seen == [69]


@pytest.mark.parametrize(
    ("first_ahead_s", "second_ahead_s", "expected"),
    [
        (3604, 3600, 1),  # both an hour fast, the older one late
        (3600, 3604, 2),
        (86400, 0, 2),  # the clock was corrected in between
    ],
)
async def test_debounced_reports_from_a_fast_clock_are_ordered(
    first_ahead_s: int, second_ahead_s: int, expected: int
) -> None:
    def report(ambient: int, at: datetime) -> hds.IndoorUnit:
        idu = hds.IndoorUnit(header=hds.EntityMetadata(object_id="idu-1"))
        idu.state.ambient_temperature_c = ambient
        idu.state.updated_ts.FromDatetime(at)
        return idu

    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    stream = _make_stream(debounce_s=0.02)
    seen: list[float | None] = []
    stream.on_indoor_unit_update(lambda idu: seen.append(idu.state.ambient_temperature_c))
    with time_machine.travel(start, tick=False) as clock:
        first = IndoorUnit.from_proto(report(1, start + timedelta(seconds=first_ahead_s)))
        await stream._dispatch_update("indoor_unit", first)
        clock.move_to(start + timedelta(seconds=2))
        at = start + timedelta(seconds=1 + second_ahead_s)
        await stream._dispatch_update("indoor_unit", IndoorUnit.from_proto(report(2, at)))
        await asyncio.sleep(0.05)
    assert seen == [expected]


@pytest.mark.parametrize("ahead", [timedelta(days=1), timedelta(milliseconds=100)])
async def test_a_debounced_update_keeps_its_arrival_time_in_the_snapshot(ahead: timedelta) -> None:
    """A self-test dated in the future, then the correctly dated end of it."""
    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    testing = hds.IndoorUnit(header=hds.EntityMetadata(object_id="idu-1"))
    testing.test_state.test_mode = hds.INDOOR_UNIT_TEST_MODE_HEALTH_CHECK
    testing.test_state.updated_ts.FromDatetime(start + ahead)
    ended = hds.IndoorUnit(header=hds.EntityMetadata(object_id="idu-1"))
    ended.state.test_mode = hds.INDOOR_UNIT_TEST_MODE_INACTIVE
    ended.state.updated_ts.FromDatetime(start + timedelta(milliseconds=50))

    snapshot = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    stream = _make_stream(debounce_s=0.02)
    stream.on_indoor_unit_update(snapshot.apply_indoor_unit)
    with time_machine.travel(start, tick=False) as clock:
        await stream._dispatch_update("indoor_unit", IndoorUnit.from_proto(testing))
        clock.move_to(start + timedelta(milliseconds=50))
        await stream._dispatch_update("indoor_unit", IndoorUnit.from_proto(ended))
        clock.move_to(start + timedelta(milliseconds=160))
        await asyncio.sleep(0.05)
        assert snapshot.indoor_units[0].test_state_received_at == start
        assert not snapshot.indoor_units[0].is_under_test


async def test_a_single_debounced_update_keeps_its_arrival_time() -> None:
    start = datetime(2026, 12, 1, 12, tzinfo=UTC)
    report = hds.IndoorUnit(header=hds.EntityMetadata(object_id="idu-1"))
    report.state.updated_ts.FromDatetime(start + timedelta(days=1))
    snapshot = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    stream = _make_stream(debounce_s=0.02)
    stream.on_indoor_unit_update(snapshot.apply_indoor_unit)
    with time_machine.travel(start, tick=False) as clock:
        await stream._dispatch_update("indoor_unit", IndoorUnit.from_proto(report))
        clock.move_to(start + timedelta(seconds=5))
        await asyncio.sleep(0.05)
    assert snapshot.indoor_units[0].state_received_at == start
