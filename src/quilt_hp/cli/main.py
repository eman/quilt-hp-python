"""CLI entry point for quilt-hp-python: the app, and the ``login``, ``set`` and ``tui`` commands."""

from __future__ import annotations

import asyncio
import sys
from typing import cast

try:
    import typer
    from rich.markup import escape
except ImportError:
    print("CLI dependencies not found. Install with: pip install 'quilt-hp-python[cli]'")
    sys.exit(1)

from quilt_hp import __version__
from quilt_hp.cli import inventory, reports, session
from quilt_hp.cli.constants import SETPOINT_MAX_C, SETPOINT_MIN_C
from quilt_hp.cli.output import console
from quilt_hp.cli.session import EmailOption, HomeOption
from quilt_hp.client import QuiltClient
from quilt_hp.exceptions import QuiltAuthError
from quilt_hp.models.enums import FanSpeed, HVACMode

app = typer.Typer(help="Quilt HVAC command-line interface.")

# User-settable HVAC modes (FALLBACK_* are device-side fallback states).
_SETTABLE_MODES = (
    HVACMode.COOL,
    HVACMode.HEAT,
    HVACMode.AUTO,
    HVACMode.FAN,
    HVACMode.DRY,
    HVACMode.STANDBY,
)


def _version_callback(value: bool) -> None:
    if value:
        console.print(__version__)
        raise typer.Exit()


@app.callback()
def _app_callback(
    version: bool = typer.Option(
        False,
        "--version",
        help="Show package version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    _ = version


def login(
    email: EmailOption = None,
    home: HomeOption = None,
) -> None:
    """Authenticate with Quilt."""
    given_home = home
    email, home = session.resolve(email, home)

    async def _remember(client: QuiltClient) -> None:
        if given_home:
            await client.get_system_id()  # raises if there is no such home
        session.settings.remember_account(email, home)

    async def _login() -> None:
        async with session.new_client(email, home) as client:
            # Try silent login first (uses cached/refreshed token, no OTP).
            try:
                await client.login()
            except QuiltAuthError:
                pass  # expected — cached tokens absent/expired, proceed to OTP
            else:
                console.print(f"[green]✓ Already logged in as {escape(email)}[/green]")
                await _remember(client)
                return

            # Cached tokens absent/expired — trigger OTP flow and prompt.
            async def _prompt_for_otp(challenge_email: str) -> str:
                console.print(
                    f"[yellow]✉ OTP sent to {escape(challenge_email)} — check your email.[/yellow]"
                )
                # typer.prompt blocks on stdin — run it off the event loop.
                code = await asyncio.to_thread(typer.prompt, "Enter OTP code")
                return cast("str", code).strip()

            await client.login(otp_callback=_prompt_for_otp)
            console.print("[green]✓ Successfully logged in![/green]")
            await _remember(client)

    session.run(_login())


def set_space(
    space_name: str = typer.Argument(..., help="Exact name of the room to update"),
    mode: str | None = typer.Option(None, help="HVAC mode: COOL, HEAT, AUTO, FAN, DRY, STANDBY"),
    heat: float | None = typer.Option(
        None,
        min=SETPOINT_MIN_C,
        max=SETPOINT_MAX_C,
        help=f"Heating setpoint in °C ({SETPOINT_MIN_C:.0f}–{SETPOINT_MAX_C:.0f})",
    ),
    cool: float | None = typer.Option(
        None,
        min=SETPOINT_MIN_C,
        max=SETPOINT_MAX_C,
        help=f"Cooling setpoint in °C ({SETPOINT_MIN_C:.0f}–{SETPOINT_MAX_C:.0f})",
    ),
    fan: str | None = typer.Option(None, help="Fan speed: AUTO, QUIET, LOW, MEDIUM, HIGH, BLAST"),
    email: EmailOption = None,
    home: HomeOption = None,
) -> None:
    """Update HVAC mode and setpoints for a room."""
    if mode is None and heat is None and cool is None and fan is None:
        console.print(
            "[red]Nothing to update:[/red] provide at least one of --mode, --heat, --cool, --fan."
        )
        raise typer.Exit(1)

    email, home = session.resolve(email, home)

    if mode:
        try:
            hvac_mode: HVACMode | None = HVACMode[mode.upper()]
            if hvac_mode not in _SETTABLE_MODES:
                raise KeyError(mode)
        except KeyError:
            valid = ", ".join(m.name.lower() for m in _SETTABLE_MODES)
            console.print(f"[red]Invalid mode {escape(repr(mode))}. Valid: {valid}[/red]")
            raise typer.Exit(1) from None
    else:
        hvac_mode = None

    async def _set() -> None:
        async with session.client_snapshot(email, home) as (client, snap):
            space = next(
                (s for s in snap.rooms if s.name.lower() == space_name.lower()),
                None,
            )
            if not space:
                console.print(f"[red]Room {escape(repr(space_name))} not found.[/red]")
                raise typer.Exit(1)

            if fan:
                try:
                    fan_speed: FanSpeed | None = FanSpeed[fan.upper()]
                except KeyError:
                    valid = ", ".join(f.name.lower() for f in FanSpeed)
                    console.print(
                        f"[red]Invalid fan speed {escape(repr(fan))}. Valid: {valid}[/red]"
                    )
                    raise typer.Exit(1) from None
            else:
                fan_speed = None

            changes_space = hvac_mode is not None or heat is not None or cool is not None
            if changes_space:
                try:
                    await client.set_space(
                        space,
                        mode=hvac_mode,
                        heat_setpoint_c=heat,
                        cool_setpoint_c=cool,
                    )
                except ValueError as exc:  # e.g. a setpoint for Dry mode
                    console.print(f"[red]Error: {escape(str(exc))}[/red]")
                    raise typer.Exit(1) from None

            if fan_speed is not None:
                idus = snap.indoor_units_for_space(space)
                if not idus:
                    console.print(
                        f"[red]No indoor unit found for {escape(space.name)}; cannot set fan speed.[/red]"
                    )
                    raise typer.Exit(1)
                for idu in idus:
                    # By ID, it is fetched again: the change above may have altered its controls.
                    target = idu.id if changes_space else idu
                    await client.set_indoor_unit(target, fan_speed=fan_speed)

            console.print(f"[green]✓ Updated {escape(space.name)}[/green]")

    session.run(_set())


def tui(
    email: EmailOption = None,
    home: HomeOption = None,
) -> None:
    """Launch the interactive terminal UI for live streaming."""
    email, home = session.resolve(email, home)

    try:
        from quilt_hp.cli.tui import QuiltApp
    except ImportError:
        console.print(
            "[red]Textual not installed. Install with `pip install 'quilt-hp-python[cli]'`[/red]"
        )
        sys.exit(1)

    tui_app = QuiltApp(email=email, home=home)
    tui_app.run()


# In the order that `quilt --help` lists them.
app.command()(login)
app.command()(inventory.info)
app.command()(inventory.devices)
app.command()(inventory.values)
app.command()(reports.diagnostics)
app.command()(reports.presets)
app.command()(reports.schedules)
app.command()(reports.energy)
app.command(name="set")(set_space)
app.command()(tui)


if __name__ == "__main__":
    app()
