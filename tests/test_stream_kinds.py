"""Every kind of object the stream sends is decoded, delivered and merged under its own name."""

from __future__ import annotations

from dataclasses import fields
from typing import Any
from unittest.mock import MagicMock

import pytest

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp._proto import quilt_notifier_pb2 as notifier
from quilt_hp.cli.tui import QuiltApp
from quilt_hp.models.system import _SNAPSHOT_LISTS, SystemSnapshot
from quilt_hp.services.streaming import (
    _KIND_BY_DIFF_FIELD,
    _MODELS,
    NotifierStream,
    StreamEvent,
    _coalesce,
    _hold,
)

REGISTER = {
    kind: "on_software_update_info" if kind == "software_update_info" else f"on_{kind}_update"
    for kind in _MODELS
}


def _event(kind: str, notification_type: int) -> notifier.NotifierEvent:
    diff_field = {v: k for k, v in _KIND_BY_DIFF_FIELD.items()}.get(kind, kind)
    note = hds.Notification(notification_type=notification_type)  # type: ignore[arg-type]
    getattr(note.payload, diff_field).header.object_id = "x1"
    evt = notifier.NotifierEvent(topic=f"hds/{kind}/x1")
    evt.payload.value = note.SerializeToString()
    return evt


def test_tables_name_the_same_kinds() -> None:
    assert _MODELS.keys() == _SNAPSHOT_LISTS.keys()
    assert _MODELS.keys() <= {f.name for f in fields(StreamEvent)}


@pytest.mark.parametrize("debounce_s", [0.0, 0.01])
@pytest.mark.parametrize("kind", _MODELS)
async def test_each_kind_reaches_only_its_own_callback(kind: str, debounce_s: float) -> None:
    stream = NotifierStream.create(MagicMock(), [], debounce_s=debounce_s)
    got: list[tuple[str, Any]] = []
    for other, register in REGISTER.items():
        getattr(stream, register)(lambda entity, other=other: got.append((other, entity)))
    stream.on_delete(lambda *deleted: got.append(("deleted", deleted)))

    parsed = stream._parse_event(_event(kind, hds.NOTIFICATION_TYPE_UPDATED))
    assert parsed is not None
    await stream._dispatch_parsed_event(parsed)
    for pending in list(stream._pending_dispatches.values()):
        await pending.task
    [(name, entity)] = got
    assert name == kind
    assert type(entity) is _MODELS[kind]
    assert type(_coalesce(kind, _hold(kind, entity), entity)) is _MODELS[kind]
    snapshot = SystemSnapshot.from_proto(hds.HomeDatastoreSystem())
    assert getattr(snapshot, f"apply_{kind}")(entity).id == "x1"
    assert [item.id for item in getattr(snapshot, _SNAPSHOT_LISTS[kind])] == ["x1"]

    got.clear()
    parsed = stream._parse_event(_event(kind, hds.NOTIFICATION_TYPE_DELETED))
    assert parsed is not None
    await stream._dispatch_parsed_event(parsed)
    assert got == [("deleted", (kind, "x1"))]


async def test_tui_listens_to_every_kind() -> None:
    stream = NotifierStream.create(MagicMock(), [])
    stream.run_forever = lambda: _return()  # type: ignore[method-assign]
    app = MagicMock()
    app._client.stream.return_value = stream
    await QuiltApp._start_stream.__wrapped__(app, MagicMock())  # type: ignore[attr-defined]
    for kind, callbacks in stream._update_callbacks.items():
        [callback] = callbacks
        callback("entity")
        app._dispatch_update.assert_called_with(kind, "entity")


async def _return() -> None:
    return None
