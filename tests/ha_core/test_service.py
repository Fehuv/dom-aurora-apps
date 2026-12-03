"""Run against the actual HA Core image with an isolated add-on HTTP fixture."""

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ThreadedResolver, web
from probatio import Invalid as ProbatioInvalid
from voluptuous import Invalid as VoluptuousInvalid
from homeassistant import loader
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store


DOMAIN = "aurora_bt_remote"
SERVICE = "send_key"
POWER_SERVICE = "set_power"
POWER_STATE = "binary_sensor.fixture_tv_active"
APPLE_TV = "remote.fixture_apple_tv"
REMOTE = "remote.aurora_kitchen_tv"
TV = "media_player.fixture_tv"
OTHER_TV = "media_player.unrelated_tv"
HOST = "fixture-aurora-bt-remote.local.hass.io"
TOKEN = "synthetic-aurora-remote-token-1234567890"
KEYS = ["up", "down", "left", "right", "ok", "home", "back", "menu", "volume_up", "volume_down",
        "mute", "play_pause", "next", "previous"]


class LoopbackResolver(ThreadedResolver):
    real_close = ThreadedResolver.close


class CoreServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config_dir = tempfile.TemporaryDirectory()
        self.addCleanup(config_dir.cleanup)
        integrations = Path(config_dir.name, "custom_components")
        integrations.symlink_to(Path(__file__).resolve().parents[2] / "custom_components", target_is_directory=True)

        self.commands = []
        self.app_status_unavailable = False
        self.power_ready = False
        self.hid_power_observation = None
        self.hid_power_failed = False
        self.cec_commands = []
        self.cec_observation = None
        app = web.Application()
        app.router.add_get("/remote/status", self.remote_status)
        app.router.add_post("/remote/key", self.remote_key)
        self.server = web.AppRunner(app)
        await self.server.setup()
        self.addAsyncCleanup(self.server.cleanup)
        await web.TCPSite(self.server, "127.0.0.1", 8099).start()

        self.hass = HomeAssistant(config_dir.name)
        loader.async_setup(self.hass)
        self.addAsyncCleanup(self.hass.async_stop, force=True)

        self.volumes = []
        self.hass.states.async_set(TV, "on", {"volume_level": 0.23, "supported_features": 4})
        self.hass.states.async_set(OTHER_TV, "on", {"volume_level": 0.55, "supported_features": 4})
        self.power_observe("on")
        config = {"remote": [{"platform": DOMAIN, "host": HOST, "token": TOKEN, "volume_entity": TV,
                              "power_state_entity": POWER_STATE, "power_on_transport": "cec",
                              "power_off_transport": "hid", "power_cec_remote": APPLE_TV}]}
        # The container has only loopback. Resolve the fixture through /etc/hosts
        # while keeping the real Core HTTP client and service dispatcher.
        with patch("homeassistant.helpers.aiohttp_client._async_make_resolver", side_effect=lambda _hass: LoopbackResolver()):
            self.assertIs(await async_from_config_dict(config, self.hass), self.hass)
            await self.hass.async_block_till_done()
        entry = er.async_get(self.hass).async_get_or_create("remote", "apple_tv", "fixture-appletv",
                                                          suggested_object_id="fixture_apple_tv")
        self.assertEqual(entry.entity_id, APPLE_TV)
        # Apple TV's connection intentionally differs from the TV power sensor.
        self.hass.states.async_set(APPLE_TV, "off")
        self.assertTrue(self.hass.services.has_service(DOMAIN, SERVICE), "Aurora platform did not load")
        self.hass.services.async_register("media_player", "volume_set", self.volume_set)
        self.hass.services.async_register("remote", "send_command", self.cec_send)
        self.admin = await self.hass.auth.async_create_user("Fixture admin", group_ids=[GROUP_ID_ADMIN])
        self.normal = await self.hass.auth.async_create_user("Fixture user", group_ids=[GROUP_ID_USER])
        self.readonly = await self.hass.auth.async_create_user("Fixture read-only", group_ids=[GROUP_ID_READ_ONLY])
        await self.hass.async_block_till_done()

    async def remote_status(self, request):
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TOKEN}")
        if self.app_status_unavailable:
            return web.json_response({"ok": False}, status=503)
        keys = [*KEYS, "pair"] + (["power"] if self.power_ready else [])
        return web.json_response({"ok": True, "ready_keys": keys, "diagnostics": "fixture"})

    async def remote_key(self, request):
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TOKEN}")
        command = await request.json()
        self.commands.append(command)
        if command == {"key": "power"}:
            if self.hid_power_observation:
                self.power_observe(self.hid_power_observation)
            if self.hid_power_failed:
                return web.json_response({"ok": False, "error": "fixture loss after press"}, status=409)
        return web.json_response({"ok": True})

    async def cec_send(self, call):
        self.cec_commands.append((dict(call.data), call.context.user_id))
        if self.cec_observation:
            self.power_observe(self.cec_observation)

    def power_observe(self, state):
        self.hass.states.async_set(POWER_STATE, state, {"sampled_at": time.time()})

    async def volume_set(self, call):
        entity = call.data["entity_id"]
        level = call.data["volume_level"]
        self.volumes.append((entity, level, call.context.user_id))
        self.hass.states.async_set(entity, "on", {"volume_level": level, "supported_features": 4})

    async def press(self, command, user=None, **extra):
        return await self.hass.services.async_call(
            DOMAIN, SERVICE, {"command": command, **extra}, blocking=True,
            context=Context(user_id=user.id if user else None),
        )

    async def power(self, state, user=None, **extra):
        return await self.hass.services.async_call(
            DOMAIN, POWER_SERVICE, {"state": state, **extra}, blocking=True,
            context=Context(user_id=user.id if user else None),
        )

    async def test_standard_user_and_admin_can_send_all_allowed_hid_keys(self):
        self.assertFalse(self.normal.is_admin)
        self.assertTrue(self.admin.is_admin)
        for user in (self.normal, self.admin):
            for key in KEYS:
                await self.press(key, user)
        self.assertEqual(self.commands, [{"key": key} for key in KEYS * 2])
        entity = self.hass.states.get("remote.aurora_kitchen_tv")
        self.assertCountEqual(entity.attributes["ready_keys"], KEYS)
        self.assertNotIn("diagnostics", entity.attributes)
        self.assertTrue(entity.attributes["volume_step_available"])

    async def test_requires_authenticated_user_with_control_permission(self):
        for user in (None, self.readonly):
            with self.assertRaises(Unauthorized):
                await self.press("up", user)
        self.assertEqual(self.commands, [])

    async def test_rejects_pairing_unknown_keys_and_client_supplied_target(self):
        for unsupported in ("pair", "reconnect", "diagnostics", "power", "POWER", ["up", "down"]):
            with self.assertRaises((ProbatioInvalid, VoluptuousInvalid)):
                await self.press(unsupported, self.normal)
        for extra in ({"entity_id": OTHER_TV}, {"host": "foreign"}, {"token": "foreign"}, {"repeat": 3}):
            with self.assertRaises((ProbatioInvalid, VoluptuousInvalid)):
                await self.press("up", self.normal, **extra)
        self.assertEqual(self.commands, [])

    async def test_exact_volume_steps_use_only_bound_tv_and_keep_user_context(self):
        await self.press("volume_step_up", self.normal)
        await self.press("volume_step_up", self.admin)
        await self.press("volume_step_down", self.normal)
        self.assertEqual(self.volumes, [
            (TV, 0.24, self.normal.id), (TV, 0.25, self.admin.id), (TV, 0.24, self.normal.id),
        ])
        self.assertEqual(self.hass.states.get(OTHER_TV).attributes["volume_level"], 0.55)
        self.assertEqual(self.commands, [])

    async def test_rapid_volume_presses_wait_for_delayed_telemetry(self):
        async def delayed(call):
            self.hass.async_create_task(self.publish_volume_later(call))

        self.hass.services.async_register("media_player", "volume_set", delayed)
        await asyncio.gather(self.press("volume_step_up", self.normal),
                             self.press("volume_step_up", self.admin))
        self.assertEqual([value for _, value, _ in self.volumes], [0.24, 0.25])
        self.assertEqual(self.hass.states.get(TV).attributes["volume_level"], 0.25)

    async def publish_volume_later(self, call):
        await asyncio.sleep(0.02)
        await self.volume_set(call)

    async def test_unconfirmed_volume_does_not_repeat_a_write_using_stale_state(self):
        async def no_feedback(call):
            self.volumes.append(call.data["volume_level"])

        self.hass.services.async_register("media_player", "volume_set", no_feedback)
        with patch("custom_components.aurora_bt_remote.remote.VOLUME_FEEDBACK_SECONDS", 0.02):
            with self.assertRaisesRegex(ServiceValidationError, "пока не подтвердил"):
                await self.press("volume_step_up", self.normal)
            with self.assertRaisesRegex(ServiceValidationError, "ожидает"):
                await self.press("volume_step_up", self.admin)
        self.assertEqual(self.volumes, [0.24])

    async def test_absent_volume_telemetry_fails_without_an_inexact_fallback(self):
        self.hass.states.async_set(TV, "unavailable", {"supported_features": 4})
        with self.assertRaises(ServiceValidationError):
            await self.press("volume_step_up", self.normal)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.volumes, [])

    async def test_hid_power_requires_app_opt_in_and_confirms_one_toggle(self):
        with self.assertRaisesRegex(ServiceValidationError, "Bluetooth"):
            await self.power("off", self.normal)
        self.assertEqual(self.commands, [])
        self.power_ready = True
        self.hid_power_observation = "off"
        await asyncio.gather(self.power("off", self.normal), self.power("off", self.admin))
        self.assertEqual(self.commands, [{"key": "power"}])
        self.assertEqual(self.cec_commands, [])
        self.assertEqual(self.hass.states.get(REMOTE).attributes["power_state"], "off")
        self.assertNotIn("power", self.hass.states.get(REMOTE).attributes["ready_keys"])
        self.assertTrue(self.hass.states.get(REMOTE).attributes["volume_step_available"])

    async def test_cec_wake_uses_bound_remote_and_confirmed_tv_state_for_automation(self):
        self.power_observe("off")
        with self.assertRaisesRegex(ServiceValidationError, "Apple TV"):
            await self.power("on")
        self.assertEqual(self.cec_commands, [])
        self.hass.states.async_set(APPLE_TV, "on")
        self.cec_observation = "on"
        await self.power("on")
        await self.power("on")
        self.assertEqual(self.cec_commands, [({"command": ["wakeup"], "entity_id": APPLE_TV}, None)])
        self.assertEqual(self.commands, [])
        self.assertEqual(self.hass.states.get(OTHER_TV).state, "on")
        self.assertEqual(self.hass.states.get(APPLE_TV).state, "on")

    async def test_cec_remains_visible_in_ha_with_app_offline(self):
        self.app_status_unavailable = True
        self.power_observe("off")
        self.hass.states.async_set(APPLE_TV, "on")
        await self.hass.services.async_call("homeassistant", "update_entity", {"entity_id": REMOTE}, blocking=True)
        remote = self.hass.states.get(REMOTE)
        self.assertEqual(remote.attributes["ready_keys"], [])
        self.assertFalse(remote.attributes["volume_step_available"])
        self.assertTrue(remote.attributes["power_on_available"])
        self.assertFalse(remote.attributes["power_off_available"])
        self.cec_observation = "on"
        await self.power("on", self.normal)
        self.assertEqual(self.cec_commands, [({"command": ["wakeup"], "entity_id": APPLE_TV}, self.normal.id)])

    async def test_power_requires_permission_and_rejects_caller_supplied_parameters(self):
        with self.assertRaises(Unauthorized):
            await self.power("off", self.readonly)
        for state, data in (("toggle", {}), ("off", {"entity_id": OTHER_TV}), ("on", {"transport": "cec"})):
            with self.assertRaises((ProbatioInvalid, VoluptuousInvalid)):
                await self.power(state, self.normal, **data)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.cec_commands, [])

    async def test_unavailable_stale_or_restored_tv_state_blocks_power(self):
        self.power_ready = True
        for value, attrs in [
            ("unavailable", {}), ("on", {}), ("on", {"sampled_at": time.time() - 600}),
            ("on", {"sampled_at": time.time(), "restored": True}), ("on", {"sampled_at": time.time() + 600}),
        ]:
            self.hass.states.async_set(POWER_STATE, value, attrs)
            with self.assertRaisesRegex(ServiceValidationError, "состояни"):
                await self.power("off", self.normal)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.cec_commands, [])

    async def test_failed_power_latches_until_requested_state_is_observed(self):
        self.power_ready = True
        self.hid_power_failed = True
        with self.assertRaisesRegex(ServiceValidationError, "не подтверждён"):
            await self.power("off", self.normal)
        # A new report of the same state does not settle an ambiguous press.
        self.power_observe("on")
        for desired in ("off", "on"):
            with self.assertRaisesRegex(ServiceValidationError, "предыдущей команды"):
                await self.power(desired, self.normal)
        stored = await Store(self.hass, 1, f"{DOMAIN}.power").async_load()
        self.assertEqual(stored["pending"]["state"], "off")
        self.assertEqual(self.commands, [{"key": "power"}])
        self.assertEqual(self.cec_commands, [])
        self.hass.states.async_set(POWER_STATE, "off", {"sampled_at": stored["pending"]["after"] - 1})
        with self.assertRaisesRegex(ServiceValidationError, "предыдущей команды"):
            await self.power("off", self.normal)
        self.power_observe("off")
        await self.hass.async_block_till_done()
        stored = await Store(self.hass, 1, f"{DOMAIN}.power").async_load()
        self.assertIsNone(stored["pending"])
        # Later physical changes do not re-activate the settled journal entry.
        self.power_observe("on")
        self.hid_power_failed = False
        self.hid_power_observation = "off"
        await self.power("off", self.normal)
        self.assertEqual(self.commands, [{"key": "power"}, {"key": "power"}])

    async def test_successful_hid_write_without_observation_is_not_success(self):
        self.power_ready = True
        with patch("custom_components.aurora_bt_remote.power.POWER_FEEDBACK_SECONDS", 0.05):
            with self.assertRaisesRegex(ServiceValidationError, "не подтверждён"):
                await self.power("off", self.normal)
        self.assertEqual(self.commands, [{"key": "power"}])

    async def test_legacy_core_config_leaves_both_power_routes_disabled(self):
        from custom_components.aurora_bt_remote.remote import PLATFORM_SCHEMA

        config = PLATFORM_SCHEMA({"platform": DOMAIN, "host": HOST, "token": TOKEN, "volume_entity": TV})
        self.assertEqual(config["power_on_transport"], "disabled")
        self.assertEqual(config["power_off_transport"], "disabled")
        for options in (
            {"power_off_transport": "hid"},
            {"power_on_transport": "cec", "power_state_entity": POWER_STATE},
            {"power_off_transport": "hid", "power_state_entity": TV},
        ):
            with self.assertRaises((ProbatioInvalid, VoluptuousInvalid)):
                PLATFORM_SCHEMA({**config, **options})

    async def test_corrupt_power_record_fails_closed_across_loads(self):
        from custom_components.aurora_bt_remote.power import PowerControl

        path = Path(self.hass.config.path(".storage", f"{DOMAIN}.power"))

        def write_corrupt_record():
            path.parent.mkdir(exist_ok=True)
            path.write_text("{", encoding="utf-8")

        await self.hass.async_add_executor_job(write_corrupt_record)
        for _ in range(2):
            power = PowerControl(SimpleNamespace(hass=self.hass, async_publish_power=lambda: None),
                                 POWER_STATE, {"on": "cec", "off": "hid"}, APPLE_TV)
            await power.async_start()
            with self.assertRaisesRegex(ServiceValidationError, "Сохранённое состояние"):
                await power.set_state("off", Context(), None)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.cec_commands, [])
        await self.press("ok", self.normal)
        self.assertEqual(self.commands, [{"key": "ok"}])
