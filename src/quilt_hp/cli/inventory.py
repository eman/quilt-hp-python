"""``quilt info``, ``devices`` and ``values``: what is installed and what it reports."""

from __future__ import annotations

from typing import Any

from rich.markup import escape

from quilt_hp.cli import session
from quilt_hp.cli.output import (
    OutputMode,
    OutputOption,
    console,
    fmt_c,
    fmt_frac,
    fmt_hz,
    fmt_lx,
    fmt_pct,
    fmt_w,
    plain,
    print_json,
)
from quilt_hp.cli.payloads import device_payload, snapshot_payload, value_payload
from quilt_hp.cli.session import EmailOption, HomeOption


def _print_snapshot_summary(data: dict[str, Any]) -> None:
    if data.get("version_at"):
        console.print(
            f"[bold]Configuration last changed[/bold] {escape(str(data['version_at']))}\n"
        )
    console.print("[bold]Spaces[/bold]")
    for space in data["spaces"]:
        controls = space["controls"]
        state = space["state"]
        plain(
            f"  {space['name']} ({space['id']}) "
            f"mode={controls['hvac_mode']} "
            f"setpoint={controls['display_setpoint']} "
            f"ambient={fmt_c(state['ambient_temperature_c'])}"
        )

    console.print("\n[bold]Indoor Units[/bold]")
    for idu in data["indoor_units"]:
        st = idu["state"]
        plain(
            f"  {idu['id']} space={idu['space_name'] or idu['space_id']} "
            f"mode={st['hvac_mode']}/{st['hvac_state']} "
            f"ambient={fmt_c(st['ambient_temperature_c'])} "
            f"humidity={fmt_pct(st['ambient_humidity_percent'])}"
        )

    console.print("\n[bold]Outdoor Units[/bold]")
    for odu in data["outdoor_units"]:
        plain(
            f"  {odu['id']} model={odu['model_sku'] or '--'} serial={odu['serial_number'] or '--'}"
        )

    console.print("\n[bold]Controllers[/bold]")
    for ctrl in data["controllers"]:
        lc = ctrl.get("local_comms_health", "UNSPECIFIED")
        lc_str = f" local={lc}" if lc not in ("UNSPECIFIED", "HEALTHY") else ""
        plain(
            f"  {ctrl['name']} ({ctrl['id']}) space={ctrl['space_name'] or ctrl['space_id']} "
            f"ambient={fmt_c(ctrl['ambient_temperature_c'])} display={ctrl['view_state']}{lc_str}"
            + ("" if ctrl["is_online"] else " [OFFLINE]")
        )

    console.print("\n[bold]Remote Sensors[/bold]")
    for rs in data["remote_sensors"]:
        plain(
            f"  {rs['id']} idu={rs['indoor_unit_id']} "
            f"temp={fmt_c(rs['ambient_temperature_c'])} humidity={fmt_pct(rs['humidity_percent'])}"
        )

    console.print("\n[bold]Controller Remote Sensors[/bold]")
    for rs in data["controller_remote_sensors"]:
        plain(
            f"  {rs['id']} controller={rs['controller_id']} "
            f"temp={fmt_c(rs['ambient_temperature_c'])} humidity={fmt_pct(rs['humidity_percent'])}"
        )

    console.print("\n[bold]QSMs[/bold]")
    for qsm in data["quilt_smart_modules"]:
        plain(f"  {qsm['id']}")

    console.print("\n[bold]Software Update Entities[/bold]")
    for sui in data["software_update_infos"]:
        links = ",".join(sui["linked_entities"]) or "--"
        plain(f"  {sui['id']} linked={links}")

    console.print("\n[bold]Update Topics[/bold]")
    for topic in data["update_entities"]:
        plain(f"  {topic['topic']}")


def info(
    email: EmailOption = None,
    home: HomeOption = None,
    output: OutputOption = OutputMode.SUMMARY,
) -> None:
    """Display complete system inventory + telemetry."""
    email, home = session.resolve(email, home)

    async def _info() -> None:
        async with session.client_snapshot(email, home) as (_, snap):
            payload = snapshot_payload(snap)
            if output == OutputMode.JSON:
                print_json(payload)
            else:
                _print_snapshot_summary(payload)

    session.run(_info())


def devices(
    email: EmailOption = None,
    home: HomeOption = None,
    output: OutputOption = OutputMode.SUMMARY,
) -> None:
    """List all device/entity IDs, including update entities."""
    email, home = session.resolve(email, home)

    async def _devices() -> None:
        async with session.client_snapshot(email, home) as (_, snapshot):
            payload = device_payload(snapshot_payload(snapshot))
            if output == OutputMode.JSON:
                print_json(payload)
                return

            for key, items in payload.items():
                console.print(f"[bold]{key.replace('_', ' ').title()}[/bold]")
                for item in items:
                    left = item["id"]
                    refs = ", ".join(
                        f"{k}={v}" for k, v in item.items() if k != "id" and v is not None
                    )
                    plain(f"  {left}{f' ({refs})' if refs else ''}")

    session.run(_devices())


def values(
    email: EmailOption = None,
    home: HomeOption = None,
    output: OutputOption = OutputMode.SUMMARY,
) -> None:
    """Show current sensor values and HVAC control setpoints."""
    email, home = session.resolve(email, home)

    async def _values() -> None:
        async with session.client_snapshot(email, home) as (_, snapshot):
            payload = value_payload(snapshot_payload(snapshot))
            if output == OutputMode.JSON:
                print_json(payload)
                return

            console.print("[bold]Spaces[/bold]")
            for space in payload["spaces"]:
                plain(
                    f"  {space['name']} ({space['id']}) "
                    f"ambient={fmt_c(space['ambient_temperature_c'])} "
                    f"setpoint={space['display_setpoint']} "
                    f"mode/state={space['hvac_mode']}/{space['hvac_state']}"
                )
            console.print("\n[bold]Indoor Units[/bold]")
            for idu in payload["indoor_units"]:
                plain(
                    f"  {idu['id']} space={idu['space_id']} "
                    f"ambient={fmt_c(idu['ambient_temperature_c'])} "
                    f"humidity={fmt_pct(idu['ambient_humidity_percent'])} "
                    f"setpoint={fmt_c(idu['temperature_setpoint_c'])} "
                    f"fan={idu['fan_speed']}"
                )

            console.print("\n[bold]Outdoor Units[/bold]")
            for odu in payload["outdoor_units"]:
                perf = odu["performance_data"] or {}
                plain(
                    f"  {odu['id']} compressor={fmt_hz(perf.get('compressor_frequency_hz'))} "
                    f"ambient={fmt_c(perf.get('ambient_temperature_c'))} "
                    f"coil={fmt_c(perf.get('coil_temperature_c'))}"
                )

            console.print("\n[bold]Controllers[/bold]")
            for ctrl in payload["controllers"]:
                plain(
                    f"  {ctrl['name']} ({ctrl['id']}) ambient={fmt_c(ctrl['ambient_temperature_c'])} "
                    f"thermistor={fmt_c(ctrl['raw_thermistor_c'])} display={ctrl['view_state']} "
                    f"brightness={fmt_frac(ctrl['screen_brightness'])} presence={ctrl['presence_detected']} "
                    f"light={fmt_lx(ctrl['ambient_light_lux'])} power={fmt_w(ctrl['power_w'])}"
                    + ("" if ctrl["is_online"] else " [OFFLINE]")
                )

            console.print("\n[bold]Remote Sensors[/bold]")
            for rs in payload["remote_sensors"]:
                plain(
                    f"  {rs['id']} idu={rs['indoor_unit_id']} "
                    f"temp={fmt_c(rs['ambient_temperature_c'])} humidity={fmt_pct(rs['humidity_percent'])}"
                )

            console.print("\n[bold]Controller Remote Sensors[/bold]")
            for rs in payload["controller_remote_sensors"]:
                plain(
                    f"  {rs['id']} controller={rs['controller_id']} "
                    f"temp={fmt_c(rs['ambient_temperature_c'])} humidity={fmt_pct(rs['humidity_percent'])}"
                )

            console.print("\n[bold]QSM Sensors[/bold]")
            for qsm in payload["quilt_smart_modules"]:
                sensors = qsm["sensors"] or {}
                plain(
                    f"  {qsm['id']} phase={sensors.get('phase_detected_raw')} "
                    f"target={sensors.get('target_detected_raw')} "
                    f"illuminance={sensors.get('als_illuminance_raw')}"
                )

    session.run(_values())
