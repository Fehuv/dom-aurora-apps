"""Synthetic source fixtures. No records are copied from any installation."""

from copy import deepcopy

import pytest

from custom_components.yandex_smart_home_manager.const import SOURCE_OAUTH
from custom_components.yandex_smart_home_manager.model import (
    InventoryBuilder,
    RegistryIndex,
)
from custom_components.yandex_smart_home_manager.values import stable_id


def device_action(device_id, value, kind="device"):
    return {
        "type": f"step.action.item.{kind}",
        "value": {
            "id": device_id,
            "item_type": kind,
            "capabilities": [
                {
                    "type": "devices.capabilities.on_off",
                    "state": {"instance": "on", "value": value},
                }
            ],
        },
    }


@pytest.fixture
def cloud_fixture():
    relay = {
        "name": "Реле",
        "household_id": "home_main",
        "room": "room_main",
        "skill_id": "ha-skill",
        "parameters": {
            "device_info": {"manufacturer": "Test Lab", "model": "Relay R2"}
        },
    }
    trigger = {
        "trigger": {
            "type": "scenario.trigger.device",
            "value": {
                "device": {"id": "test-key"},
                "instance": "click",
                "condition": {"type": "eq", "value": True},
            },
        }
    }
    return {
        "status": "ok",
        "request_id": "dummy-request",
        "account_email": "dummy-private@example.invalid",
        "households": [
            {"id": "home_main", "name": "Учебный дом", "is_owner": True},
            {
                "id": "home_shared",
                "name": "Гостевой дом",
                "sharing_info": {"role": "guest"},
            },
        ],
        "rooms": [
            {
                "id": "room_main",
                "name": "Мастерская",
                "household_id": "home_main",
                "devices": [
                    "test-relay-a",
                    "test-relay-b",
                    "test-relay-other",
                    "test-key",
                ],
            },
            {"id": "room_shared", "name": "Мастерская", "household_id": "home_shared"},
        ],
        "providers": [
            {"id": "ha-skill", "name": "Тестовый HA", "integration": "yaha_cloud"},
            {"id": "other-skill", "name": "Тестовый производитель"},
        ],
        "hubs": [
            {
                "id": "test-hub",
                "name": "Шлюз лаборатории",
                "model": "Generic (unverified)",
            }
        ],
        "groups": [
            {
                "id": "test-group",
                "name": "Группа реле",
                "devices": ["test-relay-a", "gone-device"],
            }
        ],
        "devices": [
            {
                "id": "test-parent",
                "name": "Реле 2 канала",
                "is_physical": True,
                "hub_id": "test-hub",
            },
            {
                **relay,
                "id": "test-relay-a",
                "parent_id": "test-parent",
                "channel": 1,
                "external_id": "switch.test_relay_a",
                "status_info": {"status": "online"},
            },
            {
                **relay,
                "id": "test-relay-b",
                "parent_id": "test-parent",
                "channel": 2,
                "external_id": "switch.test_relay_b",
                "state": "unknown",
            },
            {
                **relay,
                "id": "test-relay-other",
                "skill_id": "other-skill",
                "status_info": {"status": "offline"},
            },
            {**relay, "id": "test-duplicate-1", "external_id": "switch.dummy_a"},
            {
                **relay,
                "id": "test-duplicate-2",
                "external_id": "switch.dummy_b",
                "skill_id": "other-skill",
            },
            {
                "id": "test-key",
                "name": "Кнопка проверки",
                "external_id": "button.synthetic",
                "skill_id": "ha-skill",
                "noise": {"authorization": "Bearer synthetic-private-marker"},
            },
            {
                "id": "test-leak",
                "name": "Датчик протечки",
                "type": "devices.types.sensor.water_leak",
                "room": "room_shared",
                "household_id": "home_main",
                "state": "offline",
            },
        ],
        "scenarios": [
            {
                "id": "test-scenario-on",
                "name": "Включение",
                "is_active": True,
                "triggers": [trigger],
                "steps": [
                    {
                        "type": "scenarios.steps.actions.v2",
                        "parameters": {"items": [device_action("test-relay-a", True)]},
                    }
                ],
            },
            {
                "id": "test-scenario-off",
                "name": "Отключение",
                "is_active": True,
                "triggers": [trigger],
                "actions": [device_action("test-relay-a", False)],
            },
            {
                "id": "test-conflict-candidate",
                "name": "Таймер",
                "is_active": True,
                "effective_time": {"private": "do-not-export-marker"},
                "triggers": [trigger],
                "actions": [device_action("test-group", False, "group")],
            },
            {
                "id": "test-broken",
                "name": "Сломанная ссылка",
                "is_active": True,
                "triggers": [trigger],
                "actions": [device_action("gone-device", True)],
            },
            {
                "id": "test-station-service",
                "name": "ХА ab-19",
                "triggers": [{"type": "scenario.trigger.voice", "value": "кмыел"}],
            },
            {"id": "test-summary", "name": "Краткий сценарий", "is_active": False},
        ],
    }


@pytest.fixture
def ha_registry():
    index = RegistryIndex()
    for channel in ("a", "b"):
        index.add(
            {
                "entity_id": f"switch.test_relay_{channel}",
                "integration": "mqtt",
                "device_id": "ha-test-device",
                "area": "Тестовая зона",
                "area_id": "test-area",
                "model": "Relay R2",
                "manufacturer": "Test Lab",
            },
            f"uid-channel-{channel}",
        )
    return index


@pytest.fixture
def snapshot(cloud_fixture, ha_registry):
    return InventoryBuilder(
        stable_id("account", "fixture"), SOURCE_OAUTH, ha_registry
    ).build(
        [deepcopy(cloud_fixture)],
        [],
    )
