"""``quilt diagnostics``, ``presets``, ``schedules`` and ``energy``."""

from __future__ import annotations

import zoneinfo
from dataclasses import asdict
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Annotated

import typer
from rich.markup import escape

from quilt_hp.cli import session
from quilt_hp.cli.output import (
    OutputMode,
    OutputOption,
    console,
    fmt_c,
    fmt_pct,
    fmt_w,
    plain,
    print_json,
)
from quilt_hp.cli.session import EmailOption, HomeOption
from quilt_hp.models.enums import ConditionState, HVACMode
from quilt_hp.models.schedule import ScheduleEvent


class EnergyPeriod(StrEnum):
    """Reporting period for the energy command."""

    DAY = "day"
    WEEK = "week"
    MONTH = "month"


def diagnostics(
    email: EmailOption = None,
    home: HomeOption = None,
    faults_only: bool = typer.Option(
        False, "--faults-only", help="Only show indoor units with an active fault condition."
    ),
    output: OutputOption = OutputMode.SUMMARY,
) -> None:
    """Show system diagnostics: fault conditions, refrigerant temps, and power.

    Assembles the installer-style diagnostic view from data the cloud API
    returns on the indoor units. The outdoor unit's own raw sensors (compressor
    Hz, pressures, discharge temp) are withheld from the cloud plane and are not
    shown.
    """
    email, home = session.resolve(email, home)

    async def _diagnostics() -> None:
        async with session.client_snapshot(email, home) as (_, snapshot):
            diag = snapshot.diagnostics()

            if output == OutputMode.JSON:
                print_json(asdict(diag), default=str)
                return

            idus = (
                [d for d in diag.indoor_units if d.active_faults]
                if faults_only
                else (diag.indoor_units)
            )
            fault_total = len(diag.active_faults)
            header = (
                f"[red]{fault_total} active fault(s)[/red]"
                if fault_total
                else "[green]No active faults[/green]"
            )
            console.print(f"[bold]Diagnostics[/bold] — {header}\n")

            if not idus:
                console.print("  (no indoor units to show)")

            for d in idus:
                status = "online" if d.online else "[dim]offline[/dim]"
                faults = (
                    "[red]" + escape(", ".join(d.active_faults)) + "[/red]"
                    if d.active_faults
                    else "none"
                )
                name = d.name or d.space_name or d.indoor_unit_id
                console.print(
                    f"[bold]{escape(str(name))}[/bold] ({escape(str(d.space_name))}) — {status}, "
                    f"state={d.hvac_state}"
                )
                console.print(f"    faults: {faults}")
                normal = [
                    n
                    for n, state in d.conditions.items()
                    if state == ConditionState.ACTIVE and n not in d.active_faults
                ]
                if normal:
                    plain(f"    also active: {', '.join(normal)}")
                plain(
                    "    refrigerant: "
                    f"coil={fmt_c(d.coil_temperature_c)} "
                    f"gas={fmt_c(d.gas_pipe_temperature_c)} "
                    f"liquid={fmt_c(d.liquid_pipe_temperature_c)} "
                    f"inlet={fmt_c(d.inlet_temperature_c)} "
                    f"outlet={fmt_c(d.outlet_temperature_c)} "
                    f"humidity={fmt_pct(d.inlet_humidity_pct)} "
                    f"dew_point={fmt_c(d.inlet_dew_point_c)}"
                )
                share = (
                    f" (outdoor-unit share {d.odu_usage_fraction:.0%})"
                    if d.odu_usage_fraction is not None
                    else ""
                )
                plain(f"    power: {fmt_w(d.hvac_power_w)}{share}")
                if d.under_test:
                    detail = " ".join(f"{k}={v}" for k, v in d.test.items())
                    console.print(f"    [yellow]under test: {escape(detail)}[/yellow]")
                console.print()

            console.print("[bold]Outdoor Units[/bold]")
            for o in diag.outdoor_units:
                plain(
                    f"  {o.outdoor_unit_id} state={o.hvac_state} "
                    f"raw_sensors={'yes' if o.raw_sensors_available else 'no (cloud-withheld)'}"
                )

    session.run(_diagnostics())


def presets(
    email: EmailOption = None,
    home: HomeOption = None,
) -> None:
    """List all comfort setting presets."""
    email, home = session.resolve(email, home)

    async def _presets() -> None:
        async with session.logged_in_client(email, home) as client:
            settings = await client.list_comfort_settings()
            session.settings.remember_account(email, home)
            if not settings:
                console.print("No comfort settings found.")
                return

            console.print("\n[bold]═══ Comfort Settings ═══[/bold]")
            for cs in settings:
                mode = cs.hvac_mode.name
                heat = (
                    f"{cs.heating_setpoint_c:.1f}°C" if cs.heating_setpoint_c is not None else "--"
                )
                cool = (
                    f"{cs.cooling_setpoint_c:.1f}°C" if cs.cooling_setpoint_c is not None else "--"
                )
                fan = cs.fan_speed.name
                console.print(f"\n  [cyan]{escape(cs.name)}[/cyan] ({cs.type.name})")
                plain(f"    Mode: {mode}  Heat: {heat}  Cool: {cool}  Fan: {fan}")
            console.print()

    session.run(_presets())


def _event_label(ev: ScheduleEvent) -> str:
    """Describe a schedule event that isn't linked to a preset by its own mode and setpoints."""
    mode = ev.hvac_mode
    if mode == HVACMode.HEAT:
        return f"Heat {fmt_c(ev.heating_setpoint_c)}"
    if mode == HVACMode.COOL:
        return f"Cool {fmt_c(ev.cooling_setpoint_c)}"
    if mode == HVACMode.AUTO:
        return f"Auto {fmt_c(ev.heating_setpoint_c)}–{fmt_c(ev.cooling_setpoint_c)}"
    if mode == HVACMode.STANDBY:
        return "Off"
    if mode in (HVACMode.FAN, HVACMode.DRY):
        return mode.name.title()
    return "Unknown"


def schedules(
    email: EmailOption = None,
    home: HomeOption = None,
) -> None:
    """List schedules configured for each space."""
    email, home = session.resolve(email, home)

    async def _schedules() -> None:
        async with session.client_snapshot(email, home) as (_, snapshot):
            cs_by_id = {cs.id: cs for cs in snapshot.comfort_settings}
            day_by_id = {d.id: d for d in snapshot.schedule_days}

            console.print("\n[bold]═══ Schedules ═══[/bold]")
            for week in snapshot.schedule_weeks:
                space = next((s for s in snapshot.spaces if s.id == week.space_id), None)
                space_name = space.name if space else "Unknown Space"
                console.print(f"\n  [green]{escape(f'[{space_name}]')}[/green]")

                seen_days = set()
                for wd in week.days:
                    if wd.day_id in seen_days:
                        continue
                    seen_days.add(wd.day_id)
                    day = day_by_id.get(wd.day_id)
                    if not day:
                        continue

                    wdays = [w.weekday_name for w in week.days if w.day_id == day.id]
                    console.print(f"    [yellow]{', '.join(wdays)}[/yellow]: {escape(day.name)}")

                    for ev in day.events:
                        cs = cs_by_id.get(ev.comfort_setting_id)
                        name = cs.name if cs else _event_label(ev)
                        console.print(
                            f"      {escape(str(ev.start_time))} → [cyan]{escape(name)}[/cyan]"
                        )
            console.print()

    session.run(_schedules())


def energy(
    email: EmailOption = None,
    home: HomeOption = None,
    period: Annotated[
        EnergyPeriod, typer.Option(help="Time period: day, week, month")
    ] = EnergyPeriod.DAY,
) -> None:
    """Show energy consumption metrics."""
    email, home = session.resolve(email, home)

    async def _energy() -> None:
        async with session.client_snapshot(email, home) as (client, snapshot):
            name_by_id = {s.id: s.name for s in snapshot.spaces}

            now = datetime.now(tz=zoneinfo.ZoneInfo(snapshot.timezone or "UTC"))
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)

            if period == EnergyPeriod.DAY:
                end = start + timedelta(days=1) - timedelta(seconds=1)
            elif period == EnergyPeriod.WEEK:
                start = start - timedelta(days=start.weekday())
                end = start + timedelta(weeks=1) - timedelta(seconds=1)
            else:  # EnergyPeriod.MONTH
                start = start.replace(day=1)
                if start.month == 12:
                    end = start.replace(year=start.year + 1, month=1) - timedelta(seconds=1)
                else:
                    end = start.replace(month=start.month + 1) - timedelta(seconds=1)

            metrics = await client.get_energy(start, end)
            header = f"{start.strftime('%b %d')} - {end.strftime('%b %d %Y')}"
            console.print(f"\n  [bold][{period.upper()}][/bold] {header}\n")
            for sm in metrics:
                name = name_by_id.get(sm.space_id, sm.space_id[:8])
                total = sm.total_kwh
                if total == 0:
                    continue
                plain(f"  {name:<22}  total={total:.3f} kWh")

    session.run(_energy())
