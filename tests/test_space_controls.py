"""The rules for a room's setpoints and preset, checked across every mode change."""

from __future__ import annotations

import itertools
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.cli.tui.controls import current_setpoint
from quilt_hp.models.comfort import ComfortSetting
from quilt_hp.models.enums import HVACMode
from quilt_hp.models.space import Space, SpaceControls
from quilt_hp.services.actions import build_temperatures
from quilt_hp.services.hds import HomeDatastoreService
from quilt_hp.services.space_controls import (
    needs_presets,
    plan_preset_setpoints,
    plan_space_controls,
)

MODES = [m for m in HVACMode if m is not HVACMode.UNSPECIFIED]
ON = [HVACMode.HEAT, HVACMode.COOL, HVACMode.AUTO]


def _stored(controls: hds.SpaceControls) -> SpaceControls:
    return Space.from_proto(hds.Space(controls=controls)).controls


def _controls(mode: HVACMode, heat: float, cool: float, preset: str = "") -> SpaceControls:
    return _stored(
        hds.SpaceControls(
            hvac_mode=mode.value,  # type: ignore[arg-type]
            heating_temperature_setpoint_c=heat,
            cooling_temperature_setpoint_c=cool,
            comfort_setting_id_string=preset,
        )
    )


def _active(heat: float = 18.0, cool: float = 24.0) -> ComfortSetting:
    return ComfortSetting.from_proto(
        hds.ComfortSetting(
            header=hds.EntityMetadata(object_id="cs-active"),
            attributes=hds.ComfortSettingAttributes(
                type=hds.COMFORT_SETTING_TYPE_ACTIVE,
                hvac_mode=hds.HVAC_MODE_HEAT,
                heating_temperature_setpoint_c=heat,
                cooling_temperature_setpoint_c=cool,
            ),
        )
    )


def _pair(c: hds.SpaceControls) -> tuple[float, float]:
    return c.heating_temperature_setpoint_c, c.cooling_temperature_setpoint_c


@pytest.mark.parametrize("path", itertools.product(MODES, repeat=3))
@pytest.mark.parametrize("start", [(8.0, 40.0), (21.0, 40.0), (8.0, 23.0), (0.0, 0.0)])
def test_no_sequence_of_modes_targets_a_placeholder(
    path: tuple[HVACMode, ...], start: tuple[float, float]
) -> None:
    controls = _controls(HVACMode.STANDBY, *start)
    for mode in path:
        planned = plan_space_controls(controls, mode=mode, presets=[_active()])
        if mode in ON:
            heat, cool = _pair(planned)
            assert 18 <= heat <= 24
            assert 18 <= cool <= 26
            assert planned.temperature_setpoint_c == (heat if mode is HVACMode.HEAT else cool)
        controls = _stored(planned)


@pytest.mark.parametrize(
    ("heat", "cool", "expected"),
    [(21.0, 40.0, (21.0, 24.0)), (8.0, 23.0, (18.0, 23.0)), (8.0, 40.0, (18.0, 24.0))],
)
def test_setpoint_changed_while_off_is_kept_and_the_other_replaced(
    heat: float, cool: float, expected: tuple[float, float]
) -> None:
    controls = _controls(HVACMode.STANDBY, heat, cool)
    planned = plan_space_controls(controls, mode=HVACMode.COOL, active_preset=_active())
    assert _pair(planned) == expected


@pytest.mark.parametrize("stored", [(8.0, 40.0), (0.0, 0.0)])
def test_unusable_preset_setpoints_fall_back_to_the_defaults(stored: tuple[float, float]) -> None:
    controls = _controls(HVACMode.DRY, 0.0, 0.0)
    planned = plan_space_controls(controls, mode=HVACMode.COOL, active_preset=_active(*stored))
    assert _pair(planned) == (20.0, 26.0)


@pytest.mark.parametrize("stored", [HVACMode.COOL, HVACMode.HEAT, HVACMode.AUTO])
def test_a_running_room_left_with_8_degrees_gets_a_real_setpoint(stored: HVACMode) -> None:
    controls = _controls(stored, 8.0, 25.0)
    assert needs_presets(controls, None)
    for change in ({"cool_setpoint_c": 25.0}, {"mode": HVACMode.HEAT}, {"mode": HVACMode.AUTO}):
        planned = plan_space_controls(controls, active_preset=_active(), **change)  # type: ignore[arg-type]
        assert _pair(planned) == (18.0, 25.0)
    assert _pair(plan_space_controls(controls, mode=HVACMode.HEAT)) == (20.0, 25.0)
    assert current_setpoint(controls, "heat") == 20.0


def test_given_8_degrees_is_sent_when_turning_on() -> None:
    controls = _controls(HVACMode.STANDBY, 8.0, 40.0)
    planned = plan_space_controls(controls, mode=HVACMode.HEAT, heat_setpoint_c=8.0)
    assert planned.temperature_setpoint_c == 8.0


def test_a_room_that_stays_off_keeps_its_placeholders() -> None:
    controls = _controls(HVACMode.STANDBY, 8.0, 40.0)
    assert _pair(plan_space_controls(controls, heat_setpoint_c=21.0)) == (21.0, 40.0)


def test_turning_on_leaves_an_unlisted_off_preset_after_a_setpoint_change() -> None:
    controls = _controls(HVACMode.STANDBY, 21.0, 40.0, "cs-unlisted")
    assert plan_space_controls(controls, mode=HVACMode.HEAT).comfort_setting_id_string == ""


@pytest.mark.parametrize(
    ("controls", "mode", "expected"),
    [
        (_controls(HVACMode.HEAT, 20.0, 24.0), None, False),
        (_controls(HVACMode.HEAT, 20.0, 40.0), None, True),
        (_controls(HVACMode.HEAT, 20.0, 24.0), HVACMode.COOL, True),
        (_controls(HVACMode.HEAT, 20.0, 24.0), HVACMode.STANDBY, False),
        (_controls(HVACMode.STANDBY, 8.0, 40.0), None, False),
        (_controls(HVACMode.DRY, 0.0, 0.0), None, False),
    ],
)
def test_needs_presets(controls: SpaceControls, mode: HVACMode | None, expected: bool) -> None:
    assert needs_presets(controls, mode) is expected


def test_tui_changes_an_off_rooms_setpoints_from_the_defaults() -> None:
    off = _controls(HVACMode.STANDBY, 8.0, 40.0)
    assert (current_setpoint(off, "heat"), current_setpoint(off, "cool")) == (20.0, 26.0)
    on = _controls(HVACMode.AUTO, 19.0, 25.0)
    assert (current_setpoint(on, "heat"), current_setpoint(on, "cool")) == (19.0, 25.0)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), 0.1, -50.0, 70.0])
@pytest.mark.parametrize("which", ["heat_setpoint_c", "cool_setpoint_c"])
async def test_impossible_setpoints_are_refused(which: str, bad: float) -> None:
    controls = _controls(HVACMode.AUTO, 20.0, 24.0)
    with pytest.raises(ValueError, match=f"{which} must be between 8 and 40"):
        plan_space_controls(controls, **{which: bad})  # type: ignore[arg-type]
    service = HomeDatastoreService.__new__(HomeDatastoreService)  # no stub: nothing is sent
    with pytest.raises(ValueError, match=which):
        await service.update_comfort_setting(_active(), **{which: bad})  # type: ignore[arg-type]
    heat, cool = (bad, None) if which == "heat_setpoint_c" else (None, bad)
    with pytest.raises(ValueError, match="must be between 8 and 40"):
        build_temperatures([], heat, cool)


def test_auto_gap_cannot_push_cooling_out_of_range() -> None:
    controls = _controls(HVACMode.AUTO, 20.0, 24.0)
    planned = plan_space_controls(controls, heat_setpoint_c=37.5, cool_setpoint_c=38.0)
    assert planned.cooling_temperature_setpoint_c == 40.0
    with pytest.raises(ValueError, match=r"at most 37\.5"):
        plan_space_controls(controls, heat_setpoint_c=40.0, cool_setpoint_c=40.0)
    # Only Auto has the gap.
    assert (
        plan_space_controls(
            controls, mode=HVACMode.HEAT, heat_setpoint_c=40.0
        ).heating_temperature_setpoint_c
        == 40.0
    )


@pytest.mark.parametrize(
    ("mode", "heat", "cool", "expected"),
    [
        (HVACMode.FAN, 0.0, 0.0, (16.0, 28.0)),
        (HVACMode.COOL, 0.0, 24.0, (16.0, 24.0)),
        (HVACMode.DRY, 0.0, 0.0, (0.0, 0.0)),
    ],
)
def test_applying_a_preset_without_setpoints_keeps_the_rooms(
    mode: HVACMode, heat: float, cool: float, expected: tuple[float, float]
) -> None:
    """The caller passes on the preset's 0, which is the server's "none"."""
    room = _controls(HVACMode.HEAT, 16.0, 28.0)
    planned = plan_space_controls(room, mode=mode, heat_setpoint_c=heat, cool_setpoint_c=cool)
    assert (planned.hvac_mode, _pair(planned)) == (mode.value, expected)


def _preset(mode: HVACMode, heat: float, cool: float) -> ComfortSetting:
    preset = _active(heat, cool)
    preset.hvac_mode = mode
    return preset


@pytest.mark.parametrize(
    ("stored", "change", "expected"),
    [
        ((HVACMode.STANDBY, 8, 40), {"mode": HVACMode.HEAT}, (20, 26)),
        ((HVACMode.STANDBY, 8, 40), {"mode": HVACMode.AUTO, "heat_setpoint_c": 21}, (21, 26)),
        ((HVACMode.STANDBY, 8, 40), {"heat_setpoint_c": 21}, (21, 40)),  # still off
        ((HVACMode.STANDBY, 8, 40), {}, (8, 40)),
        ((HVACMode.HEAT, 8, 40), {}, (8, 40)),  # only renamed
        ((HVACMode.DRY, 0, 0), {"mode": HVACMode.DRY}, (0, 0)),
        ((HVACMode.DRY, 0, 0), {"mode": HVACMode.COOL}, (20, 26)),
        ((HVACMode.HEAT, 21, 25), {"mode": HVACMode.DRY}, (21, 25)),
        ((HVACMode.HEAT, 21, 25), {"mode": HVACMode.STANDBY}, (21, 25)),
        ((HVACMode.AUTO, 20, 24), {"heat_setpoint_c": 30}, (30, 32.5)),
        ((HVACMode.HEAT, 20, 24), {"heat_setpoint_c": 30}, (30, 24)),  # only Auto has the gap
        ((HVACMode.HEAT, 8, 25), {"cool_setpoint_c": 24}, (20, 24)),
        ((HVACMode.UNSPECIFIED, 8, 40), {"heat_setpoint_c": 21}, (21, 40)),
    ],
)
def test_preset_setpoints(
    stored: tuple[HVACMode, float, float], change: dict[str, Any], expected: tuple[float, float]
) -> None:
    assert plan_preset_setpoints(_preset(*stored), **change) == expected


def test_preset_auto_gap_cannot_push_cooling_out_of_range() -> None:
    with pytest.raises(ValueError, match=r"at most 37\.5"):
        plan_preset_setpoints(_preset(HVACMode.AUTO, 20, 24), heat_setpoint_c=39)


async def test_update_comfort_setting_sends_the_planned_setpoints() -> None:
    service = HomeDatastoreService(MagicMock())
    update = AsyncMock(return_value=hds.ComfortSetting())
    service._stub = MagicMock(UpdateComfortSetting=update)
    off = _preset(HVACMode.STANDBY, 8, 40)
    for change, expected in (
        ({"hvac_mode": HVACMode.AUTO}, (20, 26)),
        ({"name": "Off"}, (8, 40)),
    ):
        await service.update_comfort_setting(off, **change)  # type: ignore[arg-type]
        sent = update.await_args.args[0].comfort_setting.attributes
        assert _pair(sent) == expected
