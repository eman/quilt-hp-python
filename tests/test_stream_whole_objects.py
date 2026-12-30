"""Comfort presets, schedule days/weeks and locations arrive on the stream (verified live,
2026-12) and are merged into the snapshot whole."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

from google.protobuf.timestamp_pb2 import Timestamp

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp._proto import quilt_notifier_pb2 as notifier
from quilt_hp.cli import output, payloads, reports
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.enums import ComfortSettingType, HVACMode
from quilt_hp.models.schedule import ScheduleDay, ScheduleEvent
from quilt_hp.models.system import Location, SystemSnapshot
from quilt_hp.services.streaming import NotifierStream


def _ts(seconds: int) -> Timestamp:
    ts = Timestamp()
    ts.FromSeconds(seconds)
    return ts


def _preset(
    heat: float, at: int, kind: int = hds.COMFORT_SETTING_TYPE_ACTIVE
) -> hds.ComfortSetting:
    cs = hds.ComfortSetting()
    cs.header.object_id = "cs1"
    cs.header.system_id = "sys"
    cs.header.updated_ts.CopyFrom(_ts(at))
    cs.relationships.space_id = "s1"
    cs.attributes.type = kind  # type: ignore[assignment]
    cs.attributes.hvac_mode = hds.HVAC_MODE_HEAT
    cs.attributes.heating_temperature_setpoint_c = heat
    cs.attributes.cooling_temperature_setpoint_c = 24.0
    cs.attributes.updated_ts.FromSeconds(at)
    return cs


def _location(paused: bool, at: int, tz: str = "America/Los_Angeles") -> hds.Location:
    loc = hds.Location()
    loc.header.object_id = "loc1"
    loc.header.system_id = "sys"
    loc.header.updated_ts.CopyFrom(_ts(at))
    loc.attributes.tz_identifier = tz
    loc.controls.schedule_execution = (
        hds.SCHEDULE_EXECUTION_PAUSED if paused else hds.SCHEDULE_EXECUTION_RUNNING
    )
    loc.attributes.updated_ts.FromSeconds(at)
    loc.controls.updated_ts.FromSeconds(at)
    return loc


def _space() -> hds.Space:
    s = hds.Space()
    s.header.object_id = "s1"
    s.header.system_id = "sys"
    s.relationships.parent_space_id = "root"
    s.settings.name = "Room"
    s.controls.hvac_mode = hds.HVAC_MODE_HEAT
    s.controls.comfort_setting_id_string = "cs1"
    return s


def _system() -> SystemSnapshot:
    day = hds.ScheduleDay()
    day.header.object_id = "d1"
    day.relationships.space_id = "s1"
    week = hds.ScheduleWeek()
    week.header.object_id = "w1"
    week.relationships.space_id = "s1"
    return SystemSnapshot.from_proto(
        hds.HomeDatastoreSystem(
            spaces=[_space()],
            comfort_settings=[_preset(20.0, 1000)],
            schedule_days=[day],
            schedule_weeks=[week],
            locations=[_location(False, 1000)],
        )
    )


def _event(topic: str, field: str, message: Any, kind: int = 1) -> notifier.NotifierEvent:
    note = hds.Notification(notification_type=kind)  # type: ignore[arg-type]
    getattr(note.payload, field).CopyFrom(message)
    evt = notifier.NotifierEvent(topic=topic)
    evt.payload.value = note.SerializeToString()
    return evt


def test_stream_topics_include_presets_schedules_and_locations() -> None:
    topics = _system().stream_topics()
    for topic in (
        "hds/comfort_setting/cs1",
        "hds/schedule_day/d1",
        "hds/schedule_week/w1",
        "hds/location/loc1",
    ):
        assert topic in topics


async def test_stream_decodes_and_dispatches_whole_objects() -> None:
    stream = NotifierStream.create(MagicMock(), [])
    seen: list[tuple[str, Any]] = []
    stream.on_comfort_setting_update(lambda x: seen.append(("cs", x)))
    stream.on_schedule_day_update(lambda x: seen.append(("day", x)))
    stream.on_schedule_week_update(lambda x: seen.append(("week", x)))
    stream.on_location_update(lambda x: seen.append(("loc", x)))
    day = hds.ScheduleDay()
    day.header.object_id = "d1"
    day.attributes.name = "Weekdays"
    week = hds.ScheduleWeek()
    week.header.object_id = "w1"
    for evt in (
        _event("hds/comfort_setting/cs1", "comfort_setting", _preset(21.0, 2000)),
        _event("hds/schedule_day/d1", "schedule_day", day),
        _event("hds/schedule_week/w1", "schedule_week", week),
        _event("hds/location/loc1", "location", _location(True, 2000)),
    ):
        parsed = stream._parse_event(evt)
        assert parsed is not None and parsed.raw_bytes is None
        await stream._dispatch_parsed_event(parsed)
    kinds = [k for k, _ in seen]
    assert kinds == ["cs", "day", "week", "loc"]
    assert isinstance(seen[0][1], ComfortSetting) and seen[0][1].heating_setpoint_c == 21.0
    assert isinstance(seen[1][1], ScheduleDay) and seen[1][1].name == "Weekdays"
    assert isinstance(seen[3][1], Location) and seen[3][1].schedule_paused


async def test_deleted_schedule_day_reaches_on_delete() -> None:
    stream = NotifierStream.create(MagicMock(), [])
    snap = _system()
    stream.on_delete(snap.remove)
    day = hds.ScheduleDay()
    day.header.object_id = "d1"
    parsed = stream._parse_event(
        _event("hds/schedule_day/d1", "schedule_day", day, hds.NOTIFICATION_TYPE_DELETED)
    )
    assert parsed is not None
    await stream._dispatch_parsed_event(parsed)
    assert snap.schedule_days == []


def test_apply_comfort_setting_replaces_and_reenriches_rooms() -> None:
    snap = _system()
    assert snap.spaces[0].active_comfort_setting_type == ComfortSettingType.ACTIVE
    updated = ComfortSetting.from_proto(_preset(21.5, 2000, hds.COMFORT_SETTING_TYPE_AWAY))
    assert snap.apply_comfort_setting(updated) is updated
    assert snap.comfort_settings[0].heating_setpoint_c == 21.5
    assert snap.spaces[0].active_comfort_setting_type == ComfortSettingType.AWAY


def test_last_update_to_arrive_wins_whatever_its_date() -> None:
    snap = _system()
    old = ComfortSetting.from_proto(_preset(18.0, 500))
    snap.apply_comfort_setting(old)
    assert snap.comfort_settings[0].heating_setpoint_c == 18.0
    old_loc = Location.from_proto(_location(True, 500))
    snap.apply_location(old_loc)
    assert snap.locations[0].schedule_paused is True


def test_apply_location_updates_pause_and_timezone() -> None:
    snap = _system()
    snap.apply_location(Location.from_proto(_location(True, 2000, "Europe/Helsinki")))
    assert snap.primary_location is not None and snap.primary_location.schedule_paused
    assert snap.timezone == "Europe/Helsinki"


def test_removed_object_is_not_re_added() -> None:
    snap = _system()
    snap.remove("comfort_setting", "cs1")
    snap.apply_comfort_setting(ComfortSetting.from_proto(_preset(22.0, 3000)))
    assert snap.comfort_settings == []


# ─── CLI display of missing and custom values ────────────────────────────────


def _custom_event(mode: HVACMode, heat: float = 16.7, cool: float = 24.0) -> ScheduleEvent:
    return ScheduleEvent(
        start_s=23 * 3600,
        comfort_setting_id="",
        hvac_mode=mode,
        heating_setpoint_c=heat,
        cooling_setpoint_c=cool,
        precondition=False,
    )


def test_custom_schedule_event_label() -> None:
    """A custom event (no preset) used to show as "Unknown"."""
    assert reports._event_label(_custom_event(HVACMode.HEAT)) == "Heat 16.7°C"
    assert reports._event_label(_custom_event(HVACMode.COOL)) == "Cool 24.0°C"
    assert reports._event_label(_custom_event(HVACMode.AUTO)) == "Auto 16.7°C–24.0°C"
    assert reports._event_label(_custom_event(HVACMode.STANDBY)) == "Off"


def test_missing_values_print_as_na() -> None:
    assert output.fmt_hz(None) == "n/a"
    assert output.fmt_hz(42.04) == "42.0Hz"
    never = MagicMock()
    never.state.updated_at = None
    assert payloads._reported(never, 0.0) is None
    reporting = MagicMock()
    reporting.state.updated_at = datetime.now(UTC)
    assert payloads._reported(reporting, 20.0) == 20.0


async def test_tui_follows_topics_of_a_newly_adopted_snapshot() -> None:
    """A schedule day created after the stream started must be subscribed on refresh."""
    from types import SimpleNamespace

    from quilt_hp.cli.tui.app import QuiltApp

    snap = _system()
    stream = NotifierStream.create(MagicMock(), [t for t in snap.stream_topics() if "d1" not in t])
    stream.subscribe = MagicMock(return_value="subscribe-coro")  # type: ignore[method-assign]
    app = SimpleNamespace(_stream=stream, run_worker=MagicMock())
    QuiltApp._follow_new_topics(app, snap)  # type: ignore[arg-type]
    stream.subscribe.assert_called_once_with(["hds/schedule_day/d1"])
    app.run_worker.assert_called_once()

    app.run_worker.reset_mock()
    stream._topics.append("hds/schedule_day/d1")
    QuiltApp._follow_new_topics(app, snap)  # type: ignore[arg-type]
    app.run_worker.assert_not_called()


def test_removing_a_preset_clears_the_rooms_preset_type() -> None:
    snap = _system()
    assert snap.spaces[0].active_comfort_setting_type == ComfortSettingType.ACTIVE
    assert snap.remove("comfort_setting", "cs1")
    assert snap.spaces[0].active_comfort_setting_type is None
