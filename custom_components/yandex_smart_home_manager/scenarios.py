"""Extract bounded scenario dependencies without retaining commands or voice text."""

import math
import re
from collections.abc import Callable
from typing import Any

from .values import identifier, obj, rows

_MAX_NODES = 250
_DEVICE_TYPES = {"device", "group", "scenario"}
_SERVICE_ID = re.compile(r"[0-9a-f-]{1,128}")
_MASK = str.maketrans("0123456789abcdef-", "оеаинтсрвлкмдпуяы")
_ON_OFF = {"on": True, "off": False}


def _safe_value(value: Any) -> Any:
    if type(value) is bool:
        return value
    if type(value) in (float, int) and -1e12 <= value <= 1e12 and math.isfinite(value):
        return value
    if isinstance(value, str) and value in _ON_OFF:
        return _ON_OFF[value]
    return None


def _find_target(raw: dict, fallback: dict | None = None) -> tuple[str | None, str]:
    keys = ("device_id", "group_id", "scenario_id")
    for kind in sorted(_DEVICE_TYPES):
        key = identifier(raw.get(f"{kind}_id")) or identifier(
            obj(raw.get(kind)).get("id")
        )
        if key:
            return key, kind
    target = obj(raw.get("target"))
    kind = raw.get("item_type") or target.get("type") or (fallback or {}).get("type")
    kind = kind.rsplit(".", 1)[-1] if isinstance(kind, str) else None
    if kind in _DEVICE_TYPES:
        return identifier(raw.get("id")) or identifier(target.get("id")) or identifier(
            (fallback or {}).get("id")
        ), kind
    if any(key in raw for key in keys) or target:
        return None, "unknown"
    return None, ""


class Dependencies:
    """Parse known shapes and retain evidence of unsupported branches."""

    def __init__(self, targets: dict) -> None:
        self.targets = targets
        self.refs = []
        self.conditions = []
        self.remaining = _MAX_NODES
        self.incomplete = False

    def _take(self, items: Any) -> list:
        if not isinstance(items, list):
            self.incomplete = True
            return []
        limit = min(len(items), self.remaining)
        self.remaining -= limit
        if limit < len(items):
            self.incomplete = True
        return items[:limit]

    def _ref(
        self, raw: dict, section: str, position: str, fallback: dict | None = None
    ) -> dict | None:
        key, kind = _find_target(raw, fallback)
        if key is None:
            if kind:
                self.incomplete = True
            return None
        target_id = self.targets[kind].get(key)
        ref = {
            "section": section,
            "position": position,
            "target_type": kind,
            "source_id": key,
            "target_id": target_id,
            "resolution": "resolved" if target_id else "unresolved",
        }
        self.refs.append(ref)
        return ref

    def predicates(
        self, value: Any, section: str, prefix: str = "", depth: int = 0
    ) -> list[dict]:
        if depth > 4:
            self.incomplete = True
            return []
        normalized = []
        for index, entry in enumerate(self._take(value)):
            position = f"{prefix}{index}"
            raw = obj(entry)
            predicate = obj(raw.get("trigger")) or raw
            data = obj(predicate.get("value"))
            kind = identifier(predicate.get("type"))
            ref = self._ref(data or predicate, section, position)
            condition = data.get("condition")
            after = obj(condition)
            operator = after.get("type", after.get("operator", condition))
            item = {
                "type": kind,
                "position": position,
                "target_id": ref["target_id"] if ref else None,
                "operator": operator
                if isinstance(operator, str)
                and operator
                in {
                    "eq",
                    "ne",
                    "gt",
                    "lt",
                    "gte",
                    "lte",
                    "equal",
                    "changed",
                }
                else None,
                "instance": identifier(data.get("instance", predicate.get("instance"))),
                "value": _safe_value(
                    after.get("value", data.get("value", predicate.get("value")))
                ),
            }
            if not kind:
                self.incomplete = True
            normalized.append(item)
            if section == "conditions":
                self.conditions.append(item)
            for key in ("filters", "conditions", "items"):
                if key in raw:
                    self.predicates(
                        raw[key], "conditions", f"{position}.{key}.", depth + 1
                    )
        return normalized

    def actions(self, value: Any, prefix: str = "", depth: int = 0) -> list[dict]:
        if depth > 4:
            self.incomplete = True
            return []
        normalized = []
        for index, step in enumerate(self._take(value)):
            position = f"{prefix}{index}"
            raw = obj(step)
            parameters = obj(raw.get("parameters"))
            kind = identifier(raw.get("type"))
            items = parameters.get("items", raw.get("items"))
            if items is not None:
                normalized.extend(self.actions(items, f"{position}.", depth + 1))
                continue
            data = obj(raw.get("value")) or raw
            ref = self._ref(data, "actions", position, raw)
            capabilities = data.get("capabilities")
            if capabilities is not None:
                for capability in map(obj, self._take(capabilities)):
                    state = obj(capability.get("state"))
                    normalized.append(
                        self._action(
                            identifier(capability.get("type")),
                            ref,
                            position,
                            state,
                        )
                    )
            else:
                normalized.append(
                    self._action(kind, ref, position, obj(data.get("state")) or data)
                )
            nested = False
            for key in ("steps", "actions", "then", "else"):
                branch = parameters.get(key, raw.get(key))
                if branch is not None:
                    nested = True
                    normalized.extend(
                        self.actions(branch, f"{position}.{key}.", depth + 1)
                    )
            for key in ("conditions", "filters"):
                branch = parameters.get(key, raw.get(key))
                if branch is not None:
                    normalized.extend(
                        self.predicates(
                            branch, "conditions", f"{position}.{key}.", depth + 1
                        )
                    )
            if (
                not ref
                and not nested
                and kind not in {"scenario.step.delay", "scenarios.steps.delay"}
            ):
                self.incomplete = True
        return normalized

    @staticmethod
    def _action(kind: str | None, ref: dict | None, position: str, state: dict) -> dict:
        return {
            "type": kind,
            "position": position,
            "target_type": ref["target_type"] if ref else None,
            "target_id": ref["target_id"] if ref else None,
            "instance": identifier(state.get("instance")),
            "value": _safe_value(state.get("value")),
        }


def normalize_scenarios(
    raw_table: dict,
    targets: dict,
    record: Callable[[str, str, Any], dict],
) -> tuple[dict, list[str]]:
    """Read official summary, Station cache and Quasar-style details."""
    scenarios = {}
    warnings = set()
    for key, raw in raw_table.items():
        parser = Dependencies(targets)
        display = record("scenario", key, raw.get("name"))
        triggers_raw = raw.get("triggers")
        actions_raw = raw.get("steps", raw.get("actions"))
        triggers = (
            parser.predicates(triggers_raw, "triggers")
            if triggers_raw is not None
            else []
        )
        if "conditions" in raw:
            parser.predicates(raw["conditions"], "conditions")
        actions = parser.actions(actions_raw) if actions_raw is not None else []
        active = raw.get("is_active", raw.get("enabled"))
        coverage = "summary_only"
        if parser.incomplete or (actions_raw is not None and triggers_raw is None):
            coverage = "partial_dependencies"
        elif actions_raw is not None:
            coverage = "dependencies_available"
        elif triggers_raw is not None:
            coverage = "triggers_only"
        name = display["name"] or ""
        station_id = name.removeprefix("ХА ")
        voice_hash = any(
            candidate.get("type") == "scenario.trigger.voice"
            and candidate.get("value") == station_id.translate(_MASK)
            for trigger in map(obj, rows(triggers_raw)[:_MAX_NODES])
            if (candidate := obj(trigger.get("trigger")) or trigger)
        )
        service = (
            name.startswith("ХА ")
            and bool(_SERVICE_ID.fullmatch(station_id))
            and voice_hash
        )
        if service:
            display["name"] = "Служебный сценарий Yandex Station"
        elif name.startswith("ХА ") and _SERVICE_ID.fullmatch(station_id):
            display["name"] = "Возможный служебный сценарий Yandex Station"
        scenarios[key] = {
            **display,
            "enabled": active if isinstance(active, bool) else None,
            "station_service": service,
            "coverage": coverage,
            "has_execution_guard": any(
                raw.get(field)
                for field in ("effective_time", "schedule", "settings", "filters")
            ),
            "triggers": triggers,
            "conditions": parser.conditions,
            "actions": actions,
            "references": parser.refs,
        }
        if parser.incomplete:
            warnings.add("scenario_schema_partial")
    return scenarios, sorted(warnings)
