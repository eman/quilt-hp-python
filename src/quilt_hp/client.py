"""High-level async client for the Quilt HVAC cloud API.

Usage::

    async with QuiltClient("user@example.com") as client:
        await client.login(
            otp_callback=lambda email: input(f"OTP for {email}: ")
        )
        spaces = await client.list_spaces()
        for space in spaces:
            print(f"{space.name}: {space.state.ambient_temperature_c}°C")
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Protocol, Self, TypeVar, cast

from quilt_hp.auth import OtpCallback, authenticate
from quilt_hp.const import Environment
from quilt_hp.exceptions import QuiltAuthError, QuiltError, QuiltNotFoundError
from quilt_hp.models.enums import FastUpdateReason, HVACMode
from quilt_hp.services import actions as _actions
from quilt_hp.services.account import AccountService
from quilt_hp.services.actions import ActionService
from quilt_hp.services.command import CommandService
from quilt_hp.services.hds import HomeDatastoreService
from quilt_hp.services.self_test import SelfTestService
from quilt_hp.services.space_controls import needs_presets
from quilt_hp.services.streaming import NotifierStream
from quilt_hp.services.system import SystemInformationService
from quilt_hp.services.user import DeclaredUserType, User, UserAttributes, UserService
from quilt_hp.tokens import (
    MemoryTokenStore,
    TokenRefreshContext,
    TokenRefreshHooks,
    TokenRefreshPolicy,
    TokenRefreshReason,
    TokenStoreLike,
)
from quilt_hp.transport import auth_metadata, create_channel

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    import grpc.aio

    from quilt_hp.models.account import (
        AccessRole,
        Invitation,
        PartnerDetails,
        PartnerProfile,
        SystemDataSharing,
        SystemUsers,
        UserTask,
    )
    from quilt_hp.models.actions import ActionOutcome, RgbwColor
    from quilt_hp.models.comfort import ComfortSetting
    from quilt_hp.models.controller import Controller
    from quilt_hp.models.diagnostics import SystemDiagnostics
    from quilt_hp.models.energy import SpaceEnergyMetrics
    from quilt_hp.models.enums import (
        ClimateMode,
        FanAngle,
        FanSpeed,
        LedAnimation,
        LightPreset,
        LouverMode,
    )
    from quilt_hp.models.indoor_unit import IndoorUnit
    from quilt_hp.models.outdoor_unit import OutdoorUnit
    from quilt_hp.models.qsm import QuiltSmartModule
    from quilt_hp.models.schedule import ScheduleDay, ScheduleEvent, ScheduleWeek, ScheduleWeekDay
    from quilt_hp.models.sensor import ControllerRemoteSensor, RemoteSensor
    from quilt_hp.models.software_update import SoftwareUpdateInfo
    from quilt_hp.models.space import Space
    from quilt_hp.models.system import SystemInfo, SystemSnapshot


class _HasId(Protocol):
    id: str


class _Partial(_HasId, Protocol):
    missing_blocks: frozenset[str]


TResolved = TypeVar("TResolved", bound=_HasId)
TPartial = TypeVar("TPartial", bound=_Partial)


class QuiltClient:
    """Async client for the Quilt HVAC cloud API.

    Manages authentication, gRPC channel lifecycle, and exposes high-level
    methods for controlling Quilt mini-split systems.

    Args:
        email: Quilt account email address.
        home: Optional home name filter for multi-home accounts: the home with
            exactly this name (case ignored), else the first whose name contains it.
        environment: API environment (default: PROD).
        snapshot_ttl_s: If > 0, cache the system snapshot for this many
            seconds. Useful for read-heavy integrations. Default: 0
            (no cache).
    """

    def __init__(
        self,
        email: str,
        *,
        home: str | None = None,
        environment: Environment = Environment.PROD,
        snapshot_ttl_s: float = 0,
        token_store: TokenStoreLike | None = None,
        token_refresh_hooks: TokenRefreshHooks | None = None,
        token_refresh_policy: TokenRefreshPolicy | None = None,
    ) -> None:
        self._email = email
        self._home = home
        self._environment = environment
        self._snapshot_ttl_s = snapshot_ttl_s
        # Without a store the refresh token from login would be discarded, and the session
        # could not be renewed once the IdToken expires (~1 h).
        self._token_store = token_store if token_store is not None else MemoryTokenStore()
        self._token_refresh_hooks = token_refresh_hooks
        self._token_refresh_policy = token_refresh_policy
        self._token: str | None = None
        self._channel: grpc.aio.Channel | None = None
        self._system_id: str | None = None
        self._system_name: str | None = None  # name of the resolved system

        # Service instances (lazily created after login)
        self._hds: HomeDatastoreService | None = None
        self._sysinfo: SystemInformationService | None = None
        self._user_svc: UserService | None = None
        self._command: CommandService | None = None
        self._account: AccountService | None = None
        self._actions: ActionService | None = None
        self._self_test: SelfTestService | None = None

        # Snapshot cache
        self._snapshot_cache: SystemSnapshot | None = None
        self._snapshot_cached_at: float = 0.0
        # Bumped by invalidate_snapshot() so a fetch it overlaps doesn't cache its result.
        self._snapshot_generation = 0
        # Snapshots returned per system that a caller still holds. Callers merge stream
        # updates into them, and a refetch must not undo those. Weak, so ones fetched
        # and discarded (e.g. to resolve an ID) neither pile up nor hide the one in use.
        self._live_snapshots: dict[str, list[weakref.ref[SystemSnapshot]]] = {}
        # Single-flight guards: N concurrent 401s must trigger one Cognito
        # refresh, and N concurrent cold-cache reads one snapshot RPC.
        self._auth_lock = asyncio.Lock()
        self._snapshot_lock = asyncio.Lock()
        # Streams created via stream(); stopped in close() so a live stream
        # never outlives its channel.
        self._streams: list[NotifierStream] = []

    def get_current_token(self) -> str:
        """Token provider callable for the transport interceptor.

        Internal transport hook (implements ``CurrentTokenProvider``) — not
        intended for application use.
        """
        if self._token is None:
            raise QuiltAuthError("Not authenticated. Call login() first.")
        return self._token

    def _ensure_channel(self) -> grpc.aio.Channel:
        if self._channel is None:
            logger.debug("Creating client channel for %s", self._environment.value)
            self._channel = create_channel(
                self,
                self._environment,
                refresh_callback=self.refresh_token,
            )
            self._hds = HomeDatastoreService(self._channel)
            self._sysinfo = SystemInformationService(self._channel)
            self._user_svc = UserService(self._channel)
            self._command = CommandService(self._channel)
            self._account = AccountService(self._channel)
            self._actions = ActionService(self._channel)
            self._self_test = SelfTestService(self._channel)
        return self._channel

    def _require_channel(self) -> grpc.aio.Channel:
        if self._channel is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._channel

    def _require_hds(self) -> HomeDatastoreService:
        if self._hds is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._hds

    def _require_sysinfo(self) -> SystemInformationService:
        if self._sysinfo is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._sysinfo

    def _require_user_service(self) -> UserService:
        if self._user_svc is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._user_svc

    def _require_account(self) -> AccountService:
        if self._account is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._account

    def _require_command(self) -> CommandService:
        if self._command is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._command

    async def _resolve_system_id(self, system_id: str | None = None) -> str:
        return system_id or await self.get_system_id()

    async def _resolve_snapshot_item(
        self,
        item: TResolved | str,
        *,
        items: Callable[[SystemSnapshot], list[TResolved]],
        kind: str,
    ) -> TResolved:
        if not isinstance(item, str):
            return item

        snapshot = await self.get_snapshot()
        for candidate in items(snapshot):
            if candidate.id == item:
                return candidate
        raise QuiltNotFoundError(f"{kind} {item!r} not found")

    async def _with_block(
        self, item: TPartial, block: str, fetch: Callable[[str], Awaitable[TPartial]]
    ) -> TPartial:
        """``item`` with the block a write is about to replace, fetched if it isn't known.

        A partial object, such as one from a stream callback, can lack it; writing its
        placeholders back would erase the real values.
        """
        if block not in item.missing_blocks:
            return item
        fetched = await fetch(item.id)
        # If the server has none either, there is nothing to erase.
        known = replace(cast("Any", fetched), missing_blocks=fetched.missing_blocks - {block})
        return cast("TPartial", known)

    # --- Auth ---

    async def login(self, otp_callback: OtpCallback | None = None) -> None:
        """Authenticate with the Quilt API.

        If cached tokens are valid, no OTP is needed. Otherwise, the
        otp_callback is called to obtain the OTP code sent to the user's email.

        Args:
            otp_callback: Callable that receives the email and returns the OTP.
                          Can be sync or async.
        """
        self._token = await authenticate(
            self._email,
            otp_callback,
            self._token_store,
            refresh_hooks=self._token_refresh_hooks,
            refresh_policy=self._token_refresh_policy,
        )
        # Clear cached state so stale data from a prior session is never returned.
        self._system_id = None
        self._system_name = None
        self.invalidate_snapshot()
        self._ensure_channel()
        logger.info("Login succeeded")

    async def refresh_token(self, context: TokenRefreshContext | None = None) -> None:
        """Refresh the auth token without OTP when refresh token is valid.

        Single-flight: when several concurrent RPCs hit ``UNAUTHENTICATED``
        at once, only the first waiter performs the Cognito refresh; the
        rest observe the already-updated token and return. So does a call
        whose rejected token (``context.rejected_token``) was replaced before
        its rejection arrived.
        """
        resolved_context = context or TokenRefreshContext(
            reason=TokenRefreshReason.EXPIRED_CACHED_TOKEN,
            source="client",
        )
        token_before = resolved_context.rejected_token or self._token
        async with self._auth_lock:
            if self._token is not None and self._token != token_before:
                logger.debug("Token already refreshed by a concurrent caller")
                return
            self._token = await authenticate(
                self._email,
                token_store=self._token_store,
                refresh_context=resolved_context,
                refresh_hooks=self._token_refresh_hooks,
                refresh_policy=self._token_refresh_policy,
            )

    # --- System discovery ---

    @property
    def system_name(self) -> str | None:
        """Name of the resolved system after get_system_id() is called."""
        return self._system_name

    async def list_systems(self) -> list[SystemInfo]:
        """List all systems the user has access to."""
        return await self._require_sysinfo().list_systems()

    async def get_system_id(self, home: str | None = None) -> str:
        """Get primary system ID, cached after first call.

        Passing an explicit ``home`` different from the client's configured
        default resolves that system *without* touching the cached default —
        subsequent no-argument calls keep operating on the configured home.
        """
        target_home = home or self._home
        is_default_request = home is None or (
            self._home is not None and home.lower() == self._home.lower()
        )
        logger.debug("Resolving system for home filter %r", target_home)
        if self._system_id is not None and is_default_request:
            logger.debug("Using cached system id %s", self._system_id)
            return self._system_id

        systems = await self.list_systems()
        if not systems:
            raise QuiltError("No systems found for this account.")

        if target_home:
            wanted = target_home.casefold()
            # An exact name wins over a substring match, so "Home" never picks "Beach Home".
            matches = [s for s in systems if s.name.casefold() == wanted] or [
                s for s in systems if wanted in s.name.casefold()
            ]
            if not matches:
                names = [s.name for s in systems]
                raise QuiltNotFoundError(f"No home matching {target_home!r}. Available: {names}")
            resolved = matches[0]
        else:
            # No home filter — use the first system (primary home)
            resolved = systems[0]

        if is_default_request:
            self._system_id = resolved.id
            self._system_name = resolved.name

        logger.info("Selected system %s (%s)", resolved.name, resolved.id)
        return resolved.id

    async def get_snapshot(self, system_id: str | None = None) -> SystemSnapshot:
        """Fetch a full system snapshot.

        If ``snapshot_ttl_s`` was set on the client and the cached snapshot is
        still fresh, the cached copy is returned without a network round-trip.
        Pass ``system_id`` to query a specific system (bypasses and does not
        populate the cache for the default system).

        A fetch can overlap a stream update and return an older device report than
        the stream delivered. Newer reports merged into any snapshot this client
        returned for the system, and that you still hold, are therefore kept, also
        after ``invalidate_snapshot()`` (see ``SystemSnapshot.keep_newer_reports``).
        """
        sid = await self._resolve_system_id(system_id)

        # Only use cache for the default (unspecified) system_id
        if system_id is None and self._snapshot_ttl_s > 0:
            age = time.monotonic() - self._snapshot_cached_at
            if self._snapshot_cache is not None and age < self._snapshot_ttl_s:
                logger.debug("Snapshot cache hit for system %s", sid)
                return self._snapshot_cache
            # Single-flight: concurrent cold-cache callers (e.g. HA startup)
            # must not each issue a full-system RPC.
            async with self._snapshot_lock:
                age = time.monotonic() - self._snapshot_cached_at
                if self._snapshot_cache is not None and age < self._snapshot_ttl_s:
                    logger.debug("Snapshot cache hit for system %s (filled while waiting)", sid)
                    return self._snapshot_cache
                logger.debug("Snapshot cache miss for system %s", sid)
                generation = self._snapshot_generation
                snapshot = await self._fetch_snapshot(sid)
                if generation == self._snapshot_generation:
                    self._snapshot_cache = snapshot
                    self._snapshot_cached_at = time.monotonic()
                return snapshot

        return await self._fetch_snapshot(sid)

    async def _fetch_snapshot(self, system_id: str) -> SystemSnapshot:
        """Fetch a snapshot, keeping newer device reports from ones still in use."""
        snapshot = await self._require_hds().get_system(system_id)
        # Looked up after the fetch, so updates that arrived during it count.
        live = [ref for ref in self._live_snapshots.get(system_id, ()) if ref() is not None]
        for ref in live:
            if (previous := ref()) is not None:
                snapshot.keep_newer_reports(previous)
        self._live_snapshots[system_id] = [*live, weakref.ref(snapshot)]
        return snapshot

    async def get_system_version(self, system_id: str | None = None) -> int | None:
        """Cheaply fetch the system's configuration version (a ~14-byte response).

        The version advances whenever controls, settings or configuration are written —
        including automatic writes such as auto-away switching a comfort setting — but not on
        telemetry. If it differs from ``snapshot.version``, the snapshot's configuration is
        stale; refetch it (or ``invalidate_snapshot()`` when using the snapshot cache).
        """
        sid = await self._resolve_system_id(system_id)
        return await self._require_hds().get_system_version(sid)

    # --- single-object fetches (no full snapshot) ---
    # Each returns one object straight from the server. Hardware attributes (model_sku,
    # serial_number, firmware_version) are None and spaces lack comfort-setting enrichment;
    # merge into a snapshot with ``snapshot.apply_*`` to keep those, e.g.
    # ``snapshot.apply_indoor_unit(await client.get_indoor_unit(idu_id))``.

    async def get_space(self, space_id: str) -> Space:
        """Fetch one space from the server."""
        return await self._require_hds().get_space(space_id)

    async def get_indoor_unit(self, indoor_unit_id: str) -> IndoorUnit:
        """Fetch one indoor unit from the server."""
        return await self._require_hds().get_indoor_unit(indoor_unit_id)

    async def get_outdoor_unit(self, outdoor_unit_id: str) -> OutdoorUnit:
        """Fetch one outdoor unit from the server."""
        return await self._require_hds().get_outdoor_unit(outdoor_unit_id)

    async def get_controller(self, controller_id: str) -> Controller:
        """Fetch one controller (Dial) from the server."""
        return await self._require_hds().get_controller(controller_id)

    async def get_quilt_smart_module(self, qsm_id: str) -> QuiltSmartModule:
        """Fetch one Quilt Smart Module from the server."""
        return await self._require_hds().get_quilt_smart_module(qsm_id)

    async def get_comfort_setting(self, comfort_setting_id: str) -> ComfortSetting:
        """Fetch one comfort setting from the server."""
        return await self._require_hds().get_comfort_setting(comfort_setting_id)

    async def get_remote_sensor(self, sensor_id: str) -> RemoteSensor:
        """Fetch one remote sensor from the server."""
        return await self._require_hds().get_remote_sensor(sensor_id)

    async def get_controller_remote_sensor(self, sensor_id: str) -> ControllerRemoteSensor:
        """Fetch one Dial-paired remote sensor from the server."""
        return await self._require_hds().get_controller_remote_sensor(sensor_id)

    async def get_schedule_day(self, schedule_day_id: str) -> ScheduleDay:
        """Fetch one schedule day from the server."""
        return await self._require_hds().get_schedule_day(schedule_day_id)

    async def get_schedule_week(self, schedule_week_id: str) -> ScheduleWeek:
        """Fetch one schedule week from the server."""
        return await self._require_hds().get_schedule_week(schedule_week_id)

    async def get_software_update_info(self, info_id: str) -> SoftwareUpdateInfo:
        """Fetch one software-update record from the server."""
        return await self._require_hds().get_software_update_info(info_id)

    def invalidate_snapshot(self) -> None:
        """Discard the cached snapshot so the next call fetches fresh data.

        A fetch already in progress still returns its result, but doesn't cache it.
        """
        logger.debug("Invalidating snapshot cache")
        self._snapshot_cache = None
        self._snapshot_cached_at = 0.0
        self._snapshot_generation += 1

    def _written[T](self, result: T) -> T:
        """Return a write's result after dropping the cached snapshot it made stale."""
        self.invalidate_snapshot()
        return result

    async def get_diagnostics(self, system_id: str | None = None) -> SystemDiagnostics:
        """Fetch the installer-style diagnostic view for a system.

        Convenience wrapper over ``get_snapshot().diagnostics()``. Returns the
        per-indoor-unit fault/condition matrix (including outdoor-unit and
        refrigerant conditions surfaced through each IDU), refrigerant-circuit
        temperatures, and per-unit power — the diagnostic data the cloud plane
        exposes. The outdoor unit's own raw sensors are not included (see
        :class:`~quilt_hp.models.diagnostics.OutdoorUnitDiagnostics`).
        """
        snapshot = await self.get_snapshot(system_id)
        return snapshot.diagnostics()

    # --- Space control ---

    async def list_spaces(self) -> list[Space]:
        """List all room-level spaces (excludes the root home space)."""
        snapshot = await self.get_snapshot()
        return snapshot.rooms

    async def set_space(
        self,
        space: Space | str,
        *,
        mode: HVACMode | None = None,
        heat_setpoint_c: float | None = None,
        cool_setpoint_c: float | None = None,
    ) -> Space:
        """Update a space's HVAC mode and/or setpoints.

        Args:
            space: A ``Space`` object (no snapshot lookup needed) **or** a
                   space ID string (snapshot is fetched to resolve the object).

        A room turned on from Standby, or leaving Dry, takes the setpoints it doesn't
        get here from its Active comfort setting. A mode change also keeps the room on a
        preset with that mode: its Active preset if that matches, or else no preset,
        since the app and the Dial show the preset's mode (see
        ``HomeDatastoreService.update_space``). The snapshot is fetched to find the
        room's presets. Presets themselves are not changed; to change the mode as the
        app does, writing it into the preset, use ``apply_mode``.

        Raises:
            ValueError: if a setpoint is given for DRY mode, which has none, or is not
                between 8 and 40 °C.
        """
        hds = self._require_hds()
        snapshot: SystemSnapshot | None = None
        if isinstance(space, str):
            # Resolved from the default home's snapshot, which then also holds its presets.
            snapshot = await self.get_snapshot()
            found = next((s for s in snapshot.spaces if s.id == space), None)
            if found is None:
                raise QuiltNotFoundError(f"Space {space!r} not found")
            space = found
        space = await self._with_block(space, "controls", hds.get_space)
        presets = None
        if needs_presets(space.controls, mode):
            if snapshot is None:
                # The room's own home: it may not be the client's default one.
                default = await self._resolve_system_id()
                other = space.system_id if space.system_id and space.system_id != default else None
                snapshot = await self.get_snapshot(other)
            presets = snapshot.comfort_settings_for_space(space)
        return self._written(
            await hds.update_space(
                space,
                mode=mode,
                heat_setpoint_c=heat_setpoint_c,
                cool_setpoint_c=cool_setpoint_c,
                presets=presets,
            )
        )

    async def set_space_settings(
        self,
        space: Space | str,
        *,
        unoccupied_timeout_s: float | None = None,
        occupied_timeout_s: float | None = None,
    ) -> Space:
        """Update a space's auto-away / auto-return timeouts.

        Args:
            space: A ``Space`` object or space ID string.
            unoccupied_timeout_s: Seconds of no-presence before auto-away.
            occupied_timeout_s: Seconds of presence before auto-return.
        """
        hds = self._require_hds()
        space = await self._resolve_snapshot_item(
            space, items=lambda snapshot: snapshot.spaces, kind="Space"
        )
        space = await self._with_block(space, "settings", hds.get_space)
        return self._written(
            await hds.update_space_settings(
                space,
                unoccupied_timeout_s=unoccupied_timeout_s,
                occupied_timeout_s=occupied_timeout_s,
            )
        )

    # --- Dial (controller) settings ---

    async def set_controller(
        self,
        controller: Controller | str,
        *,
        name: str | None = None,
        uses_dial_temperature: bool | None = None,
    ) -> Controller:
        """Rename a Dial and/or choose which sensor its room is controlled to.

        Args:
            controller: A ``Controller`` object or controller ID string.
            name: The Dial's new name.
            uses_dial_temperature: True to control the room to the Dial's temperature (the
                app's "Temperature sensor" setting); False to use the indoor unit's sensor.

        Returns the updated Dial as the server reports it (hardware fields are None).
        """
        hds = self._require_hds()
        controller = await self._resolve_snapshot_item(
            controller, items=lambda snapshot: snapshot.controllers, kind="Controller"
        )
        if name is not None:
            controller = await self._with_block(controller, "settings", hds.get_controller)
        updated = await hds.update_controller(
            controller, name=name, uses_dial_temperature=uses_dial_temperature
        )
        self.invalidate_snapshot()
        return updated

    # --- Indoor unit control ---

    async def list_indoor_units(self) -> list[IndoorUnit]:
        """List all indoor units."""
        snapshot = await self.get_snapshot()
        return snapshot.indoor_units

    async def set_indoor_unit(
        self,
        idu: IndoorUnit | str,
        *,
        fan_speed: FanSpeed | None = None,
        louver_mode: LouverMode | None = None,
        louver_position: float | None = None,
        led_color_code: int | None = None,
        led_brightness: float | None = None,
        led_animation: int | None = None,
    ) -> IndoorUnit:
        """Update indoor unit controls.

        Args:
            idu: An ``IndoorUnit`` object (no snapshot lookup needed) **or** an
                 IDU ID string (snapshot is fetched to resolve the object).
        """
        hds = self._require_hds()
        idu = await self._resolve_snapshot_item(
            idu,
            items=lambda snapshot: snapshot.indoor_units,
            kind="Indoor unit",
        )
        idu = await self._with_block(idu, "controls", hds.get_indoor_unit)
        return self._written(
            await hds.update_indoor_unit(
                idu,
                fan_speed=fan_speed,
                louver_mode=louver_mode,
                louver_position=louver_position,
                led_color_code=led_color_code,
                led_brightness=led_brightness,
                led_animation=led_animation,
            )
        )

    async def set_indoor_unit_settings(
        self,
        idu: IndoorUnit | str,
        *,
        fence_left_m: float | None = None,
        fence_right_m: float | None = None,
        fence_forward_m: float | None = None,
        radar_height_m: float | None = None,
        light_brightness_default: float | None = None,
    ) -> IndoorUnit:
        """Update indoor unit settings.

        Args:
            idu: An ``IndoorUnit`` object **or** an IDU ID string.
            fence_left_m: Left boundary of presence detection zone in metres.
            fence_right_m: Right boundary of presence detection zone in metres.
            fence_forward_m: Forward boundary of detection zone in metres.
            radar_height_m: Radar sensor mounting height from floor in metres.
            light_brightness_default: Default LED brightness (0.0–1.0).

        All parameters are optional; omitted fields keep their current value.
        Set a fence value to 0.0 to clear it (returns to max-range detection).
        """
        hds = self._require_hds()
        idu = await self._resolve_snapshot_item(
            idu,
            items=lambda snapshot: snapshot.indoor_units,
            kind="Indoor unit",
        )
        idu = await self._with_block(idu, "settings", hds.get_indoor_unit)
        return self._written(
            await hds.update_indoor_unit_settings(
                idu,
                fence_left_m=fence_left_m,
                fence_right_m=fence_right_m,
                fence_forward_m=fence_forward_m,
                radar_height_m=radar_height_m,
                light_brightness_default=light_brightness_default,
            )
        )

    async def list_comfort_settings(self) -> list[ComfortSetting]:
        """List all comfort presets."""
        snapshot = await self.get_snapshot()
        return snapshot.comfort_settings

    async def update_comfort_setting(
        self,
        setting: ComfortSetting | str,
        *,
        name: str | None = None,
        hvac_mode: HVACMode | None = None,
        heat_setpoint_c: float | None = None,
        cool_setpoint_c: float | None = None,
        fan_speed: FanSpeed | None = None,
    ) -> ComfortSetting:
        """Update a comfort setting preset.

        Args:
            setting: A ``ComfortSetting`` object (no snapshot lookup needed)
                **or** a setting ID string (snapshot resolves the object).
        """
        hds = self._require_hds()
        setting = await self._resolve_snapshot_item(
            setting,
            items=lambda snapshot: snapshot.comfort_settings,
            kind="Comfort setting",
        )
        return self._written(
            await hds.update_comfort_setting(
                setting,
                name=name,
                hvac_mode=hvac_mode,
                heat_setpoint_c=heat_setpoint_c,
                cool_setpoint_c=cool_setpoint_c,
                fan_speed=fan_speed,
            )
        )

    # --- Indoor-unit self-test (DiagnosticService) ---

    def _require_self_test(self) -> SelfTestService:
        if self._self_test is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._self_test

    async def start_self_test(self, idu: IndoorUnit | str) -> None:
        """Start an indoor unit's diagnostic self-test (the app's "Run diagnostic test").

        The test takes up to 30 minutes, and the unit's room can't be heated or cooled
        meanwhile. Quilt (and the home's certified partner, if any) sees the results; the
        server returns none. Follow progress with ``IndoorUnit.is_under_test``.

        Observed live (2026-10-06): the unit entered ``HEALTH_CHECK`` within 15 s, with
        ``EXCLUSIVE`` coordination (it was alone on its outdoor unit), ran cooling and then
        heating (``state.hvac_state``), and returned to normal after about 20 minutes.
        ``test_state.test_phase`` stayed ``NONE`` throughout.
        """
        unit = await self._resolve_snapshot_item(
            idu, items=lambda snapshot: snapshot.indoor_units, kind="IndoorUnit"
        )
        await self._require_self_test().start(unit)
        self.invalidate_snapshot()

    async def cancel_self_test(self, idu: IndoorUnit | str) -> None:
        """Cancel a running self-test started with ``start_self_test``."""
        unit = await self._resolve_snapshot_item(
            idu, items=lambda snapshot: snapshot.indoor_units, kind="IndoorUnit"
        )
        await self._require_self_test().cancel(unit)
        self.invalidate_snapshot()

    # --- Schedules ---

    async def create_schedule_day(
        self,
        space_id: str,
        name: str,
        events: list[ScheduleEvent],
    ) -> ScheduleDay:
        """Create a new schedule day program from domain schedule events."""
        hds = self._require_hds()
        system_id = await self._resolve_system_id()
        return self._written(
            await hds.create_schedule_day(
                system_id=system_id,
                space_id=space_id,
                name=name,
                events=events,
            )
        )

    async def create_schedule_week(
        self,
        space_id: str,
        days: list[ScheduleWeekDay] | None = None,
    ) -> ScheduleWeek:
        """Create a new schedule week from domain weekday mappings."""
        hds = self._require_hds()
        system_id = await self._resolve_system_id()
        return self._written(
            await hds.create_schedule_week(
                system_id=system_id,
                space_id=space_id,
                days=days,
            )
        )

    async def update_schedule_week(
        self,
        schedule_week_id: str,
        space_id: str,
        days: list[ScheduleWeekDay],
    ) -> ScheduleWeek:
        """Update an existing schedule week with domain weekday mappings."""
        hds = self._require_hds()
        system_id = await self._resolve_system_id()
        return self._written(
            await hds.update_schedule_week(
                schedule_week_id=schedule_week_id,
                system_id=system_id,
                space_id=space_id,
                days=days,
            )
        )

    async def delete_schedule_day(self, schedule_day_id: str) -> None:
        """Delete a schedule day program."""
        await self._require_hds().delete_schedule_day(schedule_day_id)
        self.invalidate_snapshot()

    async def update_schedule_day(
        self,
        schedule_day_id: str,
        space_id: str,
        name: str | None = None,
        events: list[ScheduleEvent] | None = None,
    ) -> ScheduleDay:
        """Update an existing schedule day using domain schedule events."""
        hds = self._require_hds()
        system_id = await self._resolve_system_id()
        return self._written(
            await hds.update_schedule_day(
                schedule_day_id=schedule_day_id,
                system_id=system_id,
                space_id=space_id,
                name=name,
                events=events,
            )
        )

    async def delete_schedule_week(self, schedule_week_id: str) -> None:
        """Delete a schedule week."""
        await self._require_hds().delete_schedule_week(schedule_week_id)
        self.invalidate_snapshot()

    async def set_schedule_execution(self, paused: bool) -> None:
        """Globally pause or resume all schedules for the primary location.

        Args:
            paused: True to pause all schedules, False to resume.
        """
        hds = self._require_hds()
        snapshot = await self.get_snapshot()
        loc = snapshot.primary_location
        if loc is None:
            raise QuiltError("No location found for this system.")
        await hds.update_location_schedule_execution(
            location_id=loc.id,
            system_id=loc.system_id,
            paused=paused,
        )
        self.invalidate_snapshot()

    # --- Energy ---

    async def get_energy(
        self,
        start: datetime,
        end: datetime,
        system_id: str | None = None,
    ) -> list[SpaceEnergyMetrics]:
        """Fetch energy metrics for a time range."""
        sid = await self._resolve_system_id(system_id)
        return await self._require_sysinfo().get_energy_metrics(sid, start, end)

    # --- Telemetry cadence ---

    async def request_fast_updates(
        self,
        *,
        reason: FastUpdateReason = FastUpdateReason.USER_ACTIVITY,
        system_id: str | None = None,
    ) -> None:
        """Ask the cloud to raise the telemetry cadence for a system.

        Calls ``CommandService/RequestFastUpdates`` — the same lever the mobile
        app pulls when the user is active or a device's local mesh is degraded.
        The effect is a faster stream of state updates over the
        NotifierService stream; there is no return value.

        Args:
            reason: Why fast updates are being requested (default:
                ``USER_ACTIVITY``).
            system_id: Target system; defaults to the client's resolved system.
        """
        command = self._require_command()
        sid = await self._resolve_system_id(system_id)
        await command.request_fast_updates(sid, reason)

    # --- Streaming ---

    def stream(
        self,
        topics: list[str],
        *,
        max_reconnects: int = -1,
        reconnect_delay_s: float = 1.0,
        debounce_s: float = 0.0,
    ) -> NotifierStream:
        """Create a NotifierStream for real-time updates.

        Args:
            topics: List of topic strings to subscribe to
                    (e.g. ``["hds/space/<uuid>"]``).
            max_reconnects: Maximum automatic reconnects per disconnect. ``-1``
                means unlimited (the default).
            reconnect_delay_s: Initial back-off in seconds before reconnecting.
                Doubles on each attempt, capped at 60 s.
            debounce_s: Quiet period in seconds for coalescing updates by
                entity before dispatching the latest event. ``0.0`` disables
                debouncing.

        Returns a ``NotifierStream``.  Stream events are **sparse diffs** —
        always merge them into a snapshot via ``snapshot.apply_*`` before
        use; a raw stream entity has empty names/controls for any field the
        diff didn't carry.

        - **Background task** (for integrations)::

            snapshot = await client.get_snapshot()
            async with client.stream(snapshot.stream_topics()) as stream:
                stream.on_space_update(
                    lambda space: on_change(snapshot.apply_space(space))
                )
                # stream runs in background, do other work here
                await asyncio.sleep(3600)

        - **Blocking** (for CLI / scripts)::

            snapshot = await client.get_snapshot()
            s = client.stream(snapshot.stream_topics())
            s.on_space_update(lambda space: snapshot.apply_space(space))
            s.on_delete(snapshot.remove)  # deletions never reach the update callbacks
            await s.run_forever()
        """
        channel = self._require_channel()
        stream = NotifierStream.create(
            channel,
            topics,
            metadata_provider=lambda: auth_metadata(self),
            authenticate=self.refresh_token,
            max_reconnects=max_reconnects,
            reconnect_delay_s=reconnect_delay_s,
            debounce_s=debounce_s,
        )
        # Track for close(); drop references to streams that already stopped.
        self._streams = [s for s in self._streams if s.stream_state not in ("stopped", "error")]
        self._streams.append(stream)
        return stream

    # --- User ---

    async def get_current_user(self) -> User:
        """Get the currently authenticated user."""
        return await self._require_user_service().get_current_user()

    async def update_current_user(
        self,
        *,
        first_name: str,
        last_name: str,
        phone_number: str | None = None,
    ) -> User:
        """Update current user's first/last name and optional phone number."""
        return await self._require_user_service().update_current_user(
            first_name=first_name,
            last_name=last_name,
            phone_number=phone_number,
        )

    # --- Actions (HomeActionService) ---
    #
    # Each action applies to any mix of rooms, indoor units and the whole house in one call.
    # They return the server's ActionOutcome (``ok`` is False for a partial failure) and raise
    # QuiltActionError when the server reports the action failed.
    #
    # Targets follow the Quilt app: mode and temperatures address rooms; fan speed, fan angle
    # and light address indoor units (a room expands to its units; the server rejects a room
    # target for fan speed with INVALID_ARGUMENT, verified live 2026-10-06). "Whole house"
    # expands to every room or every indoor unit: the wire's system-wide target is not used,
    # because the app never sends it. Objects carry their home, so they reach it even when it
    # isn't the client's default one; IDs are taken to be in ``system_id`` or the default home.

    def _require_actions(self) -> ActionService:
        if self._actions is None:
            raise QuiltError("Client not connected. Call login() first.")
        return self._actions

    async def _submit(
        self,
        build: Callable[[list[Any]], Any],
        rooms: Iterable[Space | str],
        indoor_units: Iterable[IndoorUnit | str],
        whole_house: bool,
        system_id: str | None,
        *,
        per_unit: bool = False,
    ) -> ActionOutcome:
        rooms, indoor_units = list(rooms), list(indoor_units)
        # An action goes to one home: the one given, else the one its objects belong to.
        # An ID doesn't say which home it is in: without a system_id, it is the default one.
        homes = {"" if isinstance(x, str) else x.system_id for x in (*rooms, *indoor_units)}
        if system_id is not None:
            homes.add(system_id)
        elif "" in homes:
            homes.add(await self._resolve_system_id())
        homes.discard("")
        if len(homes) > 1:
            raise ValueError("An action applies to one home; these targets are in several.")
        home = next(iter(homes), None)
        sid = await self._resolve_system_id(home)
        room_ids = [r if isinstance(r, str) else r.id for r in rooms]
        unit_ids = [u if isinstance(u, str) else u.id for u in indoor_units]
        if whole_house or (per_unit and room_ids):
            # None for the client's own home, so its cached snapshot is used. The default isn't
            # looked up for this: it may not resolve, and another home doesn't need it.
            is_default = home is None or home == self._system_id
            snap = await self.get_snapshot(None if is_default else home)
            if per_unit:
                wanted = set(room_ids)
                unit_ids += [
                    u.id for u in snap.indoor_units if whole_house or u.space_id in wanted
                ]
                room_ids = []
            elif whole_house:
                room_ids = [r.id for r in snap.rooms]
        targets = _actions.build_targets(
            rooms=list(dict.fromkeys(room_ids)), indoor_units=list(dict.fromkeys(unit_ids))
        )
        outcome = await self._require_actions().submit(sid, build(targets))
        self.invalidate_snapshot()
        return outcome

    async def apply_mode(
        self,
        mode: ClimateMode | HVACMode,
        *,
        rooms: Iterable[Space | str] = (),
        indoor_units: Iterable[IndoorUnit | str] = (),
        whole_house: bool = False,
        system_id: str | None = None,
    ) -> ActionOutcome:
        """Set the mode of rooms, indoor units or the whole house.

        Accepts ``ClimateMode`` (including ``AWAY``) or the familiar ``HVACMode``
        (``STANDBY`` means off).

        As in the app, this also writes the mode into the comfort preset each room is on, so
        it comes back whenever that preset is applied again. ``set_space()`` changes only
        the room.
        """
        return await self._submit(
            lambda t: _actions.build_mode(t, mode), rooms, indoor_units, whole_house, system_id
        )

    async def apply_temperatures(
        self,
        *,
        heat_c: float | None = None,
        cool_c: float | None = None,
        rooms: Iterable[Space | str] = (),
        indoor_units: Iterable[IndoorUnit | str] = (),
        whole_house: bool = False,
        system_id: str | None = None,
    ) -> ActionOutcome:
        """Set heating and/or cooling setpoints (°C).

        As in the app, this also writes them into the comfort preset each room is on, so they
        come back whenever that preset is applied again. ``set_space()`` changes only the room.
        """
        return await self._submit(
            lambda t: _actions.build_temperatures(t, heat_c, cool_c),
            rooms,
            indoor_units,
            whole_house,
            system_id,
        )

    async def apply_fan_speed(
        self,
        speed: FanSpeed,
        *,
        rooms: Iterable[Space | str] = (),
        indoor_units: Iterable[IndoorUnit | str] = (),
        whole_house: bool = False,
        system_id: str | None = None,
    ) -> ActionOutcome:
        """Set the fan speed."""
        return await self._submit(
            lambda t: _actions.build_fan_speed(t, speed),
            rooms,
            indoor_units,
            whole_house,
            system_id,
            per_unit=True,
        )

    async def apply_fan_angle(
        self,
        angle: FanAngle,
        *,
        rooms: Iterable[Space | str] = (),
        indoor_units: Iterable[IndoorUnit | str] = (),
        whole_house: bool = False,
        system_id: str | None = None,
    ) -> ActionOutcome:
        """Set the louver position (``FanAngle.AUTO``, ``CEILING`` … ``FLOOR``)."""
        return await self._submit(
            lambda t: _actions.build_fan_angle(t, angle),
            rooms,
            indoor_units,
            whole_house,
            system_id,
            per_unit=True,
        )

    async def apply_light(
        self,
        *,
        on: bool | None = None,
        brightness_percent: float | None = None,
        color: LightPreset | RgbwColor | None = None,
        animation: LedAnimation | None = None,
        rooms: Iterable[Space | str] = (),
        indoor_units: Iterable[IndoorUnit | str] = (),
        whole_house: bool = False,
        system_id: str | None = None,
    ) -> ActionOutcome:
        """Set the indoor units' LED ring: power, brightness (0–100), colour and animation.

        ``color`` is a preset or a custom ``RgbwColor``. Settings you leave out are unchanged.
        """
        return await self._submit(
            lambda t: _actions.build_light(
                t, on=on, brightness_percent=brightness_percent, color=color, animation=animation
            ),
            rooms,
            indoor_units,
            whole_house,
            system_id,
            per_unit=True,
        )

    # --- Account (read-only) ---

    async def list_system_users(self, system_id: str | None = None) -> SystemUsers:
        """Administrators, members and pending invitations for the system."""
        sid = await self._resolve_system_id(system_id)
        return await self._require_account().list_system_users(sid)

    async def get_access_role(self, system_id: str | None = None) -> AccessRole:
        """The signed-in user's role in the system (admin or member)."""
        sid = await self._resolve_system_id(system_id)
        return await self._require_account().get_access_role(sid)

    async def list_pending_invitations(self) -> list[Invitation]:
        """Invitations the signed-in user has received and not yet answered."""
        return await self._require_account().list_pending_invitations()

    async def get_partner_details(self) -> PartnerDetails | None:
        """The installer partner the signed-in user belongs to, or None for homeowners."""
        return await self._require_account().get_partner_details()

    async def get_data_sharing(self, system_id: str | None = None) -> SystemDataSharing:
        """Whether the system shares its data with an installer partner."""
        sid = await self._resolve_system_id(system_id)
        return await self._require_account().get_data_sharing(sid)

    async def list_certified_partners(self, system_id: str | None = None) -> list[PartnerProfile]:
        """Certified installer partners for the system's location.

        Raises ``QuiltPreconditionError`` when the system has no address set.
        """
        sid = await self._resolve_system_id(system_id)
        return await self._require_account().list_certified_partners(sid)

    async def list_partner_organizations_for_address(
        self, postal_code: str, country_code: str
    ) -> list[PartnerProfile]:
        """Certified installer partners serving a postal code, without needing a system.

        The address-based counterpart of :meth:`list_certified_partners`, used during
        onboarding before a system exists. ``country_code`` is an ISO 3166-1 code such as
        ``"US"``.
        """
        return await self._require_account().list_partner_organizations_for_address(
            postal_code, country_code
        )

    async def list_user_tasks(self, system_id: str | None = None) -> list[UserTask]:
        """Tasks the app would prompt about for the system, such as data-sharing consent."""
        sid = await self._resolve_system_id(system_id)
        return await self._require_account().list_user_tasks(sid)

    async def get_user_attributes(self) -> UserAttributes:
        """Get current user's additional attributes."""
        return await self._require_user_service().get_user_attributes()

    async def patch_user_attributes(
        self,
        *,
        declared_user_type: DeclaredUserType,
    ) -> UserAttributes:
        """Patch current user's additional attributes."""
        return await self._require_user_service().patch_user_attributes(
            declared_user_type=declared_user_type,
        )

    # --- Lifecycle ---

    async def close(self) -> None:
        """Stop any live streams and close the gRPC channel."""
        streams, self._streams = self._streams, []
        for stream in streams:
            with contextlib.suppress(Exception):
                await stream.stop()
        if self._channel is not None:
            await self._channel.close()
            self._channel = None
        self._token = None
        self._hds = None
        self._sysinfo = None
        self._user_svc = None
        self._command = None
        self._account = None
        self._actions = None
        self._self_test = None
        self.invalidate_snapshot()  # or get_snapshot() would keep answering from the cache

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()
