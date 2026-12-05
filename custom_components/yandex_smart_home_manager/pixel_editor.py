"""Typed editor messages and dependency evidence for the Pixel session."""

import re
from unicodedata import category

import probatio as vol

from .const import DOMAIN

ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
REVISION = re.compile(r"[a-f0-9]{64}")
PLAN_ID = re.compile(r"[a-f0-9]{32}")
RENAME = re.compile(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*")
EDITOR_SCREENS = frozenset(
    {"device", "device_settings", "device_location", "scenario", "scenario_editor"}
)
NAVIGATION = {
    "go_home": (frozenset({"houses", "scenarios", *EDITOR_SCREENS}), "home"),
    "open_houses": ({"home"}, "houses"),
    "select_house": ({"houses"}, "home"),
    "open_device": ({"home"}, "device"),
    "open_scenario": ({"scenarios"}, "scenario"),
    "open_device_settings": ({"device"}, "device_settings"),
    "open_device_location": ({"device_settings"}, "device_location"),
    "open_scenario_editor": ({"scenario"}, "scenario_editor"),
}
EDITS = {
    "move_device": ("device_location", "device", ("destination", "save")),
    "set_scenario_enabled": ("scenario_editor", "scenario", ("enabled", "save")),
    "rename_scenario": ("scenario_editor", "scenario", ("focus", "name", "save")),
}
IDENTITY = {"id", "house_id"}
NAVIGATION_FIELDS = {
    "go_home": set(),
    "open_houses": set(),
    "select_house": {"name", "house_id"},
    "open_device": {*IDENTITY, "name"},
    "open_scenario": {*IDENTITY, "name"},
    "open_device_settings": IDENTITY,
    "open_device_location": IDENTITY,
    "open_scenario_editor": IDENTITY,
}
EDIT_FIELDS = {
    "move_device": {"target_house_id", "target_room_id"},
    "set_scenario_enabled": {"enabled"},
    "rename_scenario": {"name"},
}
LOCATION = {"house_id", "house", "room_id", "room"}


def matches(pattern: re.Pattern, value: object) -> bool:
    return type(value) is str and bool(pattern.fullmatch(value))


def valid_label(value: object) -> bool:
    return (
        type(value) is str
        and bool(value.strip())
        and all(category(char)[0] != "C" for char in value)
        and len(value.encode()) <= 96
    )


def valid_object(value: object, *, device: bool) -> bool:
    expected = {"id", "name", "house", "house_id"} | (
        {"room", "room_id"} if device else {"enabled"}
    )
    return (
        isinstance(value, dict)
        and set(value) == expected
        and all(
            type(item) is bool
            if key == "enabled"
            else matches(ID, item)
            if key in {"id", "house_id", "room_id"}
            else valid_label(item)
            for key, item in value.items()
        )
    )


def valid_projection(data: object, screen: str, arguments: dict) -> bool:
    expected = {"object", "revision"}
    if "target" in arguments:
        expected.add("destination")
    if "edit" in arguments:
        expected.add("write_ready")
    if (
        not isinstance(data, dict)
        or set(data) != expected
        or not matches(REVISION, data["revision"])
        or not valid_object(data["object"], device=screen.startswith("device"))
        or any(data["object"][key] != arguments[key] for key in IDENTITY)
        or ("edit" in arguments and type(data["write_ready"]) is not bool)
    ):
        return False
    if "target" not in arguments:
        return True
    target = data["destination"]
    return (
        isinstance(target, dict)
        and set(target) == LOCATION
        and all(target[key] == value for key, value in arguments["target"].items())
        and all(valid_label(target[key]) for key in ("house", "room"))
    )


def validate_fields(data: dict, expected: set[str]) -> None:
    if set(data) != expected or any(
        not (
            matches(ID, value)
            if key.endswith("id")
            else type(value) is bool
            if key == "enabled"
            else valid_label(value)
        )
        for key, value in data.items()
    ):
        raise vol.Invalid("invalid_editor_parameters")


def dependency_evidence(hass, device: dict) -> dict:
    """Summarize only the existing inventory for the same source IDs."""
    matches_by_account = []
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        runtime = getattr(entry, "runtime_data", None)
        if runtime is None or runtime.closed:
            continue
        for snapshot in runtime.current:
            for item in snapshot["devices"]:
                if item["source_id"] != device["id"]:
                    continue
                houses = {row["id"]: row["source_id"] for row in snapshot["households"]}
                rooms = {row["id"]: row["source_id"] for row in snapshot["rooms"]}
                if (
                    houses.get(item["household_id"]) == device["house_id"]
                    and rooms.get(item["room_id"]) == device["room_id"]
                ):
                    matches_by_account.append((runtime, snapshot, item))
    if len(matches_by_account) != 1:
        return {"source": "unavailable", "complete": False}
    runtime, snapshot, item = matches_by_account[0]
    groups = set(item["group_ids"])
    ids = {item["id"], *groups}
    scenarios = [
        {"id": row["id"], "name": row["name"]}
        for row in snapshot["scenarios"]
        if any(ref["target_id"] in ids for ref in row["references"])
    ]
    return {
        "source": "inventory_snapshot",
        "read_at": runtime.read_at,
        "complete": False,
        "groups": len(groups),
        "scenario_count": len(scenarios),
        "scenarios": scenarios[:30],
    }
