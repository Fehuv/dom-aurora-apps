"""Produce inventory findings with explicit evidence and scope."""

import re
from collections import defaultdict

from .values import stable_id

MAX_FINDINGS = 2_000
_PROTECTION = re.compile(
    r"leak|water.valve|safety|smoke|протеч|пожар|защит", re.IGNORECASE
)


def _protected(device: dict) -> bool:
    return any(
        _PROTECTION.search(device.get(field) or "")
        for field in ("name", "type", "model")
    )


def _shared_trigger(scenario: dict) -> tuple | None:
    """Identify a narrow case where event predicates have provable overlap."""
    if (
        scenario["enabled"] is not True
        or scenario["coverage"] != "dependencies_available"
        or scenario["has_execution_guard"]
        or scenario["conditions"]
        or len(scenario["triggers"]) != 1
        or len(scenario["actions"]) != 1
    ):
        return None
    trigger = scenario["triggers"][0]
    if (
        trigger["type"] not in {"scenario.trigger.device", "scenario.trigger.property"}
        or not trigger["target_id"]
        or not trigger["instance"]
        or trigger["operator"] not in {"eq", "equal"}
        or trigger["value"] is None
    ):
        return None
    return (
        trigger["type"],
        trigger["target_id"],
        trigger["instance"],
        type(trigger["value"]),
        trigger["value"],
    )


def audit(snapshot: dict) -> tuple[list[dict], bool]:
    """Evaluate one account; return bounded findings and a truncation flag."""
    findings = []
    limit_reached = False

    def add(code, confidence, records, evidence):
        nonlocal limit_reached
        if len(findings) >= MAX_FINDINGS:
            limit_reached = True
            return
        ids = sorted({item["id"] for item in records})
        findings.append(
            {
                "id": stable_id("finding", code, *ids),
                "code": code,
                "confidence": confidence,
                "record_ids": ids[:30],
                "related_count": len(ids),
                "evidence": evidence,
            }
        )

    rooms = {room["id"]: room for room in snapshot["rooms"]}
    complete = snapshot["coverage"]["inventory_complete"]
    devices = {device["id"]: device for device in snapshot["devices"]}
    groups = {group["id"]: group for group in snapshot["groups"]}
    names = defaultdict(list)
    models = defaultdict(list)
    matched = defaultdict(list)
    for device in devices.values():
        if device["name"]:
            names[device["name"].casefold()].append(device)
        if (
            device["model"]
            and device["manufacturer"]
            and device["provider_id"]
            and device["kind"] != "child_channel"
        ):
            models[
                (
                    device["manufacturer"].casefold(),
                    device["model"].casefold(),
                    (device["name"] or "").casefold(),
                    device["household_id"],
                    device["room_id"],
                )
            ].append(device)
        match = device["ha"]
        if match.get("entity") and match["reason"] in {
            "external_entity_id_with_ha_provider",
            "external_unique_id_with_metadata",
            "multiple_cloud_records_share_entity",
        }:
            matched[match["entity"]["entity_id"]].append(device)
        if device["availability"] == "offline":
            add(
                "offline_device",
                "high" if complete else "medium",
                [device],
                {"reported_status": "offline"},
            )
        if device["provider_id"] is None:
            add("provider_unknown", "high", [device], {"missing": "provider_id"})
        location_issues = sorted(set(device["location_evidence"]) - {"room_label_only"})
        if location_issues:
            add(
                "location_mismatch",
                "high" if complete else "medium",
                [device],
                {"reasons": location_issues},
            )
        cloud_room = rooms.get(device["room_id"], {})
        entity = match.get("entity", {})
        area = entity.get("area")
        if (
            cloud_room.get("name")
            and area
            and area.casefold() != cloud_room["name"].casefold()
        ):
            add(
                "ha_area_name_differs",
                "medium" if match["confidence"] == "high" else "low",
                [device],
                {"cloud_room": cloud_room["name"], "ha_area": area},
            )
        if device["kind"] == "virtual" and device.get("ha_presence") == "absent":
            add(
                "possibly_stale_virtual",
                "medium",
                [device],
                {"evidence": "ha_provider_entity_missing"},
            )
        if device["parent_source_id"] and not device["parent_id"]:
            add(
                "unresolved_parent",
                "high" if complete else "low",
                [device],
                {"target_type": "device"},
            )
        if device["unresolved_group_count"]:
            add(
                "unresolved_group",
                "high" if complete else "low",
                [device],
                {"target_type": "group"},
            )

    for name_records in names.values():
        if len(name_records) > 1:
            add(
                "same_device_name",
                "high",
                name_records,
                {"evidence": "same_display_name"},
            )
    for model_records in models.values():
        if len({item["provider_id"] for item in model_records}) > 1:
            add(
                "possible_cross_provider_duplicate",
                "low",
                model_records,
                {
                    "evidence": "same_model_name_and_location",
                    "protective": any(map(_protected, model_records)),
                },
            )
    for matches in matched.values():
        if (
            len(matches) > 1
            and len(
                {device["provider_id"] for device in matches if device["provider_id"]}
            )
            > 1
        ):
            add(
                "shared_ha_entity",
                "medium",
                matches,
                {
                    "evidence": "same_ha_entity_reference",
                    "protective": any(map(_protected, matches)),
                },
            )
    for group in groups.values():
        if group["unresolved_member_count"]:
            add(
                "unresolved_group_members",
                "high" if complete else "low",
                [group],
                {"unresolved_count": group["unresolved_member_count"]},
            )

    writes = defaultdict(lambda: {True: {}, False: {}})
    action_links = 0
    for scenario in snapshot["scenarios"]:
        if scenario["station_service"]:
            continue
        unresolved = [ref for ref in scenario["references"] if not ref["target_id"]]
        if unresolved:
            list_complete = snapshot["coverage"]["scenario_list_complete"]
            proven = all(
                list_complete if ref["target_type"] == "scenario" else complete
                for ref in unresolved
            )
            add(
                "broken_scenario_dependency"
                if proven
                else "unresolved_scenario_dependency",
                "high" if proven else "low",
                [scenario],
                {
                    "references": unresolved[:20],
                    "unresolved_count": len(unresolved),
                },
            )
        if scenario["enabled"] is False:
            continue
        for action in scenario["actions"]:
            if (
                action["type"] != "devices.capabilities.on_off"
                or type(action["value"]) is not bool
            ):
                continue
            target_ids = []
            if action["target_type"] == "device" and action["target_id"] in devices:
                target_ids = [action["target_id"]]
            elif action["target_type"] == "group" and action["target_id"] in groups:
                target_ids = groups[action["target_id"]]["device_ids"]
            for target in target_ids[: max(0, 100_000 - action_links)]:
                writes[target][action["value"]][scenario["id"]] = scenario
                action_links += 1
            if action_links >= 100_000:
                limit_reached = True
    for target, actions in writes.items():
        on, off = actions[True], actions[False]
        if on and off and len(on.keys() | off.keys()) > 1:
            on_signatures = {
                signature
                for scenario in on.values()
                if (signature := _shared_trigger(scenario))
            }
            off_signatures = {
                signature
                for scenario in off.values()
                if (signature := _shared_trigger(scenario))
            }
            overlap = on_signatures & off_signatures
            if overlap:
                on_overlap = sorted(
                    key
                    for key, scenario in on.items()
                    if _shared_trigger(scenario) in overlap
                )
                off_overlap = sorted(
                    key
                    for key, scenario in off.items()
                    if _shared_trigger(scenario) in overlap
                )
                add(
                    "scenario_conflict",
                    "high" if complete else "medium",
                    [
                        devices[target],
                        *(on[key] for key in on_overlap),
                        *(off[key] for key in off_overlap),
                    ],
                    {
                        "device_id": target,
                        "on_scenario_ids": on_overlap[:15],
                        "off_scenario_ids": off_overlap[:15],
                        "condition_overlap": "same_simple_device_event",
                        "protective": _protected(devices[target]),
                    },
                )
            all_on_proven = (
                all(_shared_trigger(sc) in overlap for sc in on.values())
                if overlap
                else False
            )
            all_off_proven = (
                all(_shared_trigger(sc) in overlap for sc in off.values())
                if overlap
                else False
            )
            if not (len(overlap) == 1 and all_on_proven and all_off_proven):
                add(
                    "possible_scenario_conflict",
                    "low",
                    [devices[target], *on.values(), *off.values()],
                    {
                        "device_id": target,
                        "on_scenario_ids": sorted(on)[:15],
                        "off_scenario_ids": sorted(off)[:15],
                        "condition_overlap": "not_proven_for_all",
                        "protective": _protected(devices[target]),
                    },
                )
    return findings, limit_reached
