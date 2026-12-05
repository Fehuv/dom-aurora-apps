import asyncio
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


class ServiceValidationError(Exception):
    pass


class Unauthorized(Exception):
    pass


core = ModuleType("homeassistant.core")
core.SupportsResponse = SimpleNamespace(ONLY=object())
exceptions = ModuleType("homeassistant.exceptions")
exceptions.ServiceValidationError = ServiceValidationError
exceptions.Unauthorized = Unauthorized
with patch.dict(sys.modules, {"homeassistant.core": core, "homeassistant.exceptions": exceptions}):
    from custom_components.dom_aurora_bridge import domovoy_diagnostics as diagnostics


def health_reply(**extra):
    return {
        "schema_version": 1,
        "profile": "health",
        "status": "ok",
        "checked_at": "2026-12-04T06:00:00Z",
        "data": {
            "wakeword_version": "0.4.1",
            "quasar_bridge_version": "0.8.2",
            "wakeword_processes": 2,
            "quasar_bridge_processes": 1,
            "station_utc_offset_seconds": 10800,
        },
        **extra,
    }


class ProtocolTests(unittest.TestCase):
    def test_strict_envelope_and_versions(self):
        baseline = health_reply()
        self.assertEqual(diagnostics._station_response(json.dumps(baseline).encode(), "health"), baseline)
        for value in [
            health_reply(schema_version=True),
            health_reply(schema_version=2),
            health_reply(profile="wakeword_config"),
            health_reply(checked_at="2026-02-31T06:00:00Z"),
            health_reply(private_token="fixture-secret"),
            health_reply(data={**baseline["data"], "quasar_bridge_version": "0.9.9"}),
            health_reply(data={**baseline["data"], "wakeword_processes": True}),
            health_reply(data={**baseline["data"], "transcript": "private-fixture"}),
        ]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                diagnostics._station_response(json.dumps(value).encode(), "health")
        with self.assertRaises(ValueError):
            diagnostics._station_response(b'{"profile":"health","profile":"health"}', "health")

    def test_missing_data_does_not_become_a_zero_count(self):
        for status, reason in [
            ("unavailable", "state_unavailable"),
            ("unsupported", "no_correlation_source"),
        ]:
            reply = {
                "schema_version": 1, "profile": "activation_summary", "status": status,
                "checked_at": "2026-12-04T06:00:00Z", "reason": reason,
            }
            parsed = diagnostics._station_response(json.dumps(reply).encode(), "activation_summary")
            self.assertNotIn("data", parsed)

    def test_local_target_and_fixed_dedicated_ssh_args(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            path = directory / "target.json"
            self.assertEqual(diagnostics._load_target(directory), (None, "station_not_configured"))
            for content in (
                "[]", "broken", '{"host":"example.test","port":true,"user":"root"}',
                '{"host":"station.test ; id","port":22,"user":"root"}',
                '{"host":"station.test","port":22,"user":"root","path":"/etc/passwd"}',
            ):
                path.write_text(content)
                self.assertEqual(diagnostics._load_target(directory), (None, "invalid_target"))
            path.write_text('{"host":"station.test","port":22,"user":"domovoy"}')
            target, problem = diagnostics._load_target(directory)
            self.assertIsNone(problem)
            args = diagnostics._ssh_args(target, "health")
            self.assertEqual(args[-3:], ("--", "station.test", "domovoy-health"))
            self.assertIn("StrictHostKeyChecking=yes", args)
            self.assertIn("IdentityAgent=none", args)
            self.assertIn("ClearAllForwardings=yes", args)
            self.assertIn(str(directory / "id_ed25519"), args)
            with self.assertRaises(ValueError):
                diagnostics._ssh_args(target, "health; cat /etc/passwd")


class FakeProcess:
    def __init__(self, output, exit_code, hangs=False):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(output)
        self.returncode = None
        if not hangs:
            self.stdout.feed_eof()
        self.exit_code = exit_code

    async def wait(self):
        if self.returncode is None:
            self.returncode = self.exit_code
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.stdout.feed_eof()


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_results(self):
        target = diagnostics.Target("station.test", 22, "domovoy", Path("/test"))
        for process, status, reason in [
            (FakeProcess(b"", 255), "unavailable", "ssh_unavailable"),
            (FakeProcess(b" " * (diagnostics._LIMIT + 1), 0), "error", "invalid_response"),
            (FakeProcess(b'{"private":"fixture-secret"}', 0), "error", "invalid_response"),
            (FakeProcess(b"", 0, hangs=True), "unavailable", "timeout"),
        ]:
            with (
                patch.object(diagnostics.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)),
                patch.object(diagnostics, "_TIMEOUT", 0.02),
            ):
                result = await diagnostics._query(target, "health")
                self.assertEqual(result, {"status": status, "reason": reason})
                self.assertIsNotNone(process.returncode)

    async def test_success_preserves_station_and_ha_clocks_separately(self):
        target = diagnostics.Target("station.test", 22, "domovoy", Path("/test"))
        process = FakeProcess(json.dumps(health_reply()).encode(), 0)
        with patch.object(diagnostics.asyncio, "create_subprocess_exec", AsyncMock(return_value=process)):
            result = await diagnostics._query(target, "health")
        self.assertEqual(result["station_checked_at"], "2026-12-04T06:00:00Z")
        self.assertNotIn("checked_at", result)


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.handlers = {
            ("dom_aurora_bridge", name): object()
            for name in ("status", "diagnostic", "profile", "check_connection")
        }
        self.baseline = self.handlers.copy()

        def register(domain, service, handler, *, supports_response):
            self.assertIs(supports_response, core.SupportsResponse.ONLY)
            self.handlers[(domain, service)] = handler

        self.auth = AsyncMock(return_value=SimpleNamespace(is_active=True, is_admin=True))
        self.hass = SimpleNamespace(
            services=SimpleNamespace(
                async_register=register,
                async_remove=lambda domain, service: self.handlers.pop((domain, service)),
                has_service=lambda domain, service: (domain, service) in self.handlers,
            ),
            async_add_executor_job=AsyncMock(return_value=(None, "station_not_configured")),
            config=SimpleNamespace(path=lambda name: f"/test/{name}"),
            auth=SimpleNamespace(async_get_user=self.auth),
        )

    async def invoke(self, service, data, user_id="admin"):
        handler = self.handlers[("dom_aurora_bridge", service)]
        return await handler(SimpleNamespace(
            service=service, data=data, context=SimpleNamespace(user_id=user_id)
        ))

    async def test_registration_admin_only_and_unload_keeps_router_services(self):
        unregister = await diagnostics.async_register_domovoy_diagnostics(self.hass)
        with self.assertRaises(RuntimeError):
            await diagnostics.async_register_domovoy_diagnostics(self.hass)
        with self.assertRaises(Unauthorized):
            await self.invoke("domovoy_status", {}, user_id=None)
        for user in [None, SimpleNamespace(is_active=False, is_admin=True),
                     SimpleNamespace(is_active=True, is_admin=False)]:
            self.auth.return_value = user
            with self.assertRaises(Unauthorized):
                await self.invoke("domovoy_status", {})
        self.auth.return_value = SimpleNamespace(is_active=True, is_admin=True)
        for data in [{"profile": "unregistered"}, {"profile": "health; id"},
                     {"profile": "health", "path": "/etc/passwd"}, {"profile": ["health"]}]:
            with self.assertRaisesRegex(ServiceValidationError, "^Invalid Domovoy diagnostics parameters$"):
                await self.invoke("domovoy_diagnostic", data)
        result = await self.invoke("domovoy_status", {})
        self.assertEqual((result["status"], result["reason"]), ("unavailable", "station_not_configured"))
        self.assertNotIn("station_checked_at", result)
        result = await self.invoke("domovoy_diagnostic", {"profile": "activation_summary"})
        self.assertEqual((result["status"], result["reason"]), ("error", "rate_limited"))
        unregister()
        self.assertEqual(self.handlers, self.baseline)

    async def test_single_flight_even_after_interval(self):
        self.hass.async_add_executor_job.return_value = (Mock(), None)
        await diagnostics.async_register_domovoy_diagnostics(self.hass)
        started = asyncio.Event()
        release = asyncio.Event()

        async def query(*args):
            started.set()
            await release.wait()
            return {"status": "unavailable", "reason": "timeout"}

        with patch.object(diagnostics, "_query", query), patch.object(diagnostics, "_INTERVAL", 0):
            first = asyncio.create_task(self.invoke("domovoy_status", {}))
            await started.wait()
            blocked = await self.invoke("domovoy_diagnostic", {"profile": "wakeword_config"})
            release.set()
            self.assertEqual(blocked["reason"], "rate_limited")
            self.assertEqual((await first)["reason"], "timeout")
