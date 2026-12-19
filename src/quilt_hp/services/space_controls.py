"""The rules for changing a room's mode and setpoints, as pure functions (no I/O).

``UpdateSpace`` replaces a room's whole ``controls`` block, so every write has to decide each
setpoint and the linked comfort preset, not only what the caller is changing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, cast

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp.const import (
    DEFAULT_COOL_SETPOINT_C,
    DEFAULT_HEAT_SETPOINT_C,
    STANDBY_COOL_SENTINEL_C,
    STANDBY_HEAT_SENTINEL_C,
)
from quilt_hp.models.enums import ComfortSettingType, HVACMode

if TYPE_CHECKING:
    from quilt_hp.models.comfort import ComfortSetting
    from quilt_hp.models.space import SpaceControls

AUTO_MIN_GAP_C = 2.5


def check_setpoint(name: str, value_c: float | None) -> None:
    """Refuse a setpoint that can't be a room temperature in °C; None (not given) is fine.

    The limits are the server's own placeholders for "never heat" and "never cool". NaN fails
    the comparison too.

    Raises:
        ValueError: if ``value_c`` is outside 8–40 °C or not a number.
    """
    if value_c is not None and not STANDBY_HEAT_SENTINEL_C <= value_c <= STANDBY_COOL_SENTINEL_C:
        raise ValueError(
            f"{name} must be between {STANDBY_HEAT_SENTINEL_C:g} and "
            f"{STANDBY_COOL_SENTINEL_C:g} °C, got {value_c!r}"
        )


def real_heating_setpoint(source: SpaceControls | ComfortSetting) -> float | None:
    """The stored heating setpoint, or None when it is a placeholder.

    0 is what the server stores after Dry, which has no setpoints. 8 °C is the Standby
    placeholder, but also a temperature a user can choose, so it only counts as a placeholder
    while the room is off or still has the cooling placeholder beside it.
    """
    heat = source.heating_setpoint_c
    if heat <= 0:
        return None
    if heat == STANDBY_HEAT_SENTINEL_C and (
        source.hvac_mode == HVACMode.STANDBY
        or source.cooling_setpoint_c == STANDBY_COOL_SENTINEL_C
    ):
        return None
    return heat


def real_cooling_setpoint(source: SpaceControls | ComfortSetting) -> float | None:
    """The stored cooling setpoint, or None when it is a placeholder (0 or 40 °C)."""
    cool = source.cooling_setpoint_c
    return None if cool <= 0 or cool == STANDBY_COOL_SENTINEL_C else cool


def needs_presets(controls: SpaceControls, mode: HVACMode | None) -> bool:
    """Whether ``plan_space_controls`` uses the room's presets for this change."""
    if mode is not None:
        return mode != HVACMode.STANDBY
    if controls.hvac_mode in (HVACMode.STANDBY, HVACMode.DRY):
        return False
    return real_heating_setpoint(controls) is None or real_cooling_setpoint(controls) is None


def plan_space_controls(
    controls: SpaceControls,
    *,
    mode: HVACMode | None = None,
    heat_setpoint_c: float | None = None,
    cool_setpoint_c: float | None = None,
    active_preset: ComfortSetting | None = None,
    presets: Sequence[ComfortSetting] | None = None,
) -> hds.SpaceControls:
    """The ``controls`` block to send for a change, all but its ``updated_ts``.

    See ``HomeDatastoreService.update_space`` for the rules.

    Raises:
        ValueError: if a setpoint is given for DRY mode, which has none, or is out of range,
            or if AUTO's gap would put the cooling setpoint out of range.
    """
    # A preset stores 0 for a setpoint its mode doesn't have, and a caller applying the preset
    # passes it on.
    heat_setpoint_c = None if heat_setpoint_c == 0 else heat_setpoint_c
    cool_setpoint_c = None if cool_setpoint_c == 0 else cool_setpoint_c
    check_setpoint("heat_setpoint_c", heat_setpoint_c)
    check_setpoint("cool_setpoint_c", cool_setpoint_c)
    new_mode = mode if mode is not None else controls.hvac_mode
    if new_mode == HVACMode.DRY and (heat_setpoint_c is not None or cool_setpoint_c is not None):
        raise ValueError("Dry mode has no setpoint; set the mode to heat, cool or auto first.")

    known = list(presets) if presets is not None else []
    if active_preset is None:
        active_preset = next((cs for cs in known if cs.type == ComfortSettingType.ACTIVE), None)
    elif all(cs.id != active_preset.id for cs in known):
        known.append(active_preset)

    planned = hds.SpaceControls(
        hvac_mode=cast("hds.HVACMode.ValueType", new_mode.value or controls.unknown_hvac_mode),
        comfort_setting_id_string=_preset_id(controls, mode, active_preset, known),
        comfort_setting_override=(
            hds.COMFORT_SETTING_OVERRIDE_NONE
            if mode == HVACMode.STANDBY
            else hds.COMFORT_SETTING_OVERRIDE_UNTIL_NEXT_SCHEDULE
        ),
    )
    if mode is None:
        planned.boost_mode = cast(
            "hds.BoostMode.ValueType", controls.boost_mode.value or controls.unknown_boost_mode
        )
    if new_mode != HVACMode.DRY:
        heat, cool = _setpoints(
            controls, new_mode, heat_setpoint_c, cool_setpoint_c, active_preset
        )
        planned.heating_temperature_setpoint_c = heat
        planned.cooling_temperature_setpoint_c = cool
        planned.temperature_setpoint_c = heat if new_mode == HVACMode.HEAT else cool
    return planned


def plan_preset_setpoints(
    setting: ComfortSetting,
    *,
    mode: HVACMode | None = None,
    heat_setpoint_c: float | None = None,
    cool_setpoint_c: float | None = None,
) -> tuple[float, float]:
    """The heating and cooling setpoints to store in a preset for a change.

    Raises:
        ValueError: if a setpoint is out of range, or AUTO's gap would put cooling out of range.
    """
    check_setpoint("heat_setpoint_c", heat_setpoint_c)
    check_setpoint("cool_setpoint_c", cool_setpoint_c)
    heat, cool = setting.heating_setpoint_c, setting.cooling_setpoint_c
    if mode is None and heat_setpoint_c is None and cool_setpoint_c is None:
        return heat, cool  # e.g. only renamed
    new_mode = mode if mode is not None else setting.hvac_mode
    if new_mode in (HVACMode.DRY, HVACMode.UNSPECIFIED):  # no setpoints, or a mode not known here
        return (
            heat_setpoint_c if heat_setpoint_c is not None else heat,
            cool_setpoint_c if cool_setpoint_c is not None else cool,
        )
    return _setpoints(setting, new_mode, heat_setpoint_c, cool_setpoint_c, None)


def _setpoints(
    controls: SpaceControls | ComfortSetting,
    new_mode: HVACMode,
    heat_setpoint_c: float | None,
    cool_setpoint_c: float | None,
    active_preset: ComfortSetting | None,
) -> tuple[float, float]:
    """The heating and cooling setpoints: each one given, else stored, else a fallback."""
    heat, cool = controls.heating_setpoint_c, controls.cooling_setpoint_c
    if new_mode != HVACMode.STANDBY:
        # Checked separately: a change made while the room was off replaces only one of them.
        if real_heating_setpoint(controls) is None:
            preset_heat = real_heating_setpoint(active_preset) if active_preset else None
            heat = preset_heat if preset_heat is not None else DEFAULT_HEAT_SETPOINT_C
        if real_cooling_setpoint(controls) is None:
            preset_cool = real_cooling_setpoint(active_preset) if active_preset else None
            cool = preset_cool if preset_cool is not None else DEFAULT_COOL_SETPOINT_C
    if heat_setpoint_c is not None:
        heat = heat_setpoint_c
    if cool_setpoint_c is not None:
        cool = cool_setpoint_c
    if new_mode == HVACMode.AUTO and cool - heat < AUTO_MIN_GAP_C:
        cool = heat + AUTO_MIN_GAP_C
        if cool > STANDBY_COOL_SENTINEL_C:
            raise ValueError(
                f"Auto mode needs a heating setpoint of at most "
                f"{STANDBY_COOL_SENTINEL_C - AUTO_MIN_GAP_C:g} °C, got {heat!r}: cooling must be "
                f"{AUTO_MIN_GAP_C:g} °C above it and at most {STANDBY_COOL_SENTINEL_C:g} °C"
            )
    return heat, cool


def _preset_id(
    controls: SpaceControls,
    mode: HVACMode | None,
    active_preset: ComfortSetting | None,
    known: Sequence[ComfortSetting],
) -> str:
    """The comfort preset to link the room to ("" for none)."""
    current = controls.comfort_setting_id
    if mode is None:
        return current
    if mode == HVACMode.STANDBY:
        return ""  # or occupancy could turn the room back on
    linked = next((cs for cs in known if cs.id == current), None)
    if linked is not None:
        if linked.hvac_mode == mode:
            return current
    elif current and not _is_off(controls):
        return current  # a preset we know nothing about: leave it
    if active_preset is not None and active_preset.hvac_mode == mode:
        return active_preset.id
    return ""


def _is_off(controls: SpaceControls) -> bool:
    """True for a room on an off preset, whether or not that preset is known."""
    return controls.hvac_mode == HVACMode.STANDBY or (
        controls.heating_setpoint_c == STANDBY_HEAT_SENTINEL_C
        and controls.cooling_setpoint_c == STANDBY_COOL_SENTINEL_C
    )
