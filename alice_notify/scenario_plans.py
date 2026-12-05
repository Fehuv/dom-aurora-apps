"""Local approval gate around the original alice-notify scenario CRUD."""
import asyncio
import copy
import hashlib
import html
import json
import re
import secrets
import time
from pathlib import Path

from fastapi import HTTPException

ID = re.compile(r"[A-Za-z0-9_-]{1,128}")
FIELDS = {"name", "icon", "triggers", "steps", "settings", "effective_time",
          "household_ids", "is_active", "favorite"}
# The upstream edit response includes server-enriched fields; do not blindly PUT it.
METADATA = {"household_ids", "is_active", "favorite", "effective_time"}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def subset(expected, actual):
    """Match the requested minimal spec against an enriched server response."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(k in actual and subset(v, actual[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(expected) == len(actual) and all(subset(x, y) for x, y in zip(expected, actual))
    return type(expected) is type(actual) and expected == actual


def protected(name):
    return bool(re.match(r"^(?:ха|ha)\s|^служебный сценарий", str(name).strip(), re.I))


def validate_spec(spec):
    if not isinstance(spec, dict) or not {"name", "icon", "triggers", "steps"} <= spec.keys() or spec.keys() - FIELDS:
        raise HTTPException(400, "Minimal scenario spec required; enriched response is not a write payload")
    if not isinstance(spec["name"], str) or not 1 <= len(spec["name"].strip()) <= 100 or protected(spec["name"]):
        raise HTTPException(400, "Invalid or protected scenario name")
    if not isinstance(spec["icon"], str) or not isinstance(spec["triggers"], list) or not isinstance(spec["steps"], list):
        raise HTTPException(400, "Invalid scenario fields")
    if "is_active" in spec and type(spec["is_active"]) is not bool:
        raise HTTPException(400, "Invalid activation state")
    if "favorite" in spec and type(spec["favorite"]) is not bool:
        raise HTTPException(400, "Invalid favorite state")
    if "household_ids" in spec and (not isinstance(spec["household_ids"], list) or not all(isinstance(x, str) and ID.fullmatch(x) for x in spec["household_ids"])):
        raise HTTPException(400, "Invalid household identifiers")
    if any(not isinstance(x, dict) for k in ("triggers", "steps") for x in spec[k]):
        raise HTTPException(400, "Invalid trigger or step")
    if len(canonical(spec).encode()) > 65536:
        raise HTTPException(413, "Scenario too large")


class ScenarioPlans:
    def __init__(self, client, directory):
        self.client = client
        self.directory = Path(directory)
        self.lock = asyncio.Lock()
        self.plan = None

    def current(self):
        if self.plan and self.plan["state"] == "pending" and self.plan["expires"] < time.monotonic():
            self.plan["state"] = "expired"
        return self.plan

    def public(self):
        plan = self.current()
        if plan is None:
            return {"state": "none"}
        return {k: v for k, v in plan.items() if k != "expires"}

    async def prepare(self, body):
        if not isinstance(body, dict) or body.keys() - {"operation", "scenario_id", "spec"}:
            raise HTTPException(400, "Invalid plan")
        operation = body.get("operation")
        sid = body.get("scenario_id")
        spec = copy.deepcopy(body.get("spec"))
        if operation not in {"create", "update", "delete"}:
            raise HTTPException(400, "Unsupported operation")
        if operation == "create":
            if sid is not None:
                raise HTTPException(400, "Create must not specify an existing ID")
        elif not isinstance(sid, str) or not ID.fullmatch(sid):
            raise HTTPException(400, "Invalid scenario ID")
        if operation == "delete":
            if spec is not None:
                raise HTTPException(400, "Delete accepts no spec")
        else:
            validate_spec(spec)
        async with self.lock:
            old_plan = self.current()
            if old_plan and old_plan["state"] in {"pending", "executing", "unverified"}:
                raise HTTPException(409, "Resolve the current plan in HA first")
            client = self.client()
            before = None
            if sid:
                before = await client.scenario_edit_info(sid)
                if not isinstance(before, dict) or before.get("id") != sid or protected(before.get("name")):
                    raise HTTPException(409, "Unknown or protected scenario")
                if not isinstance(before.get("name"), str):
                    raise HTTPException(409, "Missing scenario name")
            if operation == "update":
                # Never silently drop settings or metadata from a full replacement.
                required = (METADATA | {"settings"}) & before.keys()
                if not required <= spec.keys():
                    raise HTTPException(400, "Explicitly preserve or change all existing scenario metadata and settings")
            if operation != "delete":
                existing = await client.scenarios()
                if any(s.get("id") != sid and str(s.get("name", "")).strip().casefold() == spec["name"].strip().casefold() for s in existing):
                    raise HTTPException(409, "Scenario name already exists")
            self.plan = {
                "plan_id": secrets.token_hex(16), "state": "pending", "operation": operation,
                "scenario_id": sid, "before": before, "proposed": spec,
                "expires": time.monotonic() + 900,
            }
            return self.public()

    def save_receipt(self, plan, suffix):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / (plan["plan_id"] + suffix + ".json")
        # No overwrite; retain the exact approved plan before making a cloud write.
        with path.open("x", encoding="utf-8") as file:
            file.write(canonical({k: v for k, v in plan.items() if k != "expires"}))
            file.flush()
            import os
            os.fsync(file.fileno())

    async def resolve(self, plan_id, approve):
        async with self.lock:
            plan = self.current()
            if not plan or plan["plan_id"] != plan_id:
                raise HTTPException(409, "Plan missing or changed")
            if not approve and plan["state"] in {"pending", "unverified"}:
                plan["state"] = "cancelled" if plan["state"] == "pending" else "acknowledged_unverified"
                return self.public()
            if not approve or plan["state"] != "pending":
                raise HTTPException(409, "Plan expired or already consumed")
            client = self.client()
            sid = plan["scenario_id"]
            spec = plan["proposed"]
            operation = plan["operation"]
            if sid:
                actual = await client.scenario_edit_info(sid)
                if fingerprint(actual) != fingerprint(plan["before"]):
                    plan["state"] = "stale"
                    raise HTTPException(409, "Scenario changed since the preview")
            if spec:
                existing = await client.scenarios()
                if any(s.get("id") != sid and str(s.get("name", "")).strip().casefold() == spec["name"].strip().casefold() for s in existing):
                    plan["state"] = "stale"
                    raise HTTPException(409, "Scenario name already exists")
            if plan["expires"] < time.monotonic():
                plan["state"] = "expired"
                raise HTTPException(409, "Plan expired")
            self.save_receipt(plan, "-before")
            plan["state"] = "executing"  # Consume before issuing the original write.
            try:
                if operation == "create":
                    sid = await client.create_scenario(spec)
                    if not isinstance(sid, str) or not ID.fullmatch(sid):
                        raise ValueError("Invalid returned scenario ID")
                    plan["scenario_id"] = sid
                elif operation == "update":
                    await client.update_scenario(sid, spec)
                else:
                    await client.delete_scenario(sid)
                if operation == "delete":
                    verified = not any(s.get("id") == sid for s in await client.scenarios())
                else:
                    after = await client.scenario_edit_info(sid)
                    plan["after"] = after
                    verified = isinstance(after, dict) and after.get("id") == sid and subset(spec, after)
                plan["state"] = "verified" if verified else "unverified"
            except Exception:
                # A failed response or timeout may follow a successful write.
                # Never repeat a consumed plan. Read current state before any new plan.
                plan["state"] = "unverified"
                if sid:
                    try:
                        plan["after"] = await client.scenario_edit_info(sid)
                    except Exception:
                        pass
            try:
                self.save_receipt(plan, "-after")
            except OSError:
                plan["receipt_warning"] = "Result could not be saved"
            return self.public()

    def html(self, nonce):
        plan = self.current()
        if not plan:
            return "<p>Нет ожидающих изменений.</p>"
        state = html.escape(plan["state"])
        operation = {"create": "Создать", "update": "Заменить", "delete": "Удалить"}[plan["operation"]]
        before = plan["before"]
        proposed = plan["proposed"]
        name = (proposed or before or {}).get("name", "")
        result = "<h2>План: " + operation + " " + html.escape(str(name)) + "</h2><p>Статус: " + state + "</p>"
        if plan["operation"] == "delete":
            result += "<p>Удаление необратимо. Повторное создание может иметь другой идентификатор. Подтверждайте только после проверки зависимостей.</p>"
        elif plan["operation"] == "update":
            result += "<p>Это полная замена сценария через исходный API. Проверьте условия, действия, дом и активность. Неизвестные поля API могут отклонить запрос.</p>"
        else:
            result += "<p>Будет создан новый сценарий. Проверьте все условия и действия, в том числе автоматические запуски.</p>"
        for heading, value in (("До", before), ("Запрос на изменение", proposed), ("После", plan.get("after"))):
            if value is not None:
                result += "<details" + (" open" if heading != "После" else "") + "><summary>" + heading + "</summary><pre style='white-space:pre-wrap;overflow-wrap:anywhere;font-size:14px'>" + html.escape(json.dumps(value, ensure_ascii=False, indent=2)) + "</pre></details>"
        if plan["state"] in {"pending", "unverified"}:
            result += '<form method="post" action="scenario-plans/resolve"><input type="hidden" name="nonce" value="' + nonce + '"><input type="hidden" name="plan_id" value="' + plan["plan_id"] + '">'
            if plan["state"] == "pending":
                result += '<p><button name="choice" value="approve" type="submit">Подтвердить именно этот план</button></p><p><button name="choice" value="cancel" type="submit">Отменить без изменений</button></p>'
            else:
                result += '<p>Результат не подтверждён. Не повторяйте операцию, пока не проверите текущее состояние в Яндексе.</p><button name="choice" value="cancel" type="submit">Закрыть после ручной проверки</button>'
            result += "</form>"
        return result
