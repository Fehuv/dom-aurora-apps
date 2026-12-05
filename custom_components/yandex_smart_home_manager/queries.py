"""Shared validation and bounded reads for services, HTTP and the panel."""

import re
from collections import Counter
from typing import Any

from .const import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, SOURCE_OAUTH, SOURCE_STATION
from .values import stable_id

COLLECTIONS = ("accounts", "households", "rooms", "providers", "hubs", "groups")
AVAILABILITY = ("online", "offline", "unknown", "no_data")
CONFIDENCES = ("high", "medium", "low")
_PAGING = {"offset", "limit", "revision", "account_id"}
_SEARCH = {"search", "source", *_PAGING}
OPERATIONS = {
    "inventory_summary": {"collection", *_PAGING},
    "list_devices": {
        *_SEARCH,
        "availability",
        "provider_id",
        "household_id",
        "room_id",
        "kind",
    },
    "get_device": {"id", "revision"},
    "list_scenarios": {*_SEARCH, "coverage", "scenario_type", "detail"},
    "get_scenario": {"id", "revision"},
    "audit": {*_SEARCH, "confidence", "code"},
    "refresh_inventory": {"source"},
}
_OPTIONS = {
    "source": (SOURCE_OAUTH, SOURCE_STATION),
    "availability": AVAILABILITY,
    "confidence": CONFIDENCES,
    "kind": ("physical", "virtual", "child_channel", "unknown"),
    "collection": COLLECTIONS,
    "coverage": (
        "summary_only",
        "triggers_only",
        "partial_dependencies",
        "dependencies_available",
    ),
    "scenario_type": ("regular", "station_service"),
    "detail": ("summary", "full"),
}
_ID = re.compile(r"[a-z_]+_[0-9a-f]{32}")


class QueryError(ValueError):
    """Return a short error with no user input."""


def parse(operation: str, data: dict) -> dict:
    """Validate filters and paging for all transports."""
    if operation not in OPERATIONS:
        raise QueryError("unknown_operation")
    if set(data) - OPERATIONS[operation]:
        raise QueryError("invalid_parameters")
    result = {}
    for key, value in data.items():
        if key in {"offset", "limit"}:
            minimum, maximum = (1, MAX_PAGE_SIZE) if key == "limit" else (0, 100_000)
            if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value):
                value = int(value)
            if type(value) is not int or not minimum <= value <= maximum:
                raise QueryError("invalid_pagination")
        elif key in _OPTIONS:
            if value not in _OPTIONS[key]:
                raise QueryError("invalid_filter")
        elif key in {"search", "code"}:
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120:
                raise QueryError("invalid_filter")
            value = value.strip().casefold()
        elif not isinstance(value, str) or not _ID.fullmatch(value):
            raise QueryError("invalid_id")
        result[key] = value
    if operation in {"get_device", "get_scenario"} and "id" not in result:
        raise QueryError("missing_id")
    if result.get("detail") == "full":
        result["limit"] = min(result.get("limit", 20), 20)
    return result


def page(items: list, filters: dict, revision: str) -> dict:
    """Return a bounded page with a snapshot revision for subsequent pages."""
    offset = filters.get("offset", 0)
    limit = filters.get("limit", DEFAULT_PAGE_SIZE)
    end = offset + limit
    return {
        "items": items[offset:end],
        "offset": offset,
        "limit": limit,
        "total": len(items),
        "next_offset": end if end < len(items) else None,
        "revision": revision,
    }


def _rows(snapshots: list[dict], collection: str) -> list:
    items = []
    for snapshot in snapshots:
        account = snapshot["account"]
        records = [account] if collection == "accounts" else snapshot[collection]
        rooms = (
            {item["id"]: item["name"] for item in snapshot["rooms"]}
            if collection == "devices"
            else {}
        )
        houses = (
            {item["id"]: item["name"] for item in snapshot["households"]}
            if collection == "devices"
            else {}
        )
        providers = (
            {item["id"]: item["name"] for item in snapshot["providers"]}
            if collection == "devices"
            else {}
        )
        for record in records:
            item = {**record, "account_id": account["id"], "source": account["source"]}
            if collection == "devices":
                item.update(
                    room_name=rooms.get(item["room_id"]) or item["reported_room_name"],
                    household_name=houses.get(item["household_id"])
                    or item["reported_household_name"],
                    provider_name=providers.get(item["provider_id"]),
                )
            items.append(item)
    return sorted(
        items,
        key=lambda item: (
            (item.get("name") or item.get("code") or "").casefold(),
            item["id"],
        ),
    )


def _matches(item: dict, filters: dict) -> bool:
    for key in (
        "source",
        "availability",
        "provider_id",
        "household_id",
        "room_id",
        "kind",
        "coverage",
        "confidence",
        "code",
    ):
        if key in filters and item.get(key) != filters[key]:
            return False
    if "scenario_type" in filters and item["station_service"] != (
        filters["scenario_type"] == "station_service"
    ):
        return False
    if "search" in filters:
        searchable = (
            "name",
            "source_id",
            "external_id",
            "room_name",
            "household_name",
            "provider_name",
            "model",
            "code",
        )
        return any(
            filters["search"] in (item.get(key) or "").casefold() for key in searchable
        )
    return True


def _scenario_summary(item: dict) -> dict:
    fields = ("triggers", "conditions", "actions", "references")
    return {
        **{key: value for key, value in item.items() if key not in fields},
        **{f"{key}_count": len(item[key]) for key in fields},
    }


def read(operation: str, filters: dict, runtimes: list) -> dict[str, Any]:
    """Answer an already validated read against a single coherent revision."""
    states = [runtime.status() for runtime in runtimes]
    snapshots = [item for runtime in runtimes for item in runtime.current]
    revision = stable_id(
        "revision", *sorted(f"{state['id']}:{state['read_at']}" for state in states)
    )
    if "revision" in filters and filters["revision"] != revision:
        raise QueryError("snapshot_changed")
    if account := filters.get("account_id"):
        snapshots = [item for item in snapshots if item["account"]["id"] == account]
    if operation == "inventory_summary":
        if collection := filters.get("collection"):
            return page(_rows(snapshots, collection), filters, revision)
        states = [
            state for state in states if not account or account in state["account_ids"]
        ]
        counts = {
            field: sum(len(item[field]) for item in snapshots)
            for field in (
                "devices",
                "households",
                "rooms",
                "providers",
                "hubs",
                "groups",
                "scenarios",
                "findings",
            )
        }
        counts["accounts"] = len(snapshots)
        available = Counter(
            device["availability"] for item in snapshots for device in item["devices"]
        )
        return {
            "revision": revision,
            "counts": counts,
            "availability": {key: available[key] for key in AVAILABILITY},
            "sources": states,
            "warnings": sorted(
                {warning for item in snapshots for warning in item["warnings"]}
            ),
            "capabilities": {
                "read_only": True,
                "cloud_writes": False,
                "scenario_execution": False,
                "live_quasar": False,
                "official_inventory": True,
                "station_cache": True,
                "scenario_details_available": sum(
                    item["coverage"]["detailed_scenarios"] for item in snapshots
                ),
                "paging_limit": MAX_PAGE_SIZE,
                "inventory_complete": bool(snapshots)
                and all(item["coverage"]["inventory_complete"] for item in snapshots),
                "scenario_list_complete": bool(snapshots)
                and all(
                    item["coverage"]["scenario_list_complete"] for item in snapshots
                ),
            },
        }
    collection = {
        "list_devices": "devices",
        "get_device": "devices",
        "list_scenarios": "scenarios",
        "get_scenario": "scenarios",
        "audit": "findings",
    }[operation]
    items = _rows(snapshots, collection)
    if operation in {"get_device", "get_scenario"}:
        for item in items:
            if item["id"] == filters["id"]:
                if operation == "get_device":
                    related = []
                    target_ids = {item["id"], *item["group_ids"]}
                    for dataset in snapshots:
                        if dataset["account"]["id"] != item["account_id"]:
                            continue
                        for scenario in dataset["scenarios"]:
                            if any(
                                ref["target_id"] in target_ids
                                for ref in scenario["references"]
                            ):
                                related.append(_scenario_summary(scenario))
                    item = {
                        **item,
                        "scenarios": related[:30],
                        "scenario_count": len(related),
                    }
                return {"item": item, "revision": revision}
        raise QueryError("record_not_found")
    items = [item for item in items if _matches(item, filters)]
    if operation == "list_scenarios" and filters.get("detail") != "full":
        items = [_scenario_summary(item) for item in items]
    return page(items, filters, revision)
