"""Normalize inventory data while preserving source identity and coverage."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from .const import MAX_ROWS, SOURCE_STATION
from .scenarios import normalize_scenarios
from .values import identifier, label, obj, refs, rows, stable_id

_COLLECTIONS = (
    "households",
    "rooms",
    "devices",
    "groups",
    "providers",
    "hubs",
    "scenarios",
)


def _availability(raw: dict) -> str:
    status = obj(raw.get("status_info"))
    state = raw.get("state")
    availability = (
        status.get("status"),
        status.get("status_code"),
        status.get("code"),
        state,
    )
    normalized = {v.casefold() for v in availability if isinstance(v, str)}
    if raw.get("online") is False or normalized & {
        "offline",
        "unreachable",
        "unavailable",
        "device_unreachable",
    }:
        return "offline"
    if normalized & {"no_data", "not_reported"}:
        return "no_data"
    if raw.get("online") is True or normalized & {"online", "available"}:
        return "online"
    if "state" in raw or "status_info" in raw or isinstance(raw.get("online"), bool):
        return "unknown"
    if any(
        "state" in item
        for item in map(
            obj, rows(raw.get("capabilities")) + rows(raw.get("properties"))
        )
    ):
        return "unknown"
    return "no_data"


def _device_info(raw: dict) -> dict:
    info = obj(obj(raw.get("parameters")).get("device_info")) | obj(
        raw.get("device_info")
    )
    return {
        "manufacturer": label(info.get("manufacturer")),
        "model": label(info.get("model")),
    }


@dataclass
class RegistryIndex:
    """Narrow projection of HA registries. It contains no states or credentials."""

    active_entities: set[str] = field(default_factory=set)
    entities: dict[str, dict] = field(default_factory=dict)
    by_unique: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))
    by_model: dict[str, list[dict]] = field(default_factory=lambda: defaultdict(list))

    def add(self, entity: dict, unique_id: str | None) -> None:
        self.entities[entity["entity_id"]] = entity
        if unique_id:
            self.by_unique[unique_id].append(entity)
        if model := entity.get("model"):
            self.by_model[model.casefold()].append(entity)

    def match(self, device: dict) -> dict:
        external = device["external_id"]
        exact = self.entities.get(external)
        if exact:
            return {
                "confidence": "high" if device["provider_is_ha"] else "medium",
                "reason": "external_entity_id_with_ha_provider"
                if device["provider_is_ha"]
                else "external_entity_id",
                "entity": exact,
            }
        if external:
            by_unique = self.by_unique.get(external, [])
            model = device["model"]
            evidence = [
                candidate
                for candidate in by_unique
                if (device["provider_is_ha"] and len(by_unique) == 1)
                or (
                    model
                    and candidate.get("model")
                    and model.casefold() == candidate["model"].casefold()
                )
            ]
            if len(evidence) == 1:
                return {
                    "confidence": "high",
                    "reason": "external_unique_id_with_metadata",
                    "entity": evidence[0],
                }
        model = device["model"]
        maker = device["manufacturer"]
        if model and maker:
            possible = [
                candidate["entity_id"]
                for candidate in self.by_model.get(model.casefold(), [])
                if maker.casefold() == (candidate.get("manufacturer") or "").casefold()
            ]
            if possible:
                return {
                    "confidence": "low",
                    "reason": "manufacturer_and_model_only",
                    "candidate_count": len(possible),
                    "candidate_entity_ids": possible[:10],
                }
        return {"confidence": "none", "reason": "no_reliable_identifier"}


def _with_households(page: dict) -> dict:
    """Handle nested Quasar-style household arrays as well as official flat arrays."""
    result = {key: list(rows(page.get(key))) for key in _COLLECTIONS}
    for household in map(obj, result["households"]):
        house_id = identifier(household.get("id"))
        for key in ("rooms", "groups", "hubs", "devices"):
            children = rows(household.get(key))
            if key == "devices":
                children = children or rows(household.get("all"))
            result[key].extend(
                {**item, "household_id": item.get("household_id") or house_id}
                for item in children
                if isinstance(item, dict)
            )
    return result


class InventoryBuilder:
    """Build account-scoped relationships and warnings from source pages."""

    def __init__(self, account: str, source: str, registry: RegistryIndex):
        self.account = account
        self.source = source
        self.registry = registry
        self.warnings = set()
        self.tables = {key: {} for key in _COLLECTIONS}
        self.room_members = defaultdict(list)

    def build(self, pages: list[dict], warnings: list[str]) -> dict:
        self.warnings.update(warnings)
        raw_tables = {key: {} for key in _COLLECTIONS}
        seen_collections = set()
        for page in pages:
            seen_collections.update(
                key for key in _COLLECTIONS if isinstance(page.get(key), list)
            )
            for kind, entries in _with_households(page).items():
                for raw in map(obj, entries):
                    key = identifier(raw.get("id"))
                    if key is None:
                        self.warnings.add(f"invalid_{kind}_id")
                    elif key in raw_tables[kind]:
                        if raw_tables[kind][key] != raw:
                            self.warnings.add(f"repeated_{kind}_id")
                        raw_tables[kind][key] = {
                            **raw_tables[kind][key],
                            **{k: v for k, v in raw.items() if v is not None},
                        }
                    else:
                        raw_tables[kind][key] = raw
        if sum(map(len, raw_tables.values())) > MAX_ROWS:
            raise ValueError("row_limit")
        if "devices" not in seen_collections and (
            not raw_tables["households"]
            or not all(
                isinstance(raw.get("all"), list) or isinstance(raw.get("devices"), list)
                for raw in raw_tables["households"].values()
            )
        ):
            self.warnings.add("devices_missing")
        for kind in ("households", "rooms", "groups", "scenarios"):
            if kind not in seen_collections:
                self.warnings.add(f"{kind}_missing")
        for kind in ("households", "rooms", "providers", "hubs", "groups", "devices"):
            for key, raw in raw_tables[kind].items():
                getattr(self, f"_add_{kind}")(key, raw)
        self._link_devices()
        targets = {
            "device": {key: item["id"] for key, item in self.tables["devices"].items()},
            "group": {key: item["id"] for key, item in self.tables["groups"].items()},
            "scenario": {
                key: stable_id("scenario", self.account, key)
                for key in raw_tables["scenarios"]
            },
        }
        scenarios, warnings = normalize_scenarios(
            raw_tables["scenarios"], targets, self._record
        )
        self.tables["scenarios"] = scenarios
        self.warnings.update(warnings)
        if self.source == SOURCE_STATION:
            self.warnings.add("station_cache_unverified")
        if any(s["coverage"] != "dependencies_available" for s in scenarios.values()):
            self.warnings.add("scenario_details_incomplete")
        return {
            "account": {
                "id": self.account,
                "name": f"Аккаунт {self.account[-6:]}",
                "source": self.source,
            },
            **{
                key: sorted(
                    table.values(),
                    key=lambda item: ((item["name"] or "").casefold(), item["id"]),
                )
                for key, table in self.tables.items()
            },
            "warnings": sorted(self.warnings),
            "coverage": {
                "inventory_complete": not any(
                    warning not in {"scenario_details_incomplete", "scenarios_missing"}
                    for warning in self.warnings
                ),
                "scenario_list_complete": not (
                    {
                        "scenarios_missing",
                        "unsupported_pagination",
                        "page_limit",
                        "pagination_loop",
                        "station_cache_unverified",
                        "invalid_scenarios_id",
                        "repeated_scenarios_id",
                    }
                    & self.warnings
                ),
                "detailed_scenarios": sum(
                    s["coverage"] == "dependencies_available"
                    for s in scenarios.values()
                ),
            },
        }

    def _record(self, kind: str, key: str, name: Any) -> dict:
        return {
            "id": stable_id(kind, self.account, key),
            "source_id": key,
            "name": label(name),
        }

    def _house(self, key: str | None, name: str | None = None) -> dict | None:
        if key and key not in self.tables["households"]:
            self.tables["households"][key] = {
                **self._record("household", key, name),
                "identity": "source_id" if name else "id_only",
                "access": "unknown",
                "is_owner": None,
            }
        return self.tables["households"].get(key)

    def _add_households(self, key: str, raw: dict) -> None:
        sharing = obj(raw.get("sharing_info"))
        access = (
            identifier(raw.get("access"))
            or identifier(raw.get("role"))
            or identifier(sharing.get("role"))
        )
        owner = raw.get("is_owner", sharing.get("is_owner"))
        self.tables["households"][key] = {
            **self._record("household", key, raw.get("name")),
            "identity": "source_id",
            "access": access or ("shared" if "sharing_info" in raw else "unknown"),
            "is_owner": owner
            if type(owner) is bool
            else (True if access == "owner" else None),
        }

    def _add_rooms(self, key: str, raw: dict) -> None:
        house = self._house(identifier(raw.get("household_id")))
        self.tables["rooms"][key] = {
            **self._record("room", key, raw.get("name")),
            "identity": "source_id",
            "household_id": house["id"] if house else None,
        }
        for member in refs(raw.get("devices")):
            self.room_members[member].append(key)

    def _add_providers(self, key: str, raw: dict) -> None:
        kind = identifier(raw.get("type")) or identifier(raw.get("integration"))
        self.tables["providers"][key] = {
            **self._record("provider", key, raw.get("name")),
            "integration": kind,
            "evidence": "provider_metadata",
        }

    def _add_hubs(self, key: str, raw: dict) -> None:
        self.tables["hubs"][key] = {
            **self._record("hub", key, raw.get("name")),
            **_device_info(raw),
            "evidence": "source_hub_record",
        }

    def _add_groups(self, key: str, raw: dict) -> None:
        house = self._house(identifier(raw.get("household_id")))
        self.tables["groups"][key] = {
            **self._record("group", key, raw.get("name")),
            "household_id": house["id"] if house else None,
            "member_source_ids": refs(raw.get("devices", raw.get("members"))),
        }

    def _room(self, raw: dict, key: str) -> tuple[dict | None, list[str], str | None]:
        room = raw.get("room")
        explicit_id = identifier(raw.get("room_id")) or identifier(obj(room).get("id"))
        if not explicit_id and self.source != SOURCE_STATION:
            explicit_id = identifier(room)
        elif not explicit_id and isinstance(room, str) and room in self.tables["rooms"]:
            explicit_id = room
        name = label(obj(room).get("name")) or label(raw.get("room_name"))
        if explicit_id and name and explicit_id not in self.tables["rooms"]:
            room_house = identifier(obj(room).get("household_id"))
            self._add_rooms(explicit_id, {"name": name, "household_id": room_house})
        explicit = self.tables["rooms"].get(explicit_id)
        members = self.room_members[key]
        evidence = []
        if explicit_id and not explicit:
            evidence.append("room_id_unresolved")
        if len(members) > 1 or (members and explicit_id and explicit_id not in members):
            evidence.append("conflicting_room_membership")
        selected = explicit or (
            self.tables["rooms"][members[0]] if len(members) == 1 else None
        )
        if not name and self.source == SOURCE_STATION and not explicit_id:
            name = label(room)
        if name and not selected:
            evidence.append("room_label_only")
        return selected, evidence, name

    def _add_devices(self, key: str, raw: dict) -> None:
        house = self._house(
            identifier(raw.get("household_id")), label(raw.get("house_name"))
        )
        room, evidence, room_label = self._room(raw, key)
        if (
            house
            and room
            and house["id"] != room["household_id"]
            and room["household_id"]
        ):
            evidence.append("conflicting_household")
        skill = identifier(raw.get("skill_id")) or identifier(raw.get("provider_id"))
        if skill and skill not in self.tables["providers"]:
            self.tables["providers"][skill] = {
                **self._record("provider", skill, None),
                "integration": None,
                "evidence": "device_provider_id",
            }
        provider = self.tables["providers"].get(skill)
        provider_is_ha = bool(
            provider
            and provider["integration"]
            in {"home_assistant", "yandex_smart_home", "yaha_cloud"}
        )
        hub = identifier(raw.get("hub_id")) or identifier(raw.get("gateway_id"))
        if hub and hub not in self.tables["hubs"]:
            self.tables["hubs"][hub] = {
                **self._record("hub", hub, None),
                "manufacturer": None,
                "model": None,
                "evidence": "explicit_device_hub_id",
            }
        device_type = identifier(raw.get("type"))
        external = identifier(raw.get("external_id"))
        parent = identifier(raw.get("parent_id"))
        channel = raw.get("channel_id", raw.get("channel"))
        channel = str(channel) if type(channel) is int else identifier(channel)
        kind = "unknown"
        if parent or channel:
            kind = "child_channel"
        elif raw.get("is_virtual") is True or (
            provider_is_ha
            and external
            and external.split(".")[0]
            in {
                "button",
                "input_button",
                "input_boolean",
                "script",
                "scene",
                "automation",
                "event",
            }
        ):
            kind = "virtual"
        elif (
            raw.get("is_physical") is True
            or hub
            or obj(raw.get("quasar_info")).get("platform")
        ):
            kind = "physical"
        item = {
            **self._record("device", key, raw.get("name")),
            **_device_info(raw),
            "type": device_type,
            "kind": kind,
            "external_id": external,
            "provider_id": provider["id"] if provider else None,
            "provider_is_ha": provider_is_ha,
            "household_id": house["id"]
            if house
            else (room["household_id"] if room else None),
            "room_id": room["id"] if room else None,
            "location_evidence": evidence,
            "reported_household_name": label(raw.get("house_name")),
            "reported_room_name": room_label,
            "hub_id": self.tables["hubs"][hub]["id"] if hub else None,
            "parent_source_id": parent,
            "channel": channel,
            "availability": _availability(raw),
            "group_source_ids": refs(raw.get("groups")),
            "ha": None,
        }
        item["ha"] = self.registry.match(item)
        entity_id_like = bool(
            external
            and "." in external
            and external.split(".")[0]
            in {
                "button",
                "input_button",
                "input_boolean",
                "script",
                "scene",
                "automation",
                "event",
            }
        )
        if provider_is_ha and entity_id_like:
            item["ha_presence"] = (
                "present"
                if external in self.registry.entities
                or external in self.registry.active_entities
                else "absent"
            )
        else:
            item["ha_presence"] = "unknown"
        entity = (
            item["ha"].get("entity", {}) if item["ha"]["confidence"] == "high" else {}
        )
        if item["kind"] == "unknown" and entity.get("virtual") is True:
            item["kind"] = "virtual"
        elif item["kind"] == "unknown" and entity.get("physical") is True:
            item["kind"] = "physical"
        self.tables["devices"][key] = item

    def _link_devices(self) -> None:
        devices = self.tables["devices"]
        for group in self.tables["groups"].values():
            group["device_ids"] = [
                devices[key]["id"]
                for key in group["member_source_ids"]
                if key in devices
            ]
            group["unresolved_member_count"] = sum(
                key not in devices for key in group["member_source_ids"]
            )
        memberships = defaultdict(set)
        for group in self.tables["groups"].values():
            for device_id in group["device_ids"]:
                memberships[device_id].add(group["id"])
        for item in devices.values():
            parent = devices.get(item["parent_source_id"])
            item["parent_id"] = parent["id"] if parent and parent is not item else None
            groups = self.tables["groups"]
            for key in item["group_source_ids"]:
                if key in groups:
                    memberships[item["id"]].add(groups[key]["id"])
                    if item["id"] not in groups[key]["device_ids"]:
                        groups[key]["device_ids"].append(item["id"])
            item["group_ids"] = sorted(memberships[item["id"]])
            item["unresolved_group_count"] = sum(
                key not in groups for key in item["group_source_ids"]
            )
        duplicates = Counter(
            item["ha"]["entity"]["entity_id"]
            for item in devices.values()
            if item["ha"]["confidence"] == "high"
        )
        for item in devices.values():
            match = item["ha"]
            if (
                match["confidence"] == "high"
                and duplicates[match["entity"]["entity_id"]] > 1
            ):
                item["ha"] = {
                    **match,
                    "confidence": "medium",
                    "reason": "multiple_cloud_records_share_entity",
                }
