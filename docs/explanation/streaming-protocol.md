# The streaming protocol

This page explains why the streaming protocol is designed the way it is. For how-to guidance on using the stream, see [Stream real-time updates](../how-to/stream-updates.md).

---

## Why a bidirectional stream instead of polling or webhooks

The Quilt cloud uses `NotifierService.Subscribe`, a single bidirectional gRPC stream, to push real-time change events to clients. This choice over polling or webhooks reflects specific constraints:

**Why not polling?** Polling requires the client to decide on a frequency. Too slow: the client misses fast state changes (a temperature spike that triggered the system to act). Too fast: unnecessary traffic and server load. A well-tuned poll interval still introduces latency equal to the poll period. The stream delivers events within milliseconds of the state change.

**Why not webhooks?** Webhooks require the client to expose an HTTP endpoint. This adds significant operational burden: TLS termination, authentication, and a public IP or NAT traversal. A mobile app or embedded device cannot accept inbound connections at all. The gRPC stream is client-initiated: the client opens a connection to the server, not the other way around.

**Why bidirectional?** The server pushes events; the client sends subscription management messages (add/remove topics). Both happen on the same connection, which eliminates a separate subscription control RPC and simplifies the connection lifecycle.

---

## The topic model and why it's hierarchical

Topics follow the pattern `hds/<entity_type>/<entity_id>`. For example:

- `hds/space/98f9121d-aaaa-bbbb-cccc-123456789abc`
- `hds/indoor_unit/deadbeef-...`
- `hds/outdoor_unit/...`

The hierarchy is `hds` (Home Datastore) → entity type → entity ID. This design has two properties:

1. **Granular subscriptions.** A client can subscribe to exactly the entities it cares about, such as a single room, without receiving updates for unrelated entities.
2. **No server-side fan-out logic.** The server publishes events at the entity level. The subscription model is a simple set of topics. The server does not need to know what "living room + bedroom" means. It just delivers events for the requested IDs.

In practice, most clients subscribe to all topics for their system using `snapshot.stream_topics()`. The topic model exists to support future use cases where a client might subscribe to a subset.

---

## The wire format

Each `SubscribeResponse` carries one `SubscribeEvent` batch:

```text
SubscribeResponse { event = 1: SubscribeEvent {
  repeated NotifierEvent notifier_events = 1;   // data events
  repeated ControlEvent  control_events  = 2;   // subscription bookkeeping
  repeated SystemEvent   system_events   = 3;
}}
NotifierEvent { string topic = 1; google.protobuf.Any payload = 2; }
```

The `Any` is a standard one: its type URL is
`type.googleapis.com/core.protos.home_datastore.Notification` and its value is a
`Notification { notification_type, payload: HomeDatastoreObjectDiff, system_version }`. The
`HomeDatastoreObjectDiff` is a oneof holding exactly one changed entity (a `Space`, an
`IndoorUnit`, a `Controller`, and so on).

`NotifierStream._parse_event()` decodes this with the generated messages and builds the matching
model. Diffs for entity types the library does not model (automations, ducted zones, demand-response
events) arrive as `StreamEvent.raw_bytes`: the `Notification` bytes, ready for
`Notification.FromString()`.

The server answers every subscription `append` with a `ControlEvent` of type `TOPIC_APPENDED`.
The stream counts as connected, and `on_connected` runs, once the server has answered. A topic it
refuses (`PERMISSION_DENIED`, `INVALID_APPEND_TOPIC`) is logged as a warning, and a
`RECONNECT_REQUEST` makes the stream reconnect.
Earlier releases described these as "heartbeats" and parsed the stream byte by byte against a model
that was one nesting level off; the generated messages now match the wire exactly.

---

## Why sparse diffs

Stream notifications carry only the fields that changed. Each notification is a "sparse diff." A temperature update for a space will carry the new `state.ambient_temperature_c` but will not include `controls.hvac_mode` or `settings.name` because those did not change.

In proto3, absent fields deserialise to their default values: zero for numerics, empty string for strings, `None` for optional sub-messages, and enum `0` (which is `UNSPECIFIED` for most Quilt enums) for enum fields.

The server sends sparse diffs rather than full entity snapshots for efficiency: most state changes affect a single sub-field. Sending the full entity on every change would inflate traffic significantly for high-frequency sensors (temperature, humidity, radar presence) that update every few seconds.

For a discussion of how to merge sparse diffs correctly, see [Snapshot and stream data model](snapshot-and-stream.md).

---

## The reconnect state machine

When the stream connection drops for any reason, `NotifierStream` enters a reconnect loop. The state machine is:

```mermaid
stateDiagram-v2
    [*] --> Running
    Running --> Running: SubscribeResponse received
    Running --> Waiting: closed, silent or asked to reconnect && budget remains
    Running --> Fatal: closed, silent or asked to reconnect && budget exhausted
    Running --> Ended: stop() called
    Running --> RpcError: AioRpcError

    RpcError --> Refreshing: UNAUTHENTICATED && authenticate callback && budget remains
    Refreshing --> Waiting: refresh succeeded, or failed for a transient reason (e.g. network)
    Refreshing --> Fatal: credentials rejected (QuiltAuthError)

    RpcError --> Waiting: other error && budget remains
    RpcError --> Fatal: budget exhausted

    Waiting --> Running: sleep(backoff) then reconnect
    Ended --> [*]
    Fatal --> [*]
```

The back-off starts at `reconnect_delay_s` (default 1 second), doubles on each consecutive failed attempt with ±50% jitter, and caps at 60 seconds. Both the back-off and the `max_reconnects` budget reset once a connection stays healthy for a while, so routine server-side stream recycling never escalates reconnect latency. After a successful token refresh the stream reconnects immediately; if the server rejects the fresh token too, the next attempts wait for the back-off. The request queue is reset before each reconnect so the server receives a fresh subscription request with the full topic list. `on_connected` callbacks fire on every successful (re)connect — use them to re-fetch a snapshot, since events published while disconnected are lost.

The `UNAUTHENTICATED` path is special: the stream refreshes the token before waiting, because reconnecting immediately with a stale token would fail again. If the credentials are rejected (`QuiltAuthError`), the stream gives up with a `QuiltStreamError` rather than retrying with an invalid token. Any other refresh failure, such as the sign-in service being unreachable for a moment, is retried after the back-off within the `max_reconnects` budget.

The stream also reconnects in the same way when the server closes it without an error, asks for a reconnect, doesn't answer the subscription within 30 seconds (`const.RPC_TIMEOUT_S`), or stays silent for 11 minutes (`const.STREAM_SILENCE_LIMIT_S`). Devices report every 5 minutes, so that much silence usually means a broken stream. If every device is simply offline, the extra reconnect does no harm.

The `max_reconnects` budget controls how many times the loop can iterate. `-1` means unlimited. When the budget is exhausted, a `QuiltStreamError` is stored in `stream.error` and error callbacks are invoked.

---

## Why callbacks swallow exceptions

Exceptions raised inside stream callbacks are caught, logged with `logger.exception(...)`, and swallowed. They do not stop the stream.

This is the correct behaviour for a persistent integration. A callback processes one event. If that event triggers a bug in the callback (for example, a `KeyError` when looking up a room by ID), the correct response is to log the error and continue processing subsequent events, not to crash the entire integration.

The implication is that callback code must be defensive. Do not assume that a stream space has a temperature reading (`ambient_temperature_c` may be `None`). Do not assume that every space ID in the snapshot is still present after reconnects. Check for `None` and missing keys, and use the snapshot's `apply_*` methods to merge before accessing sub-fields.

Fatal stream errors (budget exhausted) are not swallowed. They are stored in `stream.error` and delivered to `on_error` callbacks, or re-raised from the stream's internal task if no error callbacks are registered.
