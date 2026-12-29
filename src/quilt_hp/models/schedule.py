"""Schedule models — week programs, day programs, schedule events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from quilt_hp.const import EMPTY_COMFORT_SETTING_ID_SENTINEL, UNKNOWN_SCHEDULE_SORT_ORDER_SENTINEL
from quilt_hp.models._helpers import (
    enum_or,
    header_updated_at,
    latest_updated_at,
    present_submsg,
    unknown_value,
)
from quilt_hp.models.enums import HVACMode

_WEEKDAY_NAMES = {
    0: "?",
    1: "Mon",
    2: "Tue",
    3: "Wed",
    4: "Thu",
    5: "Fri",
    6: "Sat",
    7: "Sun",
}


@dataclass(slots=True)
class ScheduleEvent:
    """A single time event within a schedule day."""

    start_s: int  # seconds from midnight
    comfort_setting_id: str
    hvac_mode: HVACMode
    heating_setpoint_c: float
    cooling_setpoint_c: float
    precondition: bool
    unknown_hvac_mode: int = 0  # wire value of hvac_mode if not known here, else 0
    # Wire values, kept so that writing an event back doesn't reset them.
    fan_speed_mode_raw: int = 0
    fan_speed_percent_raw: float = 0.0
    louver_mode_raw: int = 0
    louver_fixed_position: float = 0.0
    schedule_execution_raw: int = 0

    @property
    def start_time(self) -> str:
        """Format start_s as HH:MM."""
        return f"{self.start_s // 3600:02d}:{(self.start_s % 3600) // 60:02d}"

    @property
    def has_linked_comfort_setting(self) -> bool:
        """True when this event references a comfort setting by ID."""
        return self.comfort_setting_id != EMPTY_COMFORT_SETTING_ID_SENTINEL

    @property
    def comfort_setting_id_or_none(self) -> str | None:
        """Comfort-setting ID, or None when event uses explicit setpoints."""
        return self.comfort_setting_id if self.has_linked_comfort_setting else None


@dataclass(slots=True)
class ScheduleDay:
    """A named day program with time events."""

    id: str
    name: str
    space_id: str
    events: list[ScheduleEvent]
    updated_at: datetime | None = None
    changed_at: datetime | None = None
    """The latest date on the program's name or events: when it was last changed."""

    @classmethod
    def from_proto(cls, proto: object) -> ScheduleDay:
        """Construct from a protobuf ScheduleDay message."""
        events = [
            ScheduleEvent(
                start_s=ev.start_s,
                comfort_setting_id=ev.comfort_setting_id,
                hvac_mode=enum_or(HVACMode, ev.hvac_mode, HVACMode.UNSPECIFIED),
                heating_setpoint_c=ev.heating_temperature_setpoint_c,
                cooling_setpoint_c=ev.cooling_temperature_setpoint_c,
                precondition=ev.precondition,
                unknown_hvac_mode=unknown_value(HVACMode, ev.hvac_mode),
                fan_speed_mode_raw=getattr(ev, "fan_speed_mode", 0),
                fan_speed_percent_raw=getattr(ev, "fan_speed_percent", 0.0),
                louver_mode_raw=getattr(ev, "louver_mode", 0),
                louver_fixed_position=getattr(ev, "louver_fixed_position", 0.0),
                schedule_execution_raw=getattr(ev, "schedule_execution", 0),
            )
            for ev in sorted(proto.events, key=lambda e: e.start_s)  # type: ignore[attr-defined]
        ]
        return cls(
            id=proto.header.object_id,  # type: ignore[attr-defined]
            name=proto.attributes.name,  # type: ignore[attr-defined]
            space_id=proto.relationships.space_id,  # type: ignore[attr-defined]
            events=events,
            updated_at=header_updated_at(proto),
            changed_at=latest_updated_at(
                present_submsg(proto, "attributes"),
                *proto.events,  # type: ignore[attr-defined]
                *getattr(proto, "led_events", ()),
            ),
        )


@dataclass(slots=True)
class ScheduleWeekDay:
    """A single weekday→day-program mapping."""

    weekday: int
    day_id: str

    @property
    def weekday_name(self) -> str:
        return _WEEKDAY_NAMES.get(self.weekday, str(self.weekday))

    @property
    def weekday_sort_order(self) -> int:
        """Sort key; unknown weekday values map to a tail sentinel."""
        return (
            self.weekday
            if self.weekday in _WEEKDAY_NAMES and self.weekday != 0
            else (UNKNOWN_SCHEDULE_SORT_ORDER_SENTINEL)
        )


@dataclass(slots=True)
class ScheduleWeek:
    """A weekly schedule for a space, mapping weekdays to day programs."""

    id: str
    space_id: str
    days: list[ScheduleWeekDay]
    updated_at: datetime | None = None
    changed_at: datetime | None = None
    """The latest date on any of ``days``: when the week was last changed."""

    @classmethod
    def from_proto(cls, proto: object) -> ScheduleWeek:
        """Construct from a protobuf ScheduleWeek message."""
        days = [
            ScheduleWeekDay(weekday=wd.weekday, day_id=wd.day_id)
            for wd in sorted(proto.days, key=lambda x: x.weekday)  # type: ignore[attr-defined]
        ]
        return cls(
            id=proto.header.object_id,  # type: ignore[attr-defined]
            space_id=proto.relationships.space_id,  # type: ignore[attr-defined]
            days=days,
            updated_at=header_updated_at(proto),
            changed_at=latest_updated_at(*proto.days),  # type: ignore[attr-defined]
        )
