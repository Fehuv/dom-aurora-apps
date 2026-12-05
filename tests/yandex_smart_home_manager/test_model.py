"""Exercise normalization for split schemas, stable IDs and cautious findings."""

import json
from copy import deepcopy

import pytest

from custom_components.yandex_smart_home_manager.audit import audit
from custom_components.yandex_smart_home_manager.const import (
    SOURCE_OAUTH,
    SOURCE_STATION,
)
from custom_components.yandex_smart_home_manager.model import (
    InventoryBuilder,
    RegistryIndex,
)
from custom_components.yandex_smart_home_manager.queries import QueryError, parse, read
from custom_components.yandex_smart_home_manager.values import stable_id


def by_source(snapshot, key):
    return {item["source_id"]: item for item in snapshot[key]}


def test_models_preserve_channel_identity_and_evidence(snapshot):
    devices = by_source(snapshot, "devices")
    alpha, beta = devices["test-relay-a"], devices["test-relay-b"]
    assert alpha["id"] != beta["id"]
    assert alpha["parent_id"] == beta["parent_id"] == devices["test-parent"]["id"]
    assert alpha["channel"] == "1"
    assert alpha["kind"] == beta["kind"] == "child_channel"
    assert alpha["ha"]["entity"]["entity_id"] == "switch.test_relay_a"
    assert beta["ha"]["entity"]["entity_id"] == "switch.test_relay_b"
    assert alpha["ha"]["confidence"] == beta["ha"]["confidence"] == "high"
    assert alpha["ha"]["entity"]["area_id"] == "test-area"
    assert devices["test-parent"]["hub_id"] == snapshot["hubs"][0]["id"]
    assert alpha["hub_id"] is None
    assert {
        alpha["availability"],
        beta["availability"],
        devices["test-relay-other"]["availability"],
        devices["test-key"]["availability"],
    } == {"online", "offline", "unknown", "no_data"}
    assert devices["test-key"]["kind"] == "virtual"
    assert devices["test-key"]["ha_presence"] == "absent"
    assert devices["test-leak"]["provider_id"] is None
    assert devices["test-leak"]["location_evidence"] == ["conflicting_household"]
    assert by_source(snapshot, "households")["home_shared"]["access"] == "guest"
    assert len({room["id"] for room in snapshot["rooms"]}) == 2


def test_audit_marks_conflicts_and_incomplete_dependencies(snapshot):
    findings, limited = audit(snapshot)
    codes = {finding["code"] for finding in findings}
    assert not limited
    assert {
        "scenario_conflict",
        "possible_scenario_conflict",
        "same_device_name",
        "location_mismatch",
        "possible_cross_provider_duplicate",
        "broken_scenario_dependency",
        "possibly_stale_virtual",
        "offline_device",
        "unresolved_group_members",
        "provider_unknown",
    } <= codes
    scenarios = by_source(snapshot, "scenarios")
    assert scenarios["test-station-service"]["station_service"] is True
    assert scenarios["test-station-service"]["coverage"] == "triggers_only"
    assert scenarios["test-summary"]["coverage"] == "summary_only"
    assert "scenario_details_incomplete" in snapshot["warnings"]
    assert snapshot["coverage"]["detailed_scenarios"] == 4
    assert snapshot["coverage"]["inventory_complete"]
    blob = json.dumps(snapshot)
    assert all(
        value not in blob
        for value in (
            "synthetic-private-marker",
            "do-not-export-marker",
            "dummy-private@example.invalid",
            "кмыел",
        )
    )


def test_pages_and_account_scopes_are_stable(cloud_fixture, ha_registry, snapshot):
    account = snapshot["account"]["id"]
    first = deepcopy(cloud_fixture)
    second = {"status": "ok", "devices": [first["devices"].pop()]}
    first["devices"].reverse()
    result = InventoryBuilder(account, SOURCE_OAUTH, ha_registry).build(
        [first, second], []
    )
    assert by_source(result, "devices") == by_source(snapshot, "devices")
    other = InventoryBuilder(
        stable_id("account", "other"), SOURCE_OAUTH, ha_registry
    ).build([cloud_fixture], [])
    assert {d["id"] for d in other["devices"]}.isdisjoint(
        d["id"] for d in result["devices"]
    )


def test_station_labels_do_not_create_unique_house_or_room_ids():
    result = InventoryBuilder(
        stable_id("account", "station"), SOURCE_STATION, RegistryIndex()
    ).build(
        [
            {
                "devices": [
                    {"id": "example-1", "house_name": "Дача", "room": "Зал"},
                    {"id": "example-2", "house_name": "Дача", "room": "Зал"},
                ],
                "scenarios": [],
            }
        ],
        [],
    )
    assert result["households"] == result["rooms"] == []
    assert len(result["devices"]) == 2
    assert all(
        d["reported_room_name"] == "Зал" and d["household_id"] is None
        for d in result["devices"]
    )
    assert not result["coverage"]["inventory_complete"]


def test_partial_and_nested_quasar_inventory(cloud_fixture):
    nested = {
        "households": [
            {
                "id": "home",
                "name": "Test",
                "all": [
                    {"id": "one", "name": "No model"},
                    {"name": "No id"},
                    "unexpected",
                ],
            }
        ],
        "scenarios": cloud_fixture["scenarios"],
    }
    result = InventoryBuilder(
        stable_id("account", "partial"), SOURCE_OAUTH, RegistryIndex()
    ).build(
        [nested],
        ["unsupported_pagination"],
    )
    assert result["devices"][0]["household_id"] == result["households"][0]["id"]
    assert {"invalid_devices_id", "unsupported_pagination", "rooms_missing"} <= set(
        result["warnings"]
    )
    codes = {finding["code"] for finding in audit(result)[0]}
    assert "unresolved_scenario_dependency" in codes
    assert "broken_scenario_dependency" not in codes


def test_shared_entity_does_not_confirm_channels(cloud_fixture, ha_registry, snapshot):
    cloud_fixture["devices"][2]["external_id"] = "switch.test_relay_a"
    result = InventoryBuilder(
        snapshot["account"]["id"], SOURCE_OAUTH, ha_registry
    ).build([cloud_fixture], [])
    records = by_source(result, "devices")
    assert records["test-relay-a"]["ha"]["confidence"] == "medium"
    assert records["test-relay-b"]["ha"]["confidence"] == "medium"
    assert records["test-relay-a"]["id"] != records["test-relay-b"]["id"]


class Runtime:
    def __init__(self, dataset):
        self.current = [dataset]

    def status(self):
        return {
            "id": "source_fixture",
            "read_at": "2026-01-01",
            "account_ids": [self.current[0]["account"]["id"]],
        }


def test_list_filters_and_consistent_pagination(snapshot):
    snapshot["findings"] = audit(snapshot)[0]
    runtimes = [Runtime(snapshot)]
    summary = read("inventory_summary", {}, runtimes)
    assert summary["counts"]["devices"] == 8
    assert summary["availability"] == {
        "online": 1,
        "offline": 2,
        "unknown": 1,
        "no_data": 4,
    }
    args = {"search": "реле", "source": SOURCE_OAUTH, "limit": 2}
    first = read("list_devices", parse("list_devices", args), runtimes)
    second = read(
        "list_devices",
        parse(
            "list_devices",
            {
                **args,
                "offset": first["next_offset"],
                "revision": first["revision"],
            },
        ),
        runtimes,
    )
    assert len(first["items"]) == len(second["items"]) == 2
    assert {d["id"] for d in first["items"]}.isdisjoint(
        d["id"] for d in second["items"]
    )
    device = by_source(snapshot, "devices")["test-relay-a"]
    assert (
        read("get_device", {"id": device["id"]}, runtimes)["item"]["scenario_count"]
        == 3
    )
    assert (
        len(read("inventory_summary", {"collection": "rooms"}, runtimes)["items"]) == 2
    )
    assert "actions" not in read("list_scenarios", {}, runtimes)["items"][0]
    assert "actions" in read("list_scenarios", {"detail": "full"}, runtimes)["items"][0]
    with pytest.raises(QueryError, match="snapshot_changed"):
        read("list_devices", {"revision": stable_id("revision", "other")}, runtimes)


@pytest.mark.parametrize(
    "operation,params,code",
    [
        ("list_devices", {"limit": 201}, "invalid_pagination"),
        ("list_devices", {"offset": -1}, "invalid_pagination"),
        ("list_devices", {"availability": "maybe"}, "invalid_filter"),
        ("get_scenario", {}, "missing_id"),
        ("get_device", {"id": "raw-device-id"}, "invalid_id"),
        ("refresh_inventory", {"url": "https://example.invalid"}, "invalid_parameters"),
        ("write", {}, "unknown_operation"),
    ],
)
def test_query_validation(operation, params, code):
    with pytest.raises(QueryError, match=code):
        parse(operation, params)
