# Changelog

## [Unreleased]

## [0.7.7] - 2026-12-30

Rooms no longer get stuck on their Away controls, and an old copy no longer replaces newer data.

### Fixed
- **A room no longer stays on its Away controls after it returns from Away.** The server can send
  the new controls with a header date from long before, so every later update and fetch looked older
  than the Away copy and was ignored. Edited presets, and names and other settings of rooms, indoor
  units and Dials, could stay outdated the same way. (#71)
- **A device whose clock is fast no longer freezes its own readings.** A report dated in the future
  outranked every later one, also after a refetch, until that date had passed. The device now also
  goes offline on time when it stops reporting (`state_received_at`), and an indoor unit no longer
  stays under test after its self-test has ended (`test_state_received_at`). Updates merged by
  `stream(debounce_s=...)` follow the same rule.
- Changes made through the library are dated to the fraction of a second. Dated in whole seconds,
  one could lose to another change made just before it.
- **An object deleted during a fetch no longer comes back, and one added meanwhile no longer
  disappears.** A late update can't bring back an object that was deleted before the fetch either.
- A late update or an overlapping fetch no longer undoes a newer change to the links between objects,
  such as the room an indoor unit belongs to, or to a remote sensor's `control_mode`.
- An indoor unit whose hardware was replaced no longer shows the old hardware's serial number, model
  and firmware beside the new `hardware_id`. They are None until the next fetch.
- A software update that finishes during a fetch no longer shows as pending again. (#74)

### Changed
- Stream updates to the controls, settings and relationships of rooms, devices and sensors are
  ordered by the date of the changed part itself, not the header's.
- Comfort settings, schedule days and weeks, locations and software updates are no longer compared
  by date. The update that arrives last wins, and a fetch replaces them, except that a software
  update that finished during the fetch stays finished.
- New fields say when a part was last changed: `settings_updated_at` on rooms, indoor units and
  Dials, `attributes_updated_at` on comfort settings, locations and software updates,
  `controls_updated_at` on locations and remote sensors, and `relationships_updated_at` on rooms,
  devices and remote sensors.
- A date from a fast clock is never taken to be later than when it was received, also once it has
  passed.
- `get_snapshot()` and `keep_newer_reports()` take the controls, settings and relationships of
  rooms, devices and sensors from the fetch, except what an update changed after the fetch began. A
  copy with a wrong date is thus corrected by the next fetch. Device reports are compared by date as
  before.

## [0.7.6] - 2026-12-19

The library starts faster and uses less memory without boto3, and the TUI's Devices screen no longer
leaks.

### Fixed
- **TUI: the Devices screen no longer uses more and more memory.** Every live update rebuilt the
  footer, and Textual keeps the replaced footer keys until the screen closes. The footer is now
  rebuilt only when a different kind of device is selected.

### Changed
- **boto3 is no longer a dependency.** Signing in and refreshing tokens need two unsigned Cognito
  requests, now sent over plain HTTPS. `import quilt_hp` is faster and uses less memory, a token
  refresh no longer builds an AWS client, and AWS profiles and config files have no effect.
  Retries, timeouts and proxy variables work as before, except that a proxy with an `https://`
  address is refused. Certificates come from the system and `certifi`, so `AWS_CA_BUNDLE` and
  `REQUESTS_CA_BUNDLE` are no longer read (`SSL_CERT_FILE` is).
  Code that relied on this library to install `boto3` must now depend on it itself.
- **TUI:** live updates on the Home and Devices screens rewrite only the table cells that changed,
  instead of the whole table.

## [0.7.5] - 2026-12-19

Setpoint placeholders are never sent as a room's or preset's target, changing a partial object no
longer erases its other settings, and streams recover from more sign-in problems.

### Fixed
- **Changing one setpoint of a room that is off no longer breaks turning it on.** A room in Standby
  stores 8 °C / 40 °C placeholders, which were replaced only while both were there. After setting
  just the heating setpoint, turning the room on in Cool targeted 40 °C (verified live); after
  setting just the cooling one, Heat targeted 8 °C. Each setpoint is now checked separately, also in
  a room that is already on, so one left with 8 °C gets a real heating setpoint at its next change.
- **Leaving Dry no longer targets 0 °C.** Dry has no setpoints and the server stores 0 for both, which
  was sent back when the room was switched to another mode, also by way of Off. The room now takes
  them from its Active preset, or 20 °C / 26 °C without one.
- **TUI:** changing a setpoint of a room that is off starts from 20 °C / 26 °C, not from the
  placeholders.
- **Actions reach the home their targets belong to.** `apply_mode()` and the other `apply_*` client
  methods sent a `Space` or `IndoorUnit` from another home to the client's default one. Targets in
  several homes now raise `ValueError`.
- **Normal operation is no longer reported as a fault.** A routine defrost, oil return, coil preheat
  and similar conditions were listed in `active_faults`, set `has_faults` and showed as a warning in
  the TUI. They are now only in `conditions`, and `quilt diagnostics` lists them as "also active".
  The new `IndoorUnitConditions.faults` has just the problems; `active` still has every condition.
- **Impossible setpoints raise `ValueError`.** `set_space()`, `update_comfort_setting()` and
  `apply_temperatures()` sent NaN, infinity or any other number; they now accept 8–40 °C.
  `quilt set --heat nan` reported success. In Auto, heating above 37.5 °C is refused too, since
  cooling is kept 2.5 °C above it. `set_space()` takes 0, which a preset stores for a setpoint its
  mode doesn't have, as not given.
- **Changing a preset no longer stores placeholders as targets.** `update_comfort_setting()` with a new
  mode saved an Off preset's 8 °C / 40 °C as they were. Placeholders now become 20 °C / 26 °C, and in
  Auto cooling is kept 2.5 °C above heating, as for a room.
- **CLI and TUI:** a mistyped `--home` or `--email` is no longer saved and used by later commands.
  They are remembered once they have worked, and `quilt login --home` reports an unknown home.
- **Changing a partial object no longer erases settings.** An object taken straight from a stream
  callback lacks the blocks that update left out. Passing it to `set_space()`,
  `set_space_settings()`, `set_indoor_unit()` or `set_indoor_unit_settings()` wrote placeholders
  over the real values, such as the room's name. The client now fetches the missing block first; the
  `HomeDatastoreService` methods raise `ValueError`.
- **A closed client no longer answers from its cache.** With `snapshot_ttl_s` set, `get_snapshot()`
  kept returning the cached snapshot after `close()`; it now raises `QuiltError`.
- **No second token refresh for a late rejection.** A call rejected with a token that had already been
  replaced refreshed the new one again. `TokenRefreshContext.rejected_token` now says which token
  was rejected. If the new one has expired too, as it can for a stream that stays open for hours,
  it is refreshed.
- **`unsubscribe()` removes a topic that was subscribed twice.** One copy stayed and came back on the
  next reconnect.
- **Signing in works with an `AWS_PROFILE` that doesn't exist.** It isn't needed and is now ignored;
  it raised a botocore exception. An AWS config file that can't be parsed raises
  `QuiltConnectionError`, which a running stream retries.
- **CLI:** a token file that isn't UTF-8 is moved aside like any other corrupt one, and a malformed
  entry, such as one with a non-numeric expiry, counts as not logged in. Both stopped every command,
  `quilt login` included.
- A custom token store that is empty and defines `__len__` is used; it was taken for no store at all.

### Added

- `missing_blocks` on `Space`, `IndoorUnit`, `OutdoorUnit`, `Controller`, `QuiltSmartModule`,
  `RemoteSensor` and `ControllerRemoteSensor`: the blocks the server's message left out.

### Changed

- `SystemSnapshot.apply_*` keeps an existing block only when the update left it out
  (`missing_blocks`), instead of guessing from empty values. A block that was sent is taken as it
  is, so a value that was cleared is now cleared in the snapshot too, also for a Dial's Wi-Fi. A
  room's or indoor unit's `controls` with nothing but a date count as left out.
- `QuiltSmartModule.controls_absent` is now a read-only property, and no longer an argument when
  creating one: use `missing_blocks`.
- `quilt set` no longer fetches the system again to find the room or unit it is about to change,
  except the unit when `--fan` is combined with another change.

## [0.7.4] - 2026-12-18

A mode change with `set_space()` keeps the room on a comfort preset with that mode, so the Quilt
app and the Dial show the mode the room is in.

### Fixed
- **A mode change with `set_space()` no longer leaves the room on a preset with another mode.**
  The Quilt app and the Dial show the mode of the comfort preset a room is linked to, so a room
  switched from Heat to Cool stayed on its Heat preset, and a room turned on from Off in 0.7.2 and
  earlier stayed on its Off preset, showing Off and impossible to turn off from the app or the
  Dial (homeassistant-quilt-hp#35). A room whose preset has another mode is now linked to its
  Active preset if that has the new mode, or else to no preset (verified live). Turning on from
  Off no longer links Active when its mode differs. Presets are not changed; `apply_mode()` still
  writes the mode into the preset, as the app does. A mode change now fetches the snapshot to find
  the room's presets; a space given by ID reuses the snapshot that resolves it.
  `HomeDatastoreService.update_space()` takes the room's presets as `presets=`.

## [0.7.3] - 2026-12-17

Reliability fixes for writes, stream updates and sign-in, checked against a live system; comfort
presets, schedules and locations now stream. Code that caught `botocore` errors from login or
token refresh should catch `QuiltConnectionError` instead.

### Fixed
- **A refetch or late stream update no longer undoes a newer change.** `get_snapshot()`,
  `keep_newer_reports()` and the `apply_*` methods already kept newer indoor unit and Dial
  telemetry. They now do the same for controls and settings (so a setpoint doesn't jump back),
  room temperature and occupancy, outdoor unit data, Smart Module sensors, remote sensors,
  Wi-Fi and mesh details, software updates, comfort presets, schedules and locations.
  Controls and settings are ordered by the new `controls_written_at` and `settings_written_at`,
  which the server sets, and controls then by `controls_updated_at`, because automatic changes may
  not advance the first. Timestamps now keep microseconds instead of whole seconds.
- **Changing one setting no longer resets others.** A write replaces a whole block of settings, and
  the library left some of its fields out. Changing the fan speed or louver dropped the light's
  explicit on/off state, editing a comfort preset dropped its louver setting, and other writes
  dropped the boost mode, room description, controller type, outdoor unit port, and the fan and
  louver settings of schedule events. They are now sent back unchanged.
- **Editing a schedule day no longer deletes its events.** `update_schedule_day()` deleted every
  event when only the name was given, and always deleted the day's light events. It now reads the
  stored day first and sends back what isn't being changed.
- **The stream recovers from more failures.** It now reconnects when the server closes it without an
  error (it used to stop without calling `on_error`), asks for a reconnect, doesn't answer the
  subscription within 30 seconds, or stays silent for 11 minutes
  (`const.STREAM_SILENCE_LIMIT_S`). Topics that the server refuses are logged as a warning.
- **`is_connected` and `on_connected` now wait for the server's answer.** They used to report a
  connection as soon as the call was opened. `stream_state` is `"connecting"` until then.
- **A value this version doesn't know no longer breaks parsing.** A new mode or state number from
  the server raised `ValueError`, which failed the whole `get_snapshot()` and lost stream updates.
  It now reads as `UNSPECIFIED`. Where the library writes the setting back (for example changing
  only a room's setpoint), it sends the original number, kept in new `unknown_*` fields such as
  `SpaceControls.unknown_hvac_mode`, so an unknown mode isn't erased.
- **Requests now time out after 30 seconds** (`const.RPC_TIMEOUT_S`) with `QuiltConnectionError`,
  instead of waiting forever for a server that never answers. A write that times out may still have
  been applied. The notifier stream is not affected.
- **A Dial sent with an empty `state` no longer reads 0 °C.** That means it is offline, so its
  readings are now `None` rather than 0, and a stream update like that marks the Dial offline
  (`Controller.state_empty`) instead of keeping the previous report time.
- **A partial stream update no longer resets mesh details.** Visible and expected device counts,
  reason and last session change on `Controller` and `QuiltSmartModule` went to 0 when an update
  left them out. They are `None` when never reported.
- A Dial update without Wi-Fi details no longer clears `wifi_bssid`, and a Smart Module's LED colour
  can change to 0.
- **Turning a room on from Standby no longer targets 8 °C or 40 °C.** A room in Standby stores those
  placeholder setpoints, and `set_space(room, mode=HEAT)` (also `quilt set` and the TUI's `m` key)
  sent them back as the new target. The room now takes the setpoints it isn't given from its Active
  preset, or 20 °C / 26 °C (`const.DEFAULT_HEAT_SETPOINT_C`, `DEFAULT_COOL_SETPOINT_C`) without
  one, and is linked to that preset.
- **With `snapshot_ttl_s`, a second change no longer undoes the first.** Writes by ID resolved the
  object from the cached snapshot, which the earlier write had made stale. Every write now clears
  the cache, and `invalidate_snapshot()` during a fetch is no longer undone when the fetch finishes.
- **`debounce_s` no longer loses updates.** Stream updates carry only the fields that changed, and
  debouncing kept only the last one for each object. Updates within the period are now merged.
- **A client without a `token_store` can refresh its token.** The refresh token was discarded, so
  the session ended when the IdToken expired after an hour. Tokens are now kept in memory
  (`MemoryTokenStore`).
- **The stream copes better with token refresh failures.** A refresh that fails for a transient
  reason (such as a network fault) is retried after the back-off instead of stopping the stream for
  good. Rejected credentials still stop it, now with a `QuiltStreamError`. If the server keeps
  rejecting freshly refreshed tokens, reconnects back off instead of retrying thousands of times a
  second.
- **A network fault during login or token refresh raises `QuiltConnectionError`**, not a raw
  `botocore` exception, and calls `on_refresh_failure`. So does Cognito throttling or failing
  (`TooManyRequestsException`, `InternalErrorException`, HTTP 429/5xx), which the stream now
  retries instead of stopping as if the credentials were rejected. It no longer falls back to asking for an
  OTP code, since the refresh token is still valid.
- **`home="Home"` picks the home named "Home"**, not the first one whose name contains it, such as
  "Beach Home".
- **Changing only a setpoint of a room in Standby keeps its preset**, such as Away. Only an explicit
  change to Standby clears it, as documented.
- **Setpoints given for Dry mode raise `ValueError`.** They were silently left out, and `quilt set`
  reported success.
- **`run_forever()` returns when `stop()` is called from another task**, instead of raising
  `CancelledError`.
- **Bluetooth connection, read and write failures raise `QuiltBluetoothError`**, as documented,
  instead of the underlying `bleak` or OS error.
- **CLI and TUI:** JSON output writes a missing (NaN) reading as `null` instead of invalid `NaN`;
  logging in with a different `--email` no longer keeps the previous account's home; `r` on the
  Home screen and stream recovery fetch fresh data instead of a snapshot up to 30 seconds old; a
  fixed louver position shows its name (e.g. "Down") instead of "0°" or "1°".
- **Comfort presets, schedules and locations now stream.** `stream_topics()` left them out and
  the stream didn't decode them, although the server sends each change (verified live). New
  `on_comfort_setting_update`, `on_schedule_day_update`, `on_schedule_week_update` and
  `on_location_update` callbacks, with matching `SystemSnapshot.apply_*` methods; deletions reach
  `on_delete` and `remove()`. The TUI follows them, and firmware-update progress too.
- **The docs now say that `apply_mode` and `apply_temperatures` also change the room's comfort
  preset**, as the app does (verified live), while `set_space()` changes only the room.
- **CLI:** `quilt schedules` shows an event that isn't linked to a preset by its mode and setpoint
  (e.g. "Heat 16.7°C") instead of "Unknown"; `quilt values` prints a missing compressor speed as
  `n/a` instead of `NoneHz`, and an indoor unit that has never reported its state as `n/a`
  instead of 0 °C (also `null` in JSON).
- **Docs:** the Home Assistant example called `on_disconnected()`, which doesn't exist, and the
  automation daemon compared modes with strings, so its warning never fired.

### Changed
- The docs now say that `fan_speed_setpoint_rpm` is 0 on auto, and that `light_brightness_percent`,
  `led_power_w` and `energy_total_j` can be misleading about the light.
- Requests now identify as app 1.0.35, the version the protos were last synced from, instead of
  1.0.26.

## [0.7.2] - 2026-12-16

Adds the fields introduced by Quilt app 1.0.35. No upgrade steps.

### Added
- **App 1.0.35 fields:** `RemoteSensor` / `ControllerRemoteSensor` `.measurement_changed_at` and
  `.sequence_number`; `SpaceOccupancy.occupancy_state_changed_at`;
  `IndoorUnitTestState.test_mode_changed_at`; and `PartnerDetails.designation_slug` (set by
  `get_partner_details()` only). Each is `None` until the server reports it.

### Changed
- Protos re-synced from app 1.0.35 (versionCode 287). New in the stubs: air-handler accessory wiring
  (`AirHandlingUnit.prototype` and its `AirHandlingUnitPrototype*` enums, plus
  `AirHandlingUnitFieldMask.include_prototype`), `OutdoorUnitHardwareFieldMask` on
  `GetOutdoorUnitHardwareRequest`, and the fields above. The app now calls
  `DeleteAirHandlingUnit`, `DeleteScheduleWeek` and `GetOutdoorUnitHardware`, which were already in
  the protos as server-side RPCs. No RPC or field was removed. The BLE control protocol is
  unchanged.

## [0.7.1] - 2026-12-16

A stream update that arrives late no longer replaces a newer device reading. No upgrade steps.

### Fixed
- **A late stream update could undo a newer report.** `apply_indoor_unit()` and `apply_controller()`
  took an update's telemetry even when the snapshot already held a later report, for example from a
  fetch that overtook it. Older reports are now ignored; settings and controls in the update still
  apply.

## [0.7.0] - 2026-12-16

Healthy indoor units and Dials no longer show as offline for a moment every 5 minutes, and
refetching a snapshot no longer undoes newer readings from the stream.

Upgrade notes: a device that stops reporting now takes up to 11 minutes to show as offline (it
was 5). Existing code gets both fixes without changes.

### Added
- **`SystemSnapshot.keep_newer_reports(previous)`** — keeps newer indoor unit and Dial reports from
  another snapshot. `get_snapshot()` applies it automatically (see Fixed); call it yourself only
  if updates can arrive between `get_snapshot()` returning and you swapping snapshots.
- `updated_at` on the indoor unit's `presence`, `occupancy`, `conditions`, `hvac_inputs`,
  `performance_data` and `performance_metrics`. Each is reported independently of `state`.
- `quilt_hp.const.DEVICE_ONLINE_WINDOW` — how long a device counts as online after its last report.

### Fixed
- **Healthy devices were briefly reported offline every 5 minutes.** An idle system reports state
  every 300 s, with reports up to about 8 s old on arrival, but `IndoorUnit.is_online` and
  `Controller.is_online` allowed only 5 minutes. They now allow 11, so one missed report is
  tolerated. This also affects `led_on`, `presence_detected` and `effective_occupancy_state`. A
  device that stops reporting now takes up to 11 minutes to show as offline.
- **A refetch could undo newer stream updates.** A `get_snapshot()` that overlapped a stream update
  could return the older device report, and the next one may be 5 minutes away. It now keeps newer
  reports merged into any snapshot from the same client that is still in use, also after
  `invalidate_snapshot()`.

## [0.6.1] - 2026-12-14

Bug fixes from a security review of the CLI, TUI and BLE client: `--output json` is valid JSON
again, names containing `[`/`]` no longer crash or garble the CLI and TUI, and the BLE client
handles malformed or late replies from a Dial safely. Also adds experimental BLE direct control
and an address-based partner lookup from app 1.0.34.

Upgrade notes: the `cli` extra now requires `textual>=4.0`.

### Added
- **`QuiltClient.list_partner_organizations_for_address(postal_code, country_code)`** — looks up
  certified installer partners by address without needing a system, the address-based counterpart
  of `list_certified_partners()`. The app added it in 1.0.34 for onboarding, before a system
  exists. Returns the same `PartnerProfile` list. Not verified against a live system.
- **`PartnerDetails.parent_organization_id`** — the parent organisation of a partner that is a
  sub-organisation of another (new proto field in app 1.0.34).
- **BLE direct control of a Dial** (`quilt_hp.bluetooth.BluetoothControlClient`, optional `ble`
  extra). Reads live climate/damper state and writes setpoint/mode/fan/power straight over
  Bluetooth with no cloud, mirroring the app's installer "Remote Control" tool added in 1.0.34.
  Includes `discover_dials()`, the `quilt_bluetooth_control.proto` messages, a `QuiltBluetoothError`
  exception, and typed models in `quilt_hp.models.bluetooth`. Install with
  `pip install "quilt-hp-python[ble]"`. See the how-to guide. **Reconstructed from the app and not
  yet verified against physical hardware** — treat it as experimental.

### Changed
- Protos re-synced from app 1.0.34 (versionCode 278). The cloud gRPC surface is unchanged from
  1.0.33 apart from the partner additions above; the update's other substantive work is the local
  BLE control path now implemented above, and firmware-side changes with no app footprint.

### Fixed
- **CLI `--output json` could emit invalid JSON.** It was printed through Rich, which soft-wraps
  long lines (inserting raw newlines inside string values when piped) and strips `[...]` it reads
  as markup. JSON now goes straight to stdout.
- **CLI summary output crashed or mangled names containing `[`/`]`.** Room, preset, schedule and
  device names, error messages and user arguments are now escaped before Rich renders them (a room
  named e.g. `Den [/]` raised `MarkupError`).
- **TUI crashed or mangled names containing `[`/`]`.** Dialog titles and questions, the room
  settings header, boot-error and OTP labels, and every toast notification interpolated room/Dial
  names or exception text into Textual markup. They now render as plain text.
- **BLE client hardening** (`BluetoothControlClient`): malformed payloads from a device raise
  `QuiltBluetoothError` instead of a raw `DecodeError` (and are dropped with a warning inside
  change notifications); an unknown action result no longer raises `ValueError`; concurrent
  actions are serialized so responses can't be matched to the wrong request; after an action
  times out or is cancelled the client refuses further actions until `connect()` resynchronizes
  (which drops the old link), so a late reply can't be taken as the next action's; `set_fan_speed`
  rejects a percent outside 0–100 and `set_temperatures` rejects NaN/infinity before writing.
- **`cli` extra now requires `textual>=4.0`** (was `>=0.80`). The TUI already used
  `Input(compact=...)` (Textual 4.0) and now uses `notify(markup=...)` (3.1); older releases
  installed but failed at runtime.
- **Config directory permissions.** `app_config_dir()` now tightens a pre-existing directory to
  `0700`; `mkdir(mode=...)` only applied when the directory was newly created.

## [0.6.0] - 2026-10-06

Write APIs, each verified against a live system (cancelling a self-test excepted):
whole-house and multi-room actions (mode, setpoints, fan, louver, light), Dial settings
(rename, temperature sensor) and the indoor-unit self-test; read-only account APIs; data the server sent that the library dropped (Dial display,
radar and light telemetry, Wi-Fi details, serials, creation dates); a redesigned TUI. Protos
were audited against app 1.0.33 and the live server.

Upgrade notes: offline Dials now report `is_online == False` (they reported online before);
`SoftwareUpdateInfo.state`/`status`/`progress_unit` are enums (they compare equal to the old
integers); several TUI keys changed (see Changed). The repository's history was rewritten on
2026-10-06 to remove household identifiers: re-clone, or `git fetch` and reset, any existing
checkout.

### Added
- **TUI controls for the new write APIs:** on the Devices screen, `t` runs (or cancels) an
  indoor unit's diagnostic self-test, `s` switches a Dial's temperature sensor and `n` renames a
  Dial, each asking first, with keys that don't apply to the selected device dimmed. On the
  Home screen, `O` turns every room off in one action. Device details show whether a self-test
  is running.
- **Indoor-unit self-test:** `QuiltClient.start_self_test()` and `cancel_self_test()` wrap
  `DiagnosticService`, the app's "Run diagnostic test" (since app 1.0.33). They identify the
  unit as the app does, by its own serial. The test takes up to 30 minutes and its results go
  to Quilt, not the caller; follow progress with `IndoorUnit.is_under_test`. Verified live: a
  run took about 20 minutes, cooling then heating, and left the room's settings unchanged.
- **Dial settings:** `QuiltClient.set_controller()` renames a Dial and/or switches the app's
  "Temperature sensor" setting (`uses_dial_temperature`: control the room to the Dial's
  reading, or to the indoor unit's own sensor). Verified against a live system. New
  `Controller.description` and `Controller.uses_dial_temperature`.
- **Actions:** `QuiltClient.apply_mode()`, `apply_temperatures()`, `apply_fan_speed()`,
  `apply_fan_angle()` and `apply_light()`, through the action API the Quilt app uses
  (`HomeActionService/SubmitAction`). One call changes any mix of rooms, indoor units or the
  whole house; lights take presets or a custom `RgbwColor`, and modes include `AWAY`. Each
  returns an `ActionOutcome` and raises the new `QuiltActionError` when the server reports a
  failure. New enums `ClimateMode`, `FanAngle` and `ActionResult`. Verified against a live
  system: fan speed, fan angle and light must address indoor units (rooms are expanded), and
  the wire's brightness field is a 0–1 fraction despite its name (the library takes 0–100).
- **Account (read-only):** `QuiltClient.list_system_users()`, `get_access_role()`,
  `list_pending_invitations()`, `get_partner_details()`, `get_data_sharing()`,
  `list_certified_partners()` and `list_user_tasks()`, with new models in
  `quilt_hp.models.account` (`SystemUsers`, `SystemUser`, `Invitation`, `PartnerDetails`,
  `PartnerProfile`, `SystemDataSharing`, `UserTask`, and the `AccessRole`,
  `DataSharingSetting`, `DataSharingState` and `UserTaskKind` enums). Each was checked
  against a live system; they never change anything.
- **`QuiltPreconditionError`** (a `QuiltError`), raised for gRPC `FAILED_PRECONDITION`, e.g.
  `list_certified_partners()` on a system with no address.
- **Hardware and creation details:** `IndoorUnit.unit_serial_number` (the unit's own
  `QN1-…` serial) and `smart_module_serial_number` (`QS1-…`, which is what `serial_number`
  has always held), `manufactured_at` on indoor units, outdoor units and Dials,
  `OutdoorUnit.port_count`, and `created_at` on rooms, indoor units, outdoor units, Dials and
  Smart Modules. They are kept when stream updates are merged.
- **Wi-Fi link details:** `WifiInfo.connection_state` (new `WifiConnectionState` enum),
  `noise_dbm`, `snr_db`, `rx_invalid_fragments`, `tx_excessive_retries` and `ipv6`, and
  `Controller.hosted_wifi` with the Dial's home-network link in full.
  `WifiInfo.connected` now follows the connection phase (`COMPLETED`), using the network
  name only when no phase is reported, and a Wi-Fi record is kept whenever the interface
  reports anything, so a disconnected or scanning Dial or Smart Module is no longer `None`.
- `QuiltSmartModule`, `WifiInfo` and `QsmSensors` are exported from `quilt_hp.models`.
- The TUI's Devices screen shows the indoor unit's own serial alongside its Smart Module's,
  manufacture dates, outdoor-unit port use and Wi-Fi signal-to-noise; `quilt info --output
  json` includes the serials, manufacture dates and port count.
- **TUI Energy screen** (`e` from Home): the whole house today by hour and over the last week,
  and each room's use today, yesterday, over 7 and 30 days, with its share of the house.
- **TUI help** (`?` anywhere): every key for every screen, generated from the screens' key
  bindings so it stays accurate.
- **[Use the terminal UI](docs/how-to/use-the-tui.md)**, a tour of every screen and key.
  Its screenshots are the render-test snapshots, kept in sync by
  `scripts/update_tui_screenshots.py` and checked by a test.
- **TUI Room screen, redesigned.** Five tabs, switched with `1`–`5`; `[` and `]` move to the
  previous or next room on the same tab.
  - *Overview*: the room's temperature and what it's doing, humidity, power, Dial state,
    occupancy with its auto-away timing, the active comfort setting and how it was set, and a
    **controls list** (mode, cool and heat setpoints, fan, louver, light): `↑`/`↓` choose,
    `←`/`→` change, `enter` types a setpoint. Today's hourly energy below.
  - *Climate*: air temperatures from each sensor, refrigerant pipes, humidity and dew point;
    the indoor unit's state, fan, power, capacity, COP, outdoor-unit share and only the
    conditions that are active; presence from each radar. `r` adds raw telemetry.
  - *Schedule*: the week as a grid (view only).
  - *Energy*: today, yesterday, 7 and 30 days, today by hour, and the last 14 days.
  - *Devices*: the room's indoor unit, Dial and outdoor unit with their details.
  - **Room settings** (`s`): auto-away timing, the Away temperatures, the presence sensor's
    detection range and mounting height, and the light's default brightness, as typed fields
    with an explicit Save. These replace the hidden `[ ] { }`, `ctrl`+arrow and `alt` keys.
- **TUI Home screen** (replaces the dashboard). A rooms table (temperature, humidity, target,
  what the room is doing, occupancy, today's energy, alerts), a summary of the selected room
  (dew point, fan, power, COP, outdoor-unit share, Dial display and radar), and a **Needs
  attention** panel listing offline devices, faults, tests in progress, firmware updates and
  paused schedules. `m` cycles the selected room's mode and `+`/`−` adjust the setpoint the
  mode uses (in Auto, the one nearer the room temperature) without opening the room.
- **TUI Devices screen** (replaces the System screen, `d` from Home). Every indoor unit, Dial,
  remote sensor and outdoor unit grouped by room, with online status (offline devices show how
  long ago they last reported, and no stale link data), Wi-Fi signal and mesh health,
  firmware and update progress. The selected device's details are shown below; `r` adds its
  raw telemetry (radar channels, light and accelerometer readings, board temperatures).
- **Typed enums for raw integers.** `IndoorUnitHvacInputs.ambient_temperature_source` is now
  an `AmbientTemperatureSource` (`DEFAULT` = the indoor unit's own sensor, `CONTROL` = the
  Dial). `SoftwareUpdateInfo.state`, `.status` and `.progress_unit` are now
  `SoftwareUpdateState` (`IDLE`, `DOWNLOADING`, `TRANSFERRING`, `INSTALLING`, `REBOOTING`),
  `SoftwareUpdateStatus` (`OK`, `UNKNOWN_ERROR`) and `SoftwareUpdateProgressUnit` (`PERCENT`,
  `BYTES`, `SECONDS`), with the values confirmed against the app. All are `IntEnum`s, so
  comparisons with integers keep working; values this release doesn't know become
  `UNSPECIFIED`. `SoftwareUpdateState.UNKNOWN` and `SoftwareUpdateStatus.UNKNOWN` remain as
  aliases of `UNSPECIFIED`.
- **TUI render tests.** Every screen is snapshot-tested at 100×30 and 160×45, rendered offline
  from a scrubbed capture of a real system (`tests/fixtures/system_snapshot.bin`).
- **Diagnostics view.** `QuiltClient.get_diagnostics()` and
  `SystemSnapshot.diagnostics()` return a new `SystemDiagnostics` — the
  installer-style diagnostic picture assembled from data the cloud API already
  returns on the indoor units: the per-IDU fault/condition matrix (including the
  outdoor-unit / refrigerant conditions surfaced through each IDU, e.g.
  `outdoor_unit_communication_error`, `defrost_cycle`, `oil_return`),
  refrigerant-circuit temperatures (coil / gas-pipe / liquid-pipe / inlet /
  outlet) and humidity, and per-unit power. New models `IndoorUnitDiagnostics`,
  `OutdoorUnitDiagnostics`, `SystemDiagnostics`, plus `IndoorUnitConditions.active`
  / `.states()` helpers. New CLI command `quilt diagnostics` (with `--faults-only`
  and `--output json`). The outdoor unit's own raw sensors (compressor Hz,
  pressures, discharge temp) remain withheld from the cloud plane and are flagged
  as such rather than reported.
- `QuiltClient.request_fast_updates(reason=..., system_id=...)` and the
  underlying `CommandService.request_fast_updates()` wrapper — calls the new
  `core.protos.home_datastore.CommandService/RequestFastUpdates` RPC to ask the
  cloud to raise a system's telemetry cadence. This is the same lever the Quilt
  mobile app pulls (new in app versionCode 255) when the user is active or a
  device's local mesh is degraded; the effect is a faster stream of updates over
  `NotifierStream`. New `FastUpdateReason` enum (`UNSPECIFIED`,
  `LOCAL_COMMS_UNHEALTHY`, `USER_ACTIVITY`) in `quilt_hp.models.enums`.
- **Dial display, radar and light telemetry on `Controller`**: `view_state`
  (`ControllerViewState`: SLEEP / GLANCE / ACTIVE / INTERACTING), `screen_brightness`,
  `radar_target_detected` / `radar_phase_detected` (the Dial's own mmWave radar, separate
  from the indoor unit's), `ambient_light_lux`, `orientation` (`ControllerOrientation`),
  `humidity_percent`, `power_w`, board temperatures and `accelerometer_raw`, plus the
  `display_on` and `presence_detected` properties. The server has always sent these; the old
  protos dropped them. Shown by `quilt values` and in `quilt info --output json`.
- The vendored protos (`quilt_hp._proto`) were audited against the Quilt app 1.0.33 and
  validated against the live server: every server response decodes with no unknown fields.
  New: `quilt_actions.proto` (`HomeActionService/SubmitAction`), `quilt_device_config.proto`
  (`DeviceConfigurationService`), IDU test/commissioning and climate state, demand-response,
  ducted-zone, air-handler and automation entities, and the notifier payload
  (`Notification` / `HomeDatastoreObjectDiff`). `HomeDatastoreService` now declares the full
  Get/Create/Update/Delete/List set the server implements for every entity (105 methods; the
  app uses 32); `core.protos.system.SystemService` likewise. `List*` requests take an
  AIP-160 filter such as `header.system_id="<uuid>"`.
  `scripts/sync_protos_from_parent.py` documents how the protos are refreshed.

- **Room occupancy:** `Space.occupancy` (`SpaceOccupancy`) and the `Space.occupancy_state`
  property: the room's own auto-away decision, the value its away/return setback acts on.
- **Outdoor-unit share:** `IndoorUnitPerformanceMetrics.odu_usage_fraction`, the share of the
  outdoor unit attributed to each indoor unit, for apportioning energy per room.
- **Indoor-unit climate:** `IndoorUnit.climate` (`IndoorUnitClimate`: inlet dew point, validity,
  calculated ambient) and the `IndoorUnit.dew_point_c` property.
- **Indoor-unit test state:** `IndoorUnit.test_state` (`IndoorUnitTestState` with the new
  `IndoorUnitTestMode` / `IndoorUnitTestCoordination` / `IndoorUnitTestPhase` enums),
  `IndoorUnitState.test_mode`, and the `IndoorUnit.effective_test_mode` / `is_under_test`
  properties (health check, commissioning), which use whichever of `test_state` and
  `state.test_mode` was updated more recently. `quilt diagnostics` shows dew point, outdoor-unit share and any active test;
  `quilt info --output json` includes all four.
- **Single-object fetches:** `QuiltClient.get_space` / `get_indoor_unit` / `get_outdoor_unit` /
  `get_controller` / `get_quilt_smart_module` / `get_comfort_setting` / `get_remote_sensor` /
  `get_controller_remote_sensor` / `get_schedule_day` / `get_schedule_week` /
  `get_software_update_info`, and per-system `list_*` on `HomeDatastoreService` (filtered
  server-side).
  They use Get/List RPCs the Quilt app never calls but the server implements; results lack
  hardware attributes, so merge them into a snapshot with `apply_*`.
- **Configuration version:** `SystemSnapshot.version` / `version_at` and
  `QuiltClient.get_system_version()` (a metadata-only fetch, ~14 bytes). The version advances on
  writes to controls, settings or configuration (including auto-away switching a comfort
  setting), not on telemetry, so it cheaply detects a snapshot whose configuration is stale.
- `NotifierStream.on_delete(callback)` and `SystemSnapshot.remove(kind, entity_id)`; `StreamEvent`
  gains `notification_type` (new `NotificationType` enum) and `system_version` (the server
  currently sends 0, so it is None in practice).

- **TUI shows the new telemetry.** Room detail: the Dial panel adds display state and brightness,
  radar presence, ambient light, humidity, power draw and main/power-board temperatures (the
  "PCB A / B" row is now labelled "Encoder / SoC"); the sensors panel adds dew point and an
  indoor-unit test indicator; Energy / Efficiency adds the outdoor-unit share. The System screen's
  Dials table adds Display, Radar and Light columns, and its header shows when the configuration
  last changed.
- **CLI.** `quilt info --output json` adds `version` / `version_at`, and per Dial `display_on`,
  `presence_detected` and the encoder, SoC, main-board and power-board temperatures; the `info`
  summary shows the configuration change time and each Dial's display state and offline status.
  `quilt values` adds `display_on`, `presence_detected` and `power_w`.

### Changed
- Development: requires twine 7 (`twine check` in twine 6 rejects the wheel's metadata 2.5).
- **TUI Room keys:** no more upper/lower-case pairs. `+`/`−` change the setpoint the mode uses
  (as on Home), `f` fan, `v` louver (was `l`), `l` light (was `L`), `s` settings. Control
  changes from Home and Room share one queue per room.
- **TUI keys:** `d` opens Devices (it toggled the theme; change the theme from the command
  palette, `ctrl+p`). The chosen theme is now remembered by name, so palette themes such as
  Nord survive a restart; older settings that only recorded light or dark still apply.
  Pausing schedules for the whole house moved from `p` on the Room and System screens to `P`
  on Home, and now asks for confirmation; `p` on the Room screen does nothing.
- **TUI controls:** quick repeated presses build on each other (two `+` presses from 24 °C
  reach 25 °C): presses for a room are applied one at a time, each from the result of the
  last. `+`/`−` do nothing in Dry, which has no setpoint the server accepts.
- The TUI moved from `quilt_hp/cli/tui.py` into a `quilt_hp/cli/tui/` package (one module per
  screen, plus formatting and view helpers) and is now type-checked and included in test
  coverage. `from quilt_hp.cli.tui import QuiltApp` is unchanged. `QuiltApp` accepts optional
  `client` and `settings_store` arguments for tests and embedding.

### Fixed
- `Controller.is_online` reported an offline Dial as online: the server sends an offline Dial
  with no state at all, and the library assumed "no timestamp" meant online. It now matches
  the app — no state report in the last 5 minutes means offline.
- The TUI's Devices screen labelled the Dial's temperature-sensor setting "Zone sensor"; it
  now says "Temperature sensor" and whether the Dial controls the room.
- The TUI's Devices screen and the models reference showed an indoor unit's Smart Module
  serial as the unit's serial. `docs/reference/models.md` also still showed
  `SoftwareUpdateInfo.state`, `status` and `progress_unit` as integers, and had no section
  for `QuiltSmartModule` or `WifiInfo`.
- **TUI:** an offline Dial's last display, radar and light readings were shown as current on
  the System screen and the room's Dial panel; they now read "⚠ offline 8 h".
- **TUI:** the hourly energy chart put today's usage under the wrong hour (leading idle hours
  rendered as spaces and were dropped) and its axis didn't match the bars. Bars and axis now
  share one grid, two columns per hour.
- **TUI:** rows without data showed internal widget ids as labels (`p-odu-freq`, `Wifi Ip`).
- **TUI:** values were parsed as Rich markup, so a room, device or Wi-Fi name containing
  `[…]` was mis-rendered; long values wrapped onto the next row instead of truncating.
- **TUI:** raw values reached the screen: "Ambient Source: 2" (now "Dial"), "Active (ACTIVE)"
  for comfort presets, "Safety Heating: Unspecified" (the device treats it as on; now
  "On (default)"). Standby and Fan schedule events showed the system's setpoint limits
  (8 °C / 40 °C) as if they were settings; events now show only the setpoints their mode uses.
- **TUI:** the dashboard's 60-second refresh method was named `_auto_refresh`, overriding a
  Textual internal of the same name.
- `quilt info --output json` reports software-update `state`, `status` and `progress_unit` as
  names instead of integers.
- Two tests used real device serial numbers; they now use test values.
- A comment on `WifiState.ssid` in `quilt_hds.proto` (and the generated stub docstring) named
  a real Wi-Fi network; it now just says "network name".
- `quilt info --output json` reported indoor-unit `occupancy_state` as a raw integer; it is now the
  enum name (`DETECTED`, `UNDETECTED`), matching spaces.
- `quilt info` / `quilt values` summaries printed unrounded floats (e.g. `25.73853302001953°C`);
  temperatures, humidity, power, light and brightness are now formatted.
- `docs/how-to/cli-scripting.md` documented commands and options that don't exist (`quilt
  snapshot`, `set-space`, `set-all-spaces`, `logout`, `energy --days`, JSON energy output) and
  JSON keys the CLI never emitted, and its Prometheus example piped JSON into a heredoc that
  replaced stdin. It is rewritten against the real CLI, and every example was run against a live
  system.
- `docs/reference/models.md` documented several dataclasses with fields that don't exist
  (`IndoorUnit.model_name`, `IndoorUnitState.target_temp_c`, `RemoteSensorState`, renamed
  `IndoorUnitSettings`/`IndoorUnitControls` fields) and omitted many real ones; every documented
  dataclass now matches the code.
- Deleted objects are no longer delivered as updates: `NotifierStream` ignored the notification
  type, so a DELETED event reached `on_*_update` callbacks and `snapshot.apply_*` re-added the
  object. Deletions (DELETED, and CHILD_DELETED, which carries the removed child on its parent's
  topic) now go only to `on_delete`, and cancel any pending debounced update for the object.
  `SystemSnapshot.remove` also ignores later `apply_*` calls for the removed object, so an update
  callback already in flight cannot re-add it. The TUI drops deleted objects from its snapshot.
- `Controller.is_online` now works: it read `ControllerState.updated_ts` from field 1, which the
  server never sends, so it always returned True. The timestamp is field 15. A Dial that has
  stopped reporting for 5 minutes now reads offline.
- `UserService.get_user_attributes()` always returned `DeclaredUserType.UNSPECIFIED`: the RPC
  wraps the attributes (`GetUserAttributesResponse{user_attributes}`), which the old proto
  did not model.
- `NotifierStream` now decodes events with the generated messages
  (`SubscribeResponse.event` → `NotifierEvent{topic, payload: Any}` → `Notification`; the Any
  type URL is `type.googleapis.com/core.protos.home_datastore.Notification`) instead of
  hand-parsing bytes against a schema that was one nesting level off. Callbacks and
  `StreamEvent` are unchanged; events for entity types without a model (e.g. automations)
  still arrive with `raw_bytes`, now the `Notification` bytes.

### Migration (raw `quilt_hp._proto` users only — the `quilt_hp.models` API is unchanged)
Field and enum-value names in the vendored protos now use the app's names. Wire format is
unchanged except where noted.

| Where | Old | New |
|---|---|---|
| `UpdateSpaceRequest` / `UpdateIndoorUnitRequest` | `diff` | `space` / `indoor_unit` |
| `Get*`/`Delete*` request ids | `id`, `remote_sensor_id`, `schedule_day_id`, `schedule_week_id`, ... | `object_id` |
| `SpaceState` | `setpoint_temperature_c` | `temperature_setpoint_c` |
| `IndoorUnitPresenceState` | `sensor0_presence` / `sensor1_presence` | `sensor_0_presence` / `sensor_1_presence` |
| `ControllerState` | `ambient_temperature_c`, `temperature_f3`/`f4`/`f5` | `sht4x_temperature_c`, `encoder_temperature_c`, `soc_temperature_c`, `calculated_ambient_temperature_c` |
| `ControllerState.updated_ts` | field 1 (never sent) | field 15 (**wire**) |
| `Controller` / `QuiltSmartModule` | `local_comms_status` | `local_comms_health` |
| `PartnerDetails` | `organization_id` / `organization_name` | `partner_organization_id` / `partner_organization_name` (+ `partner_tier`) |
| `OccupancyState` values | `OCCUPANCY_STATE_*` | `OCCUPANCY_*` |
| `LightState` / `LightAnimation` values | `LIGHT_STATE_*` / `LIGHT_ANIMATION_*` | `LED_STATE_*` / `INDOOR_UNIT_LED_ANIMATION_*` |
| `ConditionState` | one shared proto enum | one enum per condition field (e.g. `DefrostCycleState`), same 0/1/2 values; `quilt_hp.models.ConditionState` is unchanged |
| `SubscribeResponse` | `notifier_events`/`control_events`/`system_events` on the response | on `response.event`; `NotifierEvent.topic` is a string, `.payload` an `Any` (**wire layout clarified**) |
| `GetUserAttributes` | returned `UserAttributes` | returns `GetUserAttributesResponse` (**wire**) |
| `JoinPartnerOrganization` / `LeavePartnerOrganization` | `*Response` wrappers | `PartnerDetails` / `Empty` (**wire**) |
| `LedScheduleEvent` | fields 3–5 color/brightness/animation | `schedule_execution=3, led_state=4, led_brightness_percent=5, led_color_code=6, led_animation=7` (**wire**) |
| `Get{IndoorUnitHardware,ControllerHardware,QuiltSmartModule}Request.field_mask` | `google.protobuf.FieldMask` | per-entity `include_*` mask messages (**wire**) |
| `List*Request` | `filter = 1` | `filter = 2` (field 1 is ignored by the server) (**wire**) |
| `system.System` | `{ id = 1; created_ts = 2 }` | `{ EntityMetadata header = 1; ... }` (**wire**) |
| `DeviceType` (pairing) | CONTROLLER=5, ... | `DEVICE_TYPE_CONTROLLER=6`, renumbered from 4 up (**wire**) |
| `WifiScan`/`WifiConfiguration.security_type`; `DeviceConfigurationRequest.request_timestamp`/`device_configuration` | | `key_mgmt`; `request_ts` / `device_config` |
| `Address` | `address_line_1` / `address_line_2`, `region_code` | `address_line1` / `address_line2`, `state_province_region` |
| `Address` | `latitude`/`longitude` double; `geocode_source = 10`, `geocode_override = 11` | `float` (**wire**); `geocode_override = 10`, `raw_geocoded_response = 11`, `geocode_source = 12` (**wire**) |
| `GeocodeSource` enum | `GeocodeSource`, `GEOCODE_SOURCE_*` | `GeocodeService`, `GEOCODE_SERVICE_*` |
| `SetAddressResponse` | `bool success = 1` | empty message (success is a non-error status) |
| `SystemEvent` (notifier) | `type` | `system_event_type` |
| `core.protos.app.SystemService` | declared | removed: the server answers UNIMPLEMENTED (use `core.protos.system.SystemService`) |

## [0.5.7] - 2026-07-20

### Added
- `IndoorUnit.presence_detected` — realtime room presence as a single bool: True
  if either radar channel reports DETECTED (mirrors the vendor app's
  `combinedSensorPresence`), False if neither channel is DETECTED and at least one
  is UNDETECTED, None when the IDU is offline or the radar hasn't reported. This
  is the fast (seconds-latency) counterpart to the debounced
  `effective_occupancy_state` (auto-away decision, ~3 min to set / ~20 min to
  clear by default). ([#21])

### Changed
- Clarified presence/occupancy semantics throughout ([#21]):
  `IndoorUnitPresence.sensor0_presence`/`sensor1_presence` are the two detection
  channels of the IDU's single mm-wave radar (they move in lockstep in practice;
  channel semantics unconfirmed) — not two physical sensors. TUI labels renamed
  accordingly: "Radar L"/"Radar R" → "Radar ch 0"/"Radar ch 1", and "Occupancy" →
  "Occupancy (auto-away)". Docs: removed the phantom
  `IndoorUnitState.presence_detected` field from the model reference, documented
  the three-tier presence model (raw channels / realtime presence / derived
  occupancy), and fixed the Home Assistant guide, which previously mapped the
  *derived* occupancy state to an entity named "Presence".

[#21]: https://github.com/eman/quilt-hp-python/issues/21

## [0.5.6] - 2026-07-04

### Fixed
- **`LocalCommsStatus` fields were mislabeled** (previously guessed from limited
  captures). Corrected to the verified field semantics: field 2 `health` →
  `status`, field 3 `link_state` → `visible_devices_count`, field 4 `version` →
  `expected_devices_count`, field 5 `health_changed_ts` →
  `last_session_change_ts`, field 6 `connection_state` (int32) → `reason`
  (`LocalCommsHealthReason` enum). Decoding still worked by field number, but the
  model exposed wrong names/semantics and discarded the reason diagnostics.
  `QuiltSmartModule`/`Controller` now expose `local_comms_visible_devices`,
  `local_comms_expected_devices`, `local_comms_reason`, and
  `local_comms_last_session_change` (replacing `local_comms_link_state`,
  `local_comms_connection_state`, and `local_comms_version`).

### Added
- `IndoorUnit` now exposes `model_sku`, `serial_number`, and `firmware_version`,
  resolved from `HomeDatastoreSystem.indoor_unit_hardware` (previously discarded).
  This mirrors `OutdoorUnit` and `Controller` and lets downstream consumers (e.g.
  the Home Assistant integration) populate IDU device serial/firmware.
- CLI `set` command gained a `--fan` option (`AUTO`, `QUIET`, `LOW`, `MEDIUM`,
  `HIGH`, `BLAST`) that applies the chosen fan speed to every indoor unit in the
  target space.
- `SystemSnapshot.indoor_units_for_space()` returns all indoor units linked to a
  space (accepts a `Space` or space-ID string).
- `LocalCommsHealthReason` enum (12 values). `ZENOH_SESSION_DOWN`
  identifies the local mesh transport as **Eclipse Zenoh**, not NATS (port 7447
  is Zenoh's default).
- `IndoorUnitConditions.compressor_minimum_run_time` (proto field 13).
- Marked `SpaceSettings.safety_heating=9` confirmed (was "unconfirmed").

### CI
- Docs deploy workflow upgraded to the current Node 24 GitHub Pages actions
  (`configure-pages@v6`, `upload-pages-artifact@v4`, `deploy-pages@v5`),
  removing the deprecated Node 20 runtime path.
- Docs deploy now retries `deploy-pages` once on transient GitHub Pages backend
  failures, failing the job only if both attempts fail.

## [0.5.5] - 2026-07-03

## [0.5.4] - 2026-07-03

Fixes all findings from a full architecture/code/performance/bug-hunt evaluation.

### Critical

- **Proto3 absence detection never fired on real protos.** Truthiness and
  getattr-with-default checks always pass on generated messages (unset
  sub-messages return truthy default instances), so sparse stream diffs zeroed
  room state, IDU controls, sensor readings, and controller temperatures on
  merge. All model parsing now uses `HasField`-based helpers, and
  `SystemSnapshot.apply_*` preserves identity/relationship fields, controller
  temperatures, ODU telemetry, and QSM LED state. New test suite
  (`tests/test_models_real_proto_merge.py`) reproduces the notifier stream's
  serialize/parse path with real generated protos.
- **Transport UNAUTHENTICATED retry was dead code.** In `grpc.aio`, awaiting the
  interceptor continuation returns the call object; `AioRpcError` only surfaces
  when the call is awaited — so token refresh/retry never executed and clients
  broke permanently ~1h after token expiry. The interceptor now awaits the call
  and retries once. Tests updated to model real `grpc.aio` semantics.

### High

- Stream reconnect backoff/budget reset after a healthy connection (routine LB
  stream recycling no longer escalates to permanent 60s delays or kills the
  stream after N lifetime disconnects); non-gRPC failures reconnect and surface
  via `on_error` instead of dying silently; malformed events are skipped;
  jitter added; prompt reconnect after successful token refresh.
- `authenticate()` no longer returns a locally-unexpired token the server just
  rejected; rotated Cognito refresh tokens are persisted; expiry measured from
  token receipt.
- `grpc_call` passes `CancelledError` through untranslated (asyncio.timeout/
  cancellation semantics restored).
- TUI: fatal stream death now shows a disconnect indicator and auto-recovers;
  first-time users get an OTP modal; boot failures show an error screen
  instead of a stuck spinner.

### Medium / Low

- Unified error translation: all hds/user RPCs route through `grpc_call`;
  `UNAVAILABLE`/`DEADLINE_EXCEEDED` → `QuiltConnectionError` and `NOT_FOUND` →
  `QuiltNotFoundError` everywhere.
- Single-flight guards on token refresh and cold snapshot fetch;
  `get_system_id(home=...)` no longer poisons the default-system cache;
  `close()` stops tracked streams; duplicate authorization metadata
  eliminated.
- Stream API: `on_connected` callback, unsubscribe handles from all `on_*`
  registrations, `apply_software_update_info`, descriptor-derived wire-scan
  field numbers.
- CLI/TUI: app-owned snapshot (stacked screens no longer go stale), cursor
  preservation, setpoint bounds, energy period validation, app-level °C/°F,
  LED brightness restoration, 0.0 readings rendered correctly, token store
  corruption recovery + fsync + flock, config dir 0700, dead code removal.
- Docs: README no longer demonstrates raw-stream usage; stream/token types
  re-exported at package top level; stale OutdoorUnit/Controller reference
  listings corrected; contradictory proto comments fixed.

Intentionally unchanged: Python >= 3.14 floor and boto3 dependency (HA 2026.3+
runs Python 3.14).

## [0.5.3] - 2026-06-30

## [0.5.2] - 2026-06-30

### Fixed
- `_make_cognito_client()` now creates the boto3 client with EC2 instance
  metadata (IMDS) credential discovery disabled and explicit connect/read
  timeouts. On non-EC2 hosts (e.g., Home Assistant Yellow) the IMDS endpoint
  at 169.254.169.254 may accept TCP connections but never respond, causing the
  calling thread to block for the full OS-level TCP timeout — well beyond the
  20-second setup window — and triggering a spurious `ConfigEntryNotReady`.

## [0.5.1] - 2026-06-30

### Fixed
- `SpaceControls.display_setpoint_str()` — removed dead unreachable code in the
  fallback branch; `temperature_setpoint_c` is typed `float` so the `None`-guard
  lines were never executed (confirmed by coverage)
- `SystemSnapshot.apply_outdoor_unit()` — refactored to collect field patches into
  an `updates` dict and call `dataclasses.replace()` once, consistent with all other
  `apply_*` methods; previously called `replace()` twice in sequence, creating an
  unnecessary intermediate object
- `QuiltClient.close()` now sets `self._token = None`; previously left a stale token
  accessible via `get_current_token()` after the channel was closed

### Changed
- `invoke_refresh_callback` (formerly `_invoke_refresh_callback`) extracted from
  `transport.py` and `services/streaming.py` into a single shared implementation in
  `tokens.py`; the streaming copy lacked the `WeakKeyDictionary` signature cache,
  causing `inspect.signature()` to be called on every token-refresh event
- `FanSpeed.to_wire()` and `LouverAngle.to_wire()` now reference module-level
  constant dicts (`_FAN_SPEED_WIRE_MAP`, `_LOUVER_ANGLE_WIRE_MAP`) instead of
  re-allocating the mapping on every call
- `_id_variants()` moved from `models/system.py` into `models/_helpers.py` and
  reused by `lookup_hardware()`; eliminates duplicated ID-normalisation logic
- `QuiltClient.invalidate_snapshot()` log level changed from `WARNING` to `DEBUG`

## [0.5.0] - 2026-06-04

### Added protocol support
- `HVACMode.DRY = 8` — dehumidification mode; gate: `mobile_dry_mode_selection_enabled`. Fan non-interactive (QSM forces ~600 RPM). No user-configurable temperature setpoint; built-in temperature floor is server-side.
- `HVACState.DRY = 11`, `DRY_DEFERRED = 12`, `DRY_PREPARING = 13`
- `LocalCommsHealthStatus` enum (`UNSPECIFIED=0`, `HEALTHY=1`, `DEGRADED=2`, `OFFLINE=3`, `STARTING_UP=4`) — gate: `mobile_local_control_health_enabled`
- `QuiltSmartModule.local_comms_health` — extracted from new `LocalCommsStatus` nested message (proto field 8, subfield 2)
- `Controller.local_comms_health` — extracted from new `LocalCommsStatus` nested message (proto field 9, subfield 2)
- `LocalCommsStatus` proto message with `updated_ts`, `health`, `link_state`, `version`, `health_changed_ts`, `connection_state` subfields (fields 1–6; wire-confirmed)

### Changed
- `APP_VERSION` bumped to `1.0.26`
- `LocalCommsStatus` is a **nested message** (not a simple enum) on both QSM and Controller — the earlier inferred field type was incorrect; wire-confirmed via 2026-06-04 mitmproxy capture

## [0.4.0] - 2026-05-16

## [0.3.2] - 2026-05-19

### Added
- `LouverAngle.label` property and `__str__` with human-readable position names:
  `ANGLE1` → `"Horizontal"`, `ANGLE2` → `"Slightly Down"`, `ANGLE3` → `"Down"`,
  `ANGLE4` → `"Mostly Down"`, `ANGLE5` → `"Straight Down"`

## [0.3.1] - 2026-05-14

### Fixed
- `RST_STREAM with error code 0` (HTTP/2 `NO_ERROR`, a normal server-side graceful reset) is now logged at `DEBUG` instead of `WARNING` to reduce log noise
- `CANCELLED` (server closed the stream normally, e.g. keepalive timeout or server rotation) is now logged at `INFO` instead of `WARNING`
- `UNAUTHENTICATED` reconnects handled by the automatic token refresh are now logged at `INFO` instead of `WARNING`

## [0.3.0] - 2026-05-12

### Added
- `NotifierStream` health properties: `is_connected`, `last_event_at`, `stream_state`
- `NotifierStream` `debounce_s` parameter to coalesce rapid update bursts
- `MetricBucketStatus` enum exposed on `EnergyBucket.status` (was untyped `int`)
- `grpc_call()` context manager in `services` for consistent gRPC error translation and optional retry
- Structured `logging.getLogger(__name__)` across all modules (auth, client, transport, services, CLI)
- `QuiltStreamError` re-exported from the top-level `quilt_hp` package
- Shared model helpers (`_helpers.py`) for WiFi signal parsing and hardware lookup

### Changed
- `ScheduleEvent.hvac_mode` is now typed as `HVACMode` (was `int`)
- Token temp file created with `os.open(..., 0o600)` so permissions are secure from creation (no transient world-readable window)
- Signature cache in transport layer uses `weakref.WeakKeyDictionary` instead of `dict[int, bool]` — prevents unbounded growth and id-reuse bugs after GC
- `login()` clears the token cache so a re-login always fetches fresh credentials
- `_GrpcCallContext` avoids self-chaining when re-raising a `QuiltError` unchanged

### Fixed
- `EnergyBucket.has_missing_energy_value` now treats `None` (absent proto field) as missing, not just `NaN`; prevents `TypeError` in `SpaceEnergyMetrics.total_kwh`
- `MetricBucketStatus()` conversion in `get_energy_metrics` catches `ValueError` for unknown server values and falls back to `UNSPECIFIED` instead of raising
- `WeakKeyDictionary.get()` for the refresh-callback signature cache is now guarded against `TypeError` for non-weakrefable callables
- AUTO mode setpoint deadband clamp now runs before setpoint selection, ensuring the correct (clamped) value is sent to the device
- CLI settings `bool` coercion uses `isinstance(v, bool)` to avoid `bool("false") == True`
- Zero-value proto3 fields (0 °C temperature, 0 dBm WiFi signal, 0% humidity) are now preserved instead of being dropped as falsy
- `NotifierStream` reconnect subscription is now protected by an `asyncio.Lock` to prevent concurrent subscribe/reconnect races
- CLI enum lookups raise a clear error showing valid options on invalid input
- `auth.py` narrows broad `except Exception` to `except (QuiltAuthError, ClientError)` to avoid swallowing unexpected errors

## [0.2.2] - 2026-05-11

### Fixed
- Corrected mapping of outdoor units to indoor units in SystemSnapshot
- Fixed TUI interaction issues with button handling and bindings

## [0.2.1] - 2026-05-10

### Fixed
- Restored CI/release quality-gate stability by applying required `ruff format`
  updates in model files.

## [0.2.0] - 2026-05-10

## [0.1.4] - 2026-05-08

### Fixed
- `boto3.client()` was called synchronously inside async functions, causing a
  blocking HTTP request to the EC2 instance metadata service (IMDS) at
  `169.254.169.254` during credential resolution. This manifested as an
  `HTTPClientError` in Home Assistant's async event loop. The client is now
  created via `loop.run_in_executor()` like the subsequent API calls.

## [0.1.3] - 2026-05-08

### Fixed
- Regenerated gRPC stubs with `grpcio-tools==1.78.0` so the library works
  inside Home Assistant, which hard-pins `grpcio==1.78.0` in its package
  constraints. Previously the stubs were generated with 1.80.0 and raised
  `RuntimeError` at import time on older grpcio versions.

## [0.1.2] - 2026-05-08

## [0.1.1] - 2026-05-08

## [0.1.0]

### Added
- GitHub Actions release automation for SemVer tags (`vX.Y.Z`) that enforces quality gates, creates a GitHub Release, and publishes distribution artifacts to PyPI via trusted publishing
- Initial async client for Quilt cloud gRPC API
- Cognito OTP authentication with token caching
- HomeDatastoreService: spaces, indoor units, comfort settings, schedules
- SystemInformationService: system listing, energy metrics
- NotifierService: real-time streaming subscriptions
- CLI for interactive use (`quilt` command)
