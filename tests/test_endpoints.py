import asyncio
import http.client
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aurora_bt_remote import web


TOKEN = "example-token-for-tests-00000000000"


class EndpointTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.remote = SimpleNamespace(
            settings=SimpleNamespace(remote_token=TOKEN),
            lock=asyncio.Lock(),
            status=AsyncMock(return_value={"ok": True, "tv": {"connected": True}}),
            remote_status=AsyncMock(return_value={"ok": True, "ready_keys": ["up"]}),
            action=AsyncMock(return_value={"ok": True}),
            confirmation_status=Mock(return_value=None),
        )
        self.server = web.serve(self.remote, asyncio.get_running_loop(), ("127.0.0.1", 0))
        self.addAsyncCleanup(self.close)

    async def close(self):
        await asyncio.to_thread(self.server.shutdown)
        self.server.server_close()

    async def request(self, method, path, body=None, headers=None):
        def fetch():
            connection = http.client.HTTPConnection(*self.server.server_address, timeout=4)
            try:
                connection.request(method, path, body, headers or {})
                response = connection.getresponse()
                return response.status, response.read()
            finally:
                connection.close()

        return await asyncio.to_thread(fetch)

    async def test_direct_requests_cannot_spoof_ingress(self):
        status, _ = await self.request("GET", "/api/status", headers={
            "X-Forwarded-For": web.SUPERVISOR_INGRESS,
            "X-Ingress-Path": "/api/hassio_ingress/synthetic",
            "Authorization": f"Bearer {TOKEN}",
        })
        self.assertEqual(status, 403)
        self.remote.status.assert_not_called()

    async def test_remote_stays_disabled_without_token(self):
        self.remote.settings.remote_token = ""
        status, _ = await self.request("GET", "/remote/status")
        self.assertEqual(status, 403)

    async def test_remote_token_grants_only_key_and_sanitized_status(self):
        headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
        self.assertEqual(await self.request("GET", "/remote/status", headers=headers),
                         (200, b'{"ok": true, "ready_keys": ["up"]}'))
        status, _ = await self.request("POST", "/api/pair", "{}", headers)
        self.assertEqual(status, 403)
        self.remote.action.assert_not_called()
        status, _ = await self.request("POST", "/remote/key", '{"key":"up"}', headers)
        self.assertEqual(status, 200)
        self.remote.action.assert_awaited_once_with("key", {"key": "up"})

    async def test_remote_power_requires_token_and_only_accepts_a_key_field(self):
        headers = {"Content-Type": "application/json"}
        request = '{"key":"power"}'
        self.assertEqual((await self.request("POST", "/remote/key", request, headers))[0], 403)
        headers["Authorization"] = "Bearer invalid"
        self.assertEqual((await self.request("POST", "/remote/key", request, headers))[0], 403)
        headers["Authorization"] = f"Bearer {TOKEN}"
        for extra in ({"usage": 0x30}, {"target": "other"}, {"tv_address": "other"}):
            data = json.dumps({"key": "power", **extra})
            self.assertEqual((await self.request("POST", "/remote/key", data, headers))[0], 400)
        self.remote.action.assert_not_called()
        self.assertEqual((await self.request("POST", "/remote/key", request, headers))[0], 200)
        self.remote.action.assert_awaited_once_with("key", {"key": "power"})

    async def test_bond_recovery_is_ingress_only_and_targets_are_not_caller_supplied(self):
        headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json", "X-Aurora-Action": "1"}
        for action in ("recover_bond", "cancel_recovery"):
            self.assertEqual((await self.request("POST", f"/api/{action}", "{}", headers))[0], 403)
        self.remote.action.assert_not_called()
        with patch.object(web, "SUPERVISOR_INGRESS", "127.0.0.1"):
            for action in ("recover_bond", "cancel_recovery"):
                self.assertEqual((await self.request("POST", f"/api/{action}", "{}",
                                                     {"Content-Type": "application/json"}))[0], 403)
                self.assertEqual((await self.request("POST", f"/api/{action}", '{"peer":"other"}', headers))[0], 400)
            self.remote.action.assert_not_called()
            for action in ("recover_bond", "cancel_recovery"):
                self.assertEqual((await self.request("POST", f"/api/{action}", "{}", headers))[0], 200)
                self.remote.action.assert_awaited_with(action, {})

    async def test_bluetooth_switch_is_ingress_only_and_requires_boolean(self):
        headers = {"Content-Type": "application/json", "X-Aurora-Action": "1"}
        self.assertEqual((await self.request("POST", "/api/bluetooth", '{"enabled":true}', headers))[0], 403)
        with patch.object(web, "SUPERVISOR_INGRESS", "127.0.0.1"):
            for body in ('{}', '{"enabled":"true"}', '{"enabled":true,"peer":"other"}'):
                self.assertEqual((await self.request("POST", "/api/bluetooth", body, headers))[0], 400)
            self.remote.action.assert_not_called()
            self.assertEqual((await self.request("POST", "/api/bluetooth", '{"enabled":true}', headers))[0], 200)
            self.remote.action.assert_awaited_once_with("bluetooth", {"enabled": True})

    async def test_admin_can_see_the_last_recovery_result_during_a_bluez_outage(self):
        self.remote.status.side_effect = RuntimeError("BlueZ unavailable")
        self.remote.runtime = {}

        def reconnect_status():
            asyncio.get_running_loop()
            return {"bond_recovery": {"state": "failed", "reason": "bluez_lost"}}

        self.remote.reconnect_status = reconnect_status
        with patch.object(web, "SUPERVISOR_INGRESS", "127.0.0.1"):
            status, body = await self.request("GET", "/api/status")
        self.assertEqual(status, 503)
        self.assertEqual(json.loads(body)["bond_recovery"]["reason"], "bluez_lost")

    async def test_ingress_serves_panel_and_requires_action_header(self):
        with patch.object(web, "SUPERVISOR_INGRESS", "127.0.0.1"):
            status, panel = await self.request("GET", "/")
            self.assertEqual(status, 200)
            self.assertIn(b'src="panel.js"', panel)
            status, _ = await self.request("GET", "/panel.js")
            self.assertEqual(status, 200)
            self.assertEqual(await self.request("GET", "/api/status"),
                             (200, json.dumps(self.remote.status.return_value).encode()))
            headers = {"Content-Type": "application/json"}
            status, _ = await self.request("POST", "/api/pair", "{}", headers)
            self.assertEqual(status, 403)
            headers["X-Aurora-Action"] = "1"
            status, _ = await self.request("POST", "/api/pair", '{"incoming":true}', headers)
            self.assertEqual(status, 200)
            self.remote.action.assert_awaited_once_with("pair", {"incoming": True})

    async def test_confirmation_is_ingress_only_and_available_while_controller_is_locked(self):
        headers = {"Authorization": f"Bearer {TOKEN}"}
        self.assertEqual((await self.request("GET", "/api/confirmation", headers=headers))[0], 403)
        self.remote.confirmation_status.return_value = {"id": "synthetic", "code": "000042", "seconds": 10}
        with patch.object(web, "SUPERVISOR_INGRESS", "127.0.0.1"):
            async with self.remote.lock:
                status, body = await self.request("GET", "/api/confirmation")
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["confirmation"]["code"], "000042")
            status, body = await self.request("GET", "/api/status")
            self.assertEqual(status, 200)
            self.assertNotIn(b"000042", body)
            headers = {"Content-Type": "application/json"}
            status, _ = await self.request("POST", "/api/confirm", '{"id":"synthetic","accept":true}', headers)
            self.assertEqual(status, 403)
            headers["X-Aurora-Action"] = "1"
            status, _ = await self.request("POST", "/api/confirm", '{"id":"synthetic","accept":true}', headers)
            self.assertEqual(status, 200)
            self.remote.action.assert_awaited_once_with("confirm", {"id": "synthetic", "accept": True})
