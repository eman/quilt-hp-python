"""Fields added to the wire format in app 1.0.35."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from quilt_hp._proto import quilt_hds_pb2 as hds
from quilt_hp._proto import quilt_services_pb2 as svc
from quilt_hp.models import (
    ControllerRemoteSensor,
    IndoorUnit,
    RemoteSensor,
    Space,
    SystemSnapshot,
)
from quilt_hp.services import account as account_service

T0 = 1_780_000_000
T1 = 1_780_000_600


def _roundtrip[M](msg: M) -> M:
    """Serialize and re-parse, as the notifier stream does."""
    fresh = type(msg)()
    fresh.ParseFromString(msg.SerializeToString())  # type: ignore[attr-defined]
    return fresh


def _snapshot() -> SystemSnapshot:
    return SystemSnapshot.from_proto(hds.HomeDatastoreSystem())


# ─── RemoteSensorState.measurement_changed_ts / sequence_number ──────────────


def _sensor_state(*, changed: int | None = T0, seq: int = 0) -> hds.RemoteSensorState:
    state = hds.RemoteSensorState(ambient_temperature_c=21.5, sequence_number=seq)
    state.updated_ts.FromSeconds(T1)
    if changed is not None:
        state.measurement_changed_ts.FromSeconds(changed)
    return state


def test_remote_sensor_reports_measurement_time_and_sequence() -> None:
    proto = _roundtrip(
        hds.RemoteSensor(
            header=hds.EntityMetadata(object_id="rs-1"),
            state=_sensor_state(seq=42),
        )
    )
    sensor = RemoteSensor.from_proto(proto)
    assert sensor.measurement_changed_at == datetime.fromtimestamp(T0, tz=UTC)
    assert sensor.sequence_number == 42


def test_controller_remote_sensor_reports_measurement_time_and_sequence() -> None:
    proto = _roundtrip(
        hds.ControllerRemoteSensor(
            header=hds.EntityMetadata(object_id="crs-1"),
            state=_sensor_state(seq=7),
        )
    )
    sensor = ControllerRemoteSensor.from_proto(proto)
    assert sensor.measurement_changed_at == datetime.fromtimestamp(T0, tz=UTC)
    assert sensor.sequence_number == 7


def test_sensor_fields_none_when_not_reported() -> None:
    sensor = RemoteSensor.from_proto(
        hds.RemoteSensor(
            header=hds.EntityMetadata(object_id="rs-1"),
            state=_sensor_state(changed=None),
        )
    )
    assert sensor.measurement_changed_at is None
    assert sensor.sequence_number is None


@pytest.mark.parametrize("kind", ["remote_sensor", "controller_remote_sensor"])
def test_apply_preserves_measurement_fields_when_state_absent(kind: str) -> None:
    model: Any = RemoteSensor if kind == "remote_sensor" else ControllerRemoteSensor
    proto_cls: Any = hds.RemoteSensor if kind == "remote_sensor" else hds.ControllerRemoteSensor
    apply = getattr(_snapshot(), f"apply_{kind}")
    header = hds.EntityMetadata(object_id="s-1")

    apply(model.from_proto(proto_cls(header=header, state=_sensor_state(seq=3))))
    merged = apply(model.from_proto(_roundtrip(proto_cls(header=header))))
    assert merged.measurement_changed_at == datetime.fromtimestamp(T0, tz=UTC)
    assert merged.sequence_number == 3


@pytest.mark.parametrize("kind", ["remote_sensor", "controller_remote_sensor"])
def test_new_reading_does_not_take_the_old_readings_measurement_fields(kind: str) -> None:
    model: Any = RemoteSensor if kind == "remote_sensor" else ControllerRemoteSensor
    proto_cls: Any = hds.RemoteSensor if kind == "remote_sensor" else hds.ControllerRemoteSensor
    apply = getattr(_snapshot(), f"apply_{kind}")
    header = hds.EntityMetadata(object_id="s-1")

    apply(model.from_proto(proto_cls(header=header, state=_sensor_state(seq=3))))
    new = hds.RemoteSensorState(ambient_temperature_c=25.0)
    merged = apply(model.from_proto(_roundtrip(proto_cls(header=header, state=new))))
    assert merged.ambient_temperature_c == 25.0
    assert merged.measurement_changed_at is None
    assert merged.sequence_number is None


# ─── SpaceOccupancy.occupancy_state_changed_ts ───────────────────────────────


def test_space_occupancy_state_changed_at() -> None:
    proto = hds.Space(header=hds.EntityMetadata(object_id="space-1"))
    proto.occupancy.occupancy_state = hds.OCCUPANCY_UNDETECTED
    proto.occupancy.updated_ts.FromSeconds(T1)
    proto.occupancy.occupancy_state_changed_ts.FromSeconds(T0)
    space = Space.from_proto(_roundtrip(proto))
    assert space.occupancy is not None
    assert space.occupancy.occupancy_state_changed_at == datetime.fromtimestamp(T0, tz=UTC)
    assert space.occupancy.updated_at == datetime.fromtimestamp(T1, tz=UTC)


def test_space_occupancy_state_changed_at_absent() -> None:
    proto = hds.Space(header=hds.EntityMetadata(object_id="space-1"))
    proto.occupancy.occupancy_state = hds.OCCUPANCY_DETECTED
    space = Space.from_proto(proto)
    assert space.occupancy is not None
    assert space.occupancy.occupancy_state_changed_at is None


# ─── IndoorUnitTestState.test_mode_changed_ts ────────────────────────────────


def test_indoor_unit_test_mode_changed_at() -> None:
    proto = hds.IndoorUnit(header=hds.EntityMetadata(object_id="idu-1"))
    proto.test_state.test_mode = hds.INDOOR_UNIT_TEST_MODE_INACTIVE
    proto.test_state.test_mode_changed_ts.FromSeconds(T0)
    idu = IndoorUnit.from_proto(_roundtrip(proto))
    assert idu.test_state is not None
    assert idu.test_state.test_mode_changed_at == datetime.fromtimestamp(T0, tz=UTC)


# ─── GetLoggedInUserPartnerDetailsResponse.partner_designation ───────────────


def _account(
    monkeypatch: pytest.MonkeyPatch, reply: svc.GetLoggedInUserPartnerDetailsResponse
) -> Any:
    stub = MagicMock(GetLoggedInUserPartnerDetails=AsyncMock(return_value=reply))
    for name in (
        "SystemUserServiceStub",
        "InvitationServiceStub",
        "PartnerServiceStub",
        "SystemInformationServiceStub",
        "UserTaskServiceStub",
    ):
        monkeypatch.setattr(account_service.svc_grpc, name, lambda _ch, _s=stub: _s)
    return account_service.AccountService(MagicMock())


_DETAILS = svc.PartnerDetails(partner_organization_id="org-1", partner_organization_name="HVAC Co")


async def test_partner_details_carries_designation_slug(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = svc.GetLoggedInUserPartnerDetailsResponse(
        partner_details=_DETAILS,
        partner_designation=svc.PartnerDesignationLink(designation_slug="hvac-co"),
    )
    partner = await _account(monkeypatch, reply).get_partner_details()
    assert partner is not None
    assert partner.designation_slug == "hvac-co"


async def test_partner_details_without_designation(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = svc.GetLoggedInUserPartnerDetailsResponse(partner_details=_DETAILS)
    partner = await _account(monkeypatch, reply).get_partner_details()
    assert partner is not None
    assert partner.designation_slug is None


# ─── Stub-only additions (no model yet): wire numbers match the app ──────────


def test_air_handling_unit_prototype_wire_numbers() -> None:
    terminals = hds.AirHandlingUnitPrototypeAccessoryTerminals(
        aux_heat_24v=hds.AIR_HANDLING_UNIT_PROTOTYPE_AUX_HEAT_EQUIPMENT_ELECTRIC_HEAT_KIT,
        accessory_dry=hds.AIR_HANDLING_UNIT_PROTOTYPE_ACCESSORY_DRY_EQUIPMENT_ELECTRONIC_AIR_CLEANER,
    )
    ahu = hds.AirHandlingUnit(
        prototype=hds.AirHandlingUnitPrototype(
            prototype_data=hds.AirHandlingUnitPrototypeData(accessory_terminals=terminals)
        )
    )
    # f5 (prototype) > f2 (prototype_data) > f1 (accessory_terminals) > f1=2, f9=2
    assert ahu.SerializeToString() == b"\x2a\x08\x12\x06\x0a\x04\x08\x02\x48\x02"
    assert hds.AirHandlingUnitFieldMask(include_prototype=True).SerializeToString() == b"\x28\x01"


def test_get_outdoor_unit_hardware_request_field_mask() -> None:
    req = hds.GetOutdoorUnitHardwareRequest(
        object_id="odu-hw-1",
        field_mask=hds.OutdoorUnitHardwareFieldMask(include_attributes=True),
    )
    assert req.SerializeToString().endswith(b"\x12\x02\x10\x01")
