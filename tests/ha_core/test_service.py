"""Run against the actual HA Core image with an isolated add-on HTTP fixture."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ThreadedResolver, web
from probatio import Invalid as ProbatioInvalid
from voluptuous import Invalid as VoluptuousInvalid
from homeassistant import loader
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY, GROUP_ID_USER
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized


DOMAIN = "aurora_bt_remote"
SERVICE = "send_key"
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
        config = {"remote": [{"platform": DOMAIN, "host": HOST, "token": TOKEN, "volume_entity": TV}]}
        # The container has only loopback. Resolve the fixture through /etc/hosts
        # while keeping the real Core HTTP client and service dispatcher.
        with patch("homeassistant.helpers.aiohttp_client._async_make_resolver", side_effect=lambda _hass: LoopbackResolver()):
            self.assertIs(await async_from_config_dict(config, self.hass), self.hass)
            await self.hass.async_block_till_done()
        self.assertTrue(self.hass.services.has_service(DOMAIN, SERVICE), "Aurora platform did not load")
        self.hass.services.async_register("media_player", "volume_set", self.volume_set)
        self.admin = await self.hass.auth.async_create_user("Fixture admin", group_ids=[GROUP_ID_ADMIN])
        self.normal = await self.hass.auth.async_create_user("Fixture user", group_ids=[GROUP_ID_USER])
        self.readonly = await self.hass.auth.async_create_user("Fixture read-only", group_ids=[GROUP_ID_READ_ONLY])
        await self.hass.async_block_till_done()

    async def remote_status(self, request):
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TOKEN}")
        return web.json_response({"ok": True, "ready_keys": [*KEYS, "pair"], "diagnostics": "fixture"})

    async def remote_key(self, request):
        self.assertEqual(request.headers.get("Authorization"), f"Bearer {TOKEN}")
        self.commands.append(await request.json())
        return web.json_response({"ok": True})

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
        for unsupported in ("pair", "reconnect", "diagnostics", "POWER", ["up", "down"]):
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
