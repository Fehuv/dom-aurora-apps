"""Load the custom component in real HA Core, with synthetic Station and OAuth data."""

import asyncio
import csv
import json
import os
import shutil
import socket
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
import pytest_asyncio
from aiohttp import ClientSession
from homeassistant import loader
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.http.config import async_get_and_load_store
from homeassistant.config_entries import SOURCE_USER, ConfigEntry, ConfigEntryState
from homeassistant.const import __version__
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import area_registry, device_registry, entity_registry
from homeassistant.setup import async_setup_component

from custom_components.yandex_smart_home_manager.application_credentials import (
    YandexImplementation,
)
from custom_components.yandex_smart_home_manager.const import (
    DOMAIN,
    SOURCE_OAUTH,
    SOURCE_STATION,
)
from custom_components.yandex_smart_home_manager.runtime import (
    InventoryRuntime,
    storage,
)
from custom_components.yandex_smart_home_manager.source import SourceError

ROOT = Path(__file__).resolve().parents[2]


@pytest_asyncio.fixture
async def ha(tmp_path, cloud_fixture, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(
        "homeassistant.bootstrap.DEFAULT_INTEGRATIONS",
        {"frontend", "brands", "labs", "recorder", "my"},
    )
    components = tmp_path / "custom_components"
    components.mkdir()
    (components / DOMAIN).symlink_to(
        ROOT / "custom_components" / DOMAIN, target_is_directory=True
    )
    station = components / "yandex_station"
    station.mkdir()
    (station / "manifest.json").write_text(
        json.dumps(
            {
                "domain": "yandex_station",
                "name": "Synthetic Station",
                "version": "3.22.2",
                "config_flow": True,
                "documentation": "https://example.invalid",
                "codeowners": [],
            }
        )
    )
    (station / "__init__.py").write_text(
        "async def async_setup_entry(hass, entry):\n"
        "    hass.data.setdefault('yandex_station', {})[entry.unique_id] = hass.data['station_fixture']\n"
        "    return True\n"
    )
    (station / "config_flow.py").write_text(
        "from homeassistant.config_entries import ConfigFlow\n"
        "class StationFlow(ConfigFlow, domain='yandex_station'):\n"
        "    pass\n"
    )
    local_storage = tmp_path / ".storage"
    local_storage.mkdir()
    (local_storage / "onboarding").write_text(
        json.dumps(
            {
                "key": "onboarding",
                "version": 4,
                "minor_version": 1,
                "data": {"done": ["user", "core_config", "integration", "analytics"]},
            }
        )
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    core = HomeAssistant(str(tmp_path))
    loader.async_setup(core)
    core.config.skip_pip = True
    core.data["station_fixture"] = SimpleNamespace(
        devices=cloud_fixture["devices"],
        scenarios=cloud_fixture["scenarios"],
    )
    config = {
        "homeassistant": {
            "name": "Synthetic Home",
            "latitude": 0.0,
            "longitude": 0.0,
            "elevation": 0,
            "unit_system": "metric",
            "time_zone": "UTC",
            "language": "en",
            "country": "GB",
        },
        "http": {"server_host": "127.0.0.1", "server_port": port},
        "frontend": {},
    }
    assert await async_from_config_dict(config, core) is core
    try:
        # Start HTTP using Core's registered startup handlers.
        await core.async_start()
        http_store = await async_get_and_load_store(core)
        if http_store.pending:
            await http_store.async_promote_pending()
        yield core, f"http://127.0.0.1:{port}"
    finally:
        await core.async_stop(force=True)


def entry(domain, data, unique_id=None):
    return ConfigEntry(
        domain=domain,
        data=data,
        title=f"Synthetic {domain}",
        source=SOURCE_USER,
        version=1,
        minor_version=1,
        unique_id=unique_id,
        options={},
        discovery_keys={},
        subentries_data=[],
    )


async def authorization(core, group):
    user = await core.auth.async_create_user(f"Synthetic {group}", group_ids=[group])
    token = await core.auth.async_create_refresh_token(user, "https://example.invalid")
    return user, core.auth.async_create_access_token(token)


async def finish_initial(runtime):
    if runtime._initial:
        await runtime._initial


async def install_station_reader(core):
    flow = await core.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert flow["type"] == "menu"
    flow = await core.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "station"}
    )
    assert flow["step_id"] == "station"
    added = await core.config_entries.flow.async_configure(flow["flow_id"], {})
    assert added["type"] == "create_entry"
    managed = added["result"]
    assert managed.state is ConfigEntryState.LOADED
    await finish_initial(managed.runtime_data)
    return managed


@pytest.mark.asyncio
async def test_real_config_flow_http_websocket_services_and_unload(ha, cloud_fixture):
    core, origin = ha
    assert __version__ == "2026.11.3"
    initial_station = entry("yandex_station", {}, unique_id="fixture-station")
    await core.config_entries.async_add(initial_station)
    assert initial_station.state is ConfigEntryState.LOADED
    area = area_registry.async_get(core).async_create("Тестовая зона")
    registry = device_registry.async_get(core)
    dr = registry.async_get_or_create(
        config_entry_id=initial_station.entry_id,
        identifiers={("fixture", "two-channel")},
        manufacturer="Test Lab",
        model="Relay R2",
    )
    registry.async_update_device(dr.id, area_id=area.id)
    entity_registry.async_get(core).async_get_or_create(
        "switch",
        "yandex_station",
        "fixture-channel-a",
        suggested_object_id="test_relay_a",
        config_entry=initial_station,
        device_id=dr.id,
    )
    admin, admin_token = await authorization(core, GROUP_ID_ADMIN)
    _, viewer_token = await authorization(core, GROUP_ID_USER)

    managed = await install_station_reader(core)

    assert admin.is_admin
    endpoint = f"{origin}/api/{DOMAIN}"
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    viewer_headers = {"Authorization": f"Bearer {viewer_token}"}

    async with ClientSession() as client:
        async with client.get(f"{endpoint}/inventory_summary") as response:
            assert response.status == 401
        async with client.get(
            f"{endpoint}/inventory_summary", headers=viewer_headers
        ) as response:
            assert response.status == 403
        async with client.get(
            f"{endpoint}/inventory_summary", headers=admin_headers
        ) as response:
            assert (
                response.status == 200
                and response.headers["Cache-Control"] == "private, no-store"
            )
            summary = await response.json()
        assert summary["counts"]["devices"] == len(cloud_fixture["devices"])
        assert summary["sources"][0]["freshness"] == "unverified"
        assert summary["sources"][0]["partial"] is True
        async with client.get(
            f"{endpoint}/list_devices?limit=1&limit=2", headers=admin_headers
        ) as response:
            assert response.status == 400
        async with client.post(
            f"{endpoint}/inventory_summary", headers=admin_headers
        ) as response:
            assert response.status == 405
        async with client.get(
            f"{endpoint}/refresh_inventory", headers=admin_headers
        ) as response:
            assert response.status == 404

        async with client.get(
            f"{origin}/api/services", headers=admin_headers
        ) as response:
            catalog = await response.json()
        services = next(
            service["services"] for service in catalog if service["domain"] == DOMAIN
        )
        assert set(services) == {
            "inventory_summary",
            "list_devices",
            "get_device",
            "list_scenarios",
            "get_scenario",
            "audit",
            "refresh_inventory",
            "pixel_status",
            "pixel_navigate",
            "pixel_stop",
            "pixel_open",
            "pixel_inspect",
            "pixel_preview",
            "pixel_execute",
        }
        assert services["inventory_summary"]["response"]["optional"] is False
        limit_selector = services["list_devices"]["fields"]["limit"]["selector"][
            "number"
        ]
        assert limit_selector["min"] == 1 and limit_selector["max"] == 200
        async with client.post(
            f"{origin}/api/services/{DOMAIN}/list_devices?return_response",
            headers=admin_headers,
            json={"limit": 1},
        ) as response:
            assert response.status == 200
            assert len((await response.json())["service_response"]["items"]) == 1

        async with client.ws_connect(f"{origin}/api/websocket") as ws:
            assert (await ws.receive_json())["type"] == "auth_required"
            await ws.send_json({"type": "auth", "access_token": admin_token})
            assert (await ws.receive_json())["type"] == "auth_ok"
            await ws.send_json({"id": 1, "type": "get_panels"})
            panels = (await ws.receive_json())["result"]
            assert panels["yandex-smart-home-manager"]["require_admin"]
            await ws.send_json(
                {
                    "id": 2,
                    "type": f"{DOMAIN}/read",
                    "operation": "audit",
                    "data": {"limit": 1},
                }
            )
            response = await ws.receive_json()
            assert response["success"]
            assert len(response["result"]["items"]) == 1

        async with client.ws_connect(f"{origin}/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": viewer_token})
            assert (await ws.receive_json())["type"] == "auth_ok"
            await ws.send_json(
                {"id": 1, "type": f"{DOMAIN}/read", "operation": "inventory_summary"}
            )
            assert not (await ws.receive_json())["success"]

        with pytest.raises(Unauthorized):
            await core.services.async_call(
                DOMAIN,
                "inventory_summary",
                {},
                blocking=True,
                return_response=True,
                context=Context(),
            )
        await core.config_entries.async_reload(managed.entry_id)
        await finish_initial(managed.runtime_data)
        async with client.get(
            f"{endpoint}/inventory_summary", headers=admin_headers
        ) as response:
            assert (await response.json())["revision"] == summary["revision"]
        async with client.get(
            f"{origin}/yandex-smart-home-manager-assets/panel.js"
        ) as response:
            assert response.status == 200

        await core.config_entries.async_remove(managed.entry_id)
        async with client.get(
            f"{endpoint}/inventory_summary", headers=admin_headers
        ) as response:
            assert response.status == 503
        assert not core.services.has_service(DOMAIN, "inventory_summary")
    assert await storage(core, managed).async_load() is None
    assert initial_station.state is ConfigEntryState.LOADED
    assert core.data["station_fixture"].devices == cloud_fixture["devices"]


@pytest.mark.asyncio
async def test_runtime_keeps_last_read_and_persists_auth_block(
    ha, snapshot, monkeypatch
):
    core, _ = ha
    managed = entry(DOMAIN, {"source": SOURCE_OAUTH, "namespace": "fixture-oauth"})
    runtime = InventoryRuntime(core, managed)
    snapshots = [{**snapshot, "findings": []}]

    mock = AsyncMock(
        side_effect=[
            snapshots,
            SourceError("rate_limited", time() + 720),
            SourceError("forbidden"),
        ]
    )
    monkeypatch.setattr(InventoryRuntime, "_build", mock)
    assert await runtime.refresh() == "refreshed"
    initial_read = runtime.read_at
    assert runtime.status()["freshness"] == "fresh"
    assert await runtime.refresh() == "cooldown"
    runtime.next_attempt = 0
    assert await runtime.refresh() == "failed"
    assert runtime.next_attempt > time() + 700
    assert runtime.status()["freshness"] == "stale"
    assert runtime.current == snapshots and runtime.read_at == initial_read
    runtime.next_attempt = 0
    assert await runtime.refresh() == "failed"
    assert await runtime.refresh() == "authorization_blocked"
    await runtime.stop()

    reloaded = InventoryRuntime(core, managed)
    await reloaded.start()
    await finish_initial(reloaded)
    assert reloaded.current == snapshots
    assert reloaded.read_at == initial_read
    assert reloaded.status()["authorization_blocked"]
    assert mock.await_count == 3
    assert "access_token" not in json.dumps(await storage(core, managed).async_load())
    await reloaded.stop()


@pytest.mark.asyncio
async def test_admin_panel_on_desktop_and_phone(ha, tmp_path):
    playwright = pytest.importorskip("playwright.async_api")
    chromium = shutil.which("chromium") or shutil.which("google-chrome")
    core, origin = ha
    station = entry("yandex_station", {}, unique_id="fixture-station")
    await core.config_entries.async_add(station)
    for device in core.data["station_fixture"].devices:
        if device.get("household_id"):
            device["house_name"] = "Учебный дом"
        if source_room := device.get("room"):
            device["room"] = {
                "id": source_room,
                "name": "Мастерская",
                "household_id": device["household_id"],
            }
    core.data["station_fixture"].devices.append(
        {
            "id": "test-injection",
            "name": '=HYPERLINK("https://example.invalid","Dummy")',
        }
    )
    await install_station_reader(core)
    _, token = await authorization(core, GROUP_ID_ADMIN)
    storage_value = json.dumps(
        {
            "access_token": token,
            "has_scope": True,
            "hassUrl": origin,
            "clientId": origin + "/",
            "expires": int((time() + 1800) * 1000),
        }
    )
    async with playwright.async_playwright() as driver:
        browser = await driver.chromium.launch(
            executable_path=chromium,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            for viewport in (
                {"width": 1440, "height": 900},
                {"width": 390, "height": 844},
            ):
                page = await browser.new_page(viewport=viewport, accept_downloads=True)
                await page.add_init_script(
                    f"localStorage.setItem('hassTokens', {json.dumps(storage_value)})"
                )
                await page.add_init_script("""
                    window.testPageErrors = [];
                    window.addEventListener("unhandledrejection", ({reason}) => {
                        window.testPageErrors.push({code: reason?.code, message: reason?.message, stack: reason?.stack});
                    });
                    window.addEventListener("error", ({message}) => window.testPageErrors.push({message}));
                """)
                await page.goto(
                    origin + "/yandex-smart-home-manager", wait_until="domcontentloaded"
                )
                panel = page.locator("yandex-smart-home-manager")
                await panel.get_by_role("heading", name="Умный дом Яндекса").wait_for(
                    timeout=15_000
                )
                await panel.get_by_role("button", name="Реле 2 канала").wait_for()
                if destination := os.environ.get("YSHM_SCREENSHOTS"):
                    filename = (
                        "desktop.png" if viewport["width"] > 400 else "mobile.png"
                    )
                    await page.screenshot(path=str(Path(destination) / filename))
                assert await page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                )
                await panel.get_by_role("button", name="По комнатам").click()
                await panel.get_by_role("button", name="Реле 2 канала").click()
                await (
                    panel.get_by_role("dialog")
                    .get_by_text("Родительское устройство")
                    .wait_for()
                )
                await panel.get_by_role("button", name="Закрыть").click()
                await panel.get_by_role("tab", name="Сценарии").click()
                await panel.get_by_role(
                    "button", name="Служебный сценарий Yandex Station"
                ).wait_for()
                await panel.get_by_role("tab", name="Находки").click()
                await panel.get_by_role(
                    "button", name="Недоступное устройство"
                ).first.wait_for()
                await panel.get_by_role("tab", name="Устройства").click()
                await panel.get_by_role("searchbox", name="Поиск").fill(
                    "Кнопка проверки"
                )
                await panel.get_by_text("1–1 из 1").wait_for()
                async with page.expect_download() as downloaded:
                    await panel.get_by_role("button", name="CSV устройств").click()
                await (await downloaded.value).save_as(tmp_path / "devices.csv")
                with (tmp_path / "devices.csv").open(
                    encoding="utf-8-sig", newline=""
                ) as stream:
                    exported = list(csv.DictReader(stream))
                assert len(exported) == 9
                assert any(
                    row["Устройство"].startswith("'=HYPERLINK") for row in exported
                )
                async with page.expect_download() as downloaded:
                    await panel.get_by_role("button", name="JSON", exact=True).click()
                await (await downloaded.value).save_as(tmp_path / "devices.json")
                payload = json.loads((tmp_path / "devices.json").read_text())
                assert len(payload["devices"]) == 9 and len(payload["scenarios"]) == 6
                assert any(item["references"] for item in payload["scenarios"])
                assert "synthetic-private-marker" not in json.dumps(payload)
                assert not await page.evaluate("window.testPageErrors")
                if destination := os.environ.get("YSHM_SCREENSHOTS"):
                    await panel.get_by_role("searchbox", name="Поиск").fill("")
                    await panel.get_by_role("tab", name="Устройства").click()
                    await panel.get_by_role("button", name="Таблица").click()
                    await panel.get_by_role("button", name="Реле 2 канала").wait_for()
                    await page.evaluate("window.scrollTo(0, 0)")
                    filename = (
                        "desktop.png" if viewport["width"] > 400 else "mobile.png"
                    )
                    await page.screenshot(
                        path=str(Path(destination) / filename), animations="disabled"
                    )
                await page.close()
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_official_oauth_flow_in_core_uses_only_read_scope(
    ha, cloud_fixture, monkeypatch
):
    core, origin = ha
    assert await async_setup_component(core, "application_credentials", {})
    await async_import_client_credential(
        core, DOMAIN, ClientCredential("fixture-id", "fixture-secret", "Test")
    )

    async def resolve(self, data):
        assert data["code"] == "fixture-only-code"
        return {
            "access_token": "fixture-oauth-token",
            "expires_in": "3600",
            "scope": "iot:view",
        }

    async def read_official(self):
        assert await self.get_token() == "fixture-oauth-token"
        return [cloud_fixture], []

    monkeypatch.setattr(YandexImplementation, "_token_request", resolve)
    monkeypatch.setattr(
        "custom_components.yandex_smart_home_manager.runtime.OfficialInventory.read",
        read_official,
    )
    flow = await core.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    flow = await core.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "official"}
    )
    assert flow["step_id"] == "pick_implementation"
    flow = await core.config_entries.flow.async_configure(
        flow["flow_id"], {"implementation": DOMAIN}
    )
    assert flow["type"] == "external"
    url = urlsplit(flow["url"])
    query = parse_qs(url.query)
    assert (url.scheme, url.netloc, url.path) == (
        "https",
        "oauth.yandex.ru",
        "/authorize",
    )
    assert query["scope"] == ["iot:view"]
    assert query["redirect_uri"] == ["https://my.home-assistant.io/redirect/oauth"]
    async with (
        ClientSession() as client,
        client.get(
            origin + "/auth/external/callback",
            params={"code": "fixture-only-code", "state": query["state"][0]},
        ) as response,
    ):
        assert response.status == 200
    finished = await core.config_entries.flow.async_configure(flow["flow_id"])
    managed = finished["result"]
    await finish_initial(managed.runtime_data)
    assert managed.runtime_data.status()["freshness"] == "fresh"
    assert managed.runtime_data.current[0]["coverage"]["inventory_complete"]
    assert managed.data["source"] == SOURCE_OAUTH
    assert "fixture-oauth-token" not in json.dumps(
        await storage(core, managed).async_load()
    )


@pytest.mark.asyncio
async def test_concurrent_refresh_performs_single_read(ha, snapshot, monkeypatch):
    core, _ = ha
    runtime = InventoryRuntime(core, entry(DOMAIN, {"source": SOURCE_STATION}))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def build(self):
        entered.set()
        await release.wait()
        return [snapshot]

    monkeypatch.setattr(InventoryRuntime, "_build", build)
    pending = asyncio.create_task(runtime.refresh())
    await entered.wait()
    assert await runtime.refresh() == "in_progress"
    release.set()
    assert await pending == "refreshed"
    assert runtime.current[0]["account"] == snapshot["account"]
    await runtime.stop()


@pytest.mark.asyncio
async def test_pixel_pairing_and_verified_navigation_over_tls(ha, monkeypatch, caplog):
    """Exercise the native HA setup, real TLS, and the same client used on Pixel."""
    import secrets
    from hashlib import sha256
    from ipaddress import IPv4Network

    from test_pixel_editor import IDENTITY, parse, scenario_screen, scenarios_page
    from test_pixel_executor import HOME, ui

    from custom_components.yandex_smart_home_manager import pixel_bridge
    from custom_components.yandex_smart_home_manager.pixel_flow import PIXEL_BRIDGE
    from tools import yshm_pixel as pixel

    core, origin = ha
    # The test binds loopback. The production interface only accepts RFC1918.
    allowed = (IPv4Network("127.0.0.0/8"),)
    monkeypatch.setattr(pixel_bridge, "PRIVATE_NETWORKS", allowed)
    monkeypatch.setattr(pixel, "LAN", allowed)
    await core.config_entries.async_add(
        entry("yandex_station", {}, unique_id="fixture-station")
    )
    managed = await install_station_reader(core)
    bridge = core.data[PIXEL_BRIDGE]
    assert bridge.status()["listening"] is False
    admin, token = await authorization(core, GROUP_ID_ADMIN)
    _, viewer_token = await authorization(core, GROUP_ID_USER)
    key = secrets.token_urlsafe(32)
    digest = sha256(key.encode("ascii")).hexdigest()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    endpoint = f"{origin}/api/config/config_entries/options/flow"
    headers = {"Authorization": f"Bearer {token}"}
    async with ClientSession() as client:
        async with client.post(
            endpoint, headers=headers, json={"handler": managed.entry_id}
        ) as response:
            assert response.status == 200
            flow = await response.json()
        assert flow["type"] == "menu"
        flow_url = f"{endpoint}/{flow['flow_id']}"
        async with client.post(
            flow_url, headers=headers, json={"next_step_id": "pixel_pair"}
        ) as response:
            assert (await response.json())["step_id"] == "pixel_pair"
        async with client.post(
            flow_url,
            headers=headers,
            json={
                "address": "127.0.0.1",
                "port": port,
                "fingerprint": digest,
            },
        ) as response:
            form = await response.json()
        assert form["step_id"] == "pixel_ticket"
        address, fingerprint = form["description_placeholders"]["ticket"].split()
        assert address == f"127.0.0.1:{port}" and len(fingerprint) == 64
        assert key not in json.dumps(form)
        async with client.post(
            f"{origin}/api/services/{DOMAIN}/pixel_status?return_response",
            headers={"Authorization": f"Bearer {viewer_token}"},
            json={},
        ) as response:
            assert response.status in (400, 401, 403)

    channel = pixel.PinnedChannel("127.0.0.1", port, fingerprint, key)
    with pytest.raises(pixel.Failure, match="authorization_failed"):
        await asyncio.to_thread(channel.request, "start", screen="home")
    wrong = pixel.PinnedChannel("127.0.0.1", port, "0" * 64, key)
    with pytest.raises(pixel.Failure, match="wrong_tls_peer"):
        await asyncio.to_thread(wrong.request, "pair")
    assert bridge.status()["paired"] is False
    assert await asyncio.to_thread(channel.request, "pair") == {"ok": True}
    with pytest.raises(pixel.Failure, match="pairing_rejected"):
        await asyncio.to_thread(channel.request, "pair")

    async def service(name, data=None, user=admin):
        return await core.services.async_call(
            DOMAIN,
            name,
            data or {},
            blocking=True,
            return_response=True,
            context=Context(user_id=user.id),
        )

    assert (await service("pixel_status"))["active"] is False

    class SyntheticPhone:
        opened = False
        taps = 0

        def open(self):
            self.opened = True

        def screen(self, timeout=12):
            assert self.opened and timeout > 0
            if self.taps == 1:
                return parse(scenarios_page()[0])
            if self.taps == 2:
                return scenario_screen(applied=True)
            if self.taps == 3:
                return scenario_screen()
            if self.taps == 4:
                return scenario_screen(draft_enabled=False)
            if self.taps == 5:
                return scenario_screen(applied=True, enabled=False)
            return pixel.parse_ui(ui(HOME))

        def tap(self, target, expires):
            assert target == (120, (170, 420, 370, 420, 520)[self.taps])
            assert pixel.now_boot() < expires
            self.taps += 1

    phone = SyntheticPhone()
    runner = asyncio.create_task(asyncio.to_thread(pixel.run_session, phone, channel))
    async with asyncio.timeout(6):
        while not (await service("pixel_status"))["active"]:
            await asyncio.sleep(0.025)
    result = await service("pixel_navigate", {"operation": "open_scenarios"})
    assert result == {
        "operation": "open_scenarios",
        "result": "verified",
        "before": "home",
        "after": "scenarios",
    }
    assert (await service("pixel_navigate", {"operation": "open_scenarios"}))[
        "result"
    ] == "already_verified"
    assert phone.taps == 1
    assert (
        await service(
            "pixel_open",
            {
                "operation": "open_scenario",
                **IDENTITY,
                "name": "Test Scenario",
            },
        )
    )["result"] == "verified"
    assert (
        await service(
            "pixel_open",
            {
                "operation": "open_scenario_editor",
                **IDENTITY,
            },
        )
    )["result"] == "verified"
    inspected = await service("pixel_inspect", IDENTITY)
    assert inspected["data"]["object"]["name"] == "Test Scenario"
    request = {"operation": "set_scenario_enabled", **IDENTITY, "enabled": False}
    preview = await service("pixel_preview", request)
    assert preview["result"] == "write_form_unverified"
    assert "plan_id" not in preview
    assert phone.taps == 3

    monkeypatch.setattr(pixel, "VERIFIED_WRITE_FORMS", {"set_scenario_enabled"})
    preview = await service("pixel_preview", request)
    assert preview["result"] == "approval_required"
    assert preview["diff"] == {"enabled": {"before": True, "after": False}}
    approval = {"plan_id": preview["plan_id"], "confirm": True}
    with pytest.raises(ServiceValidationError, match="confirmation_required"):
        await service("pixel_execute", {**approval, "confirm": False})
    other_admin, _ = await authorization(core, GROUP_ID_ADMIN)
    with pytest.raises(ServiceValidationError, match="plan_unavailable"):
        await service("pixel_execute", approval, user=other_admin)
    result = await service("pixel_execute", approval)
    assert result["result"] == "verified"
    assert result["data"]["object"] == preview["after"]
    with pytest.raises(ServiceValidationError, match="plan_unavailable"):
        await service("pixel_execute", approval)
    assert phone.taps == 5
    assert "data" not in (await service("pixel_status"))["last"]
    await service("pixel_stop")
    with pytest.raises(pixel.Failure, match="session_inactive"):
        await asyncio.wait_for(runner, 6)
    assert not (await service("pixel_status"))["active"]
    assert key not in caplog.text
    assert key not in json.dumps(await bridge.store.async_load())

    await core.config_entries.async_reload(managed.entry_id)
    assert (await service("pixel_status"))["paired"]
    assert not (await service("pixel_status"))["active"]

    assert await bridge.disable() is None
    assert not (await service("pixel_status"))["listening"]


@pytest.mark.asyncio
async def test_pixel_drops_stale_or_replayed_jobs(ha, monkeypatch):
    """Validate server freshness and one-writer behavior independently of Chrome."""
    from time import monotonic

    from probatio import Invalid

    from custom_components.yandex_smart_home_manager import pixel_bridge
    from custom_components.yandex_smart_home_manager.pixel_bridge import BridgeFailure
    from custom_components.yandex_smart_home_manager.pixel_flow import PIXEL_BRIDGE

    core, _ = ha
    await install_station_reader(core)
    bridge = core.data[PIXEL_BRIDGE]
    assert "session" in bridge._start("home")
    with pytest.raises(BridgeFailure, match="pixel_executor_upgrade_required"):
        await bridge.open("go_home", {})
    session = bridge.session
    pending = asyncio.create_task(bridge.navigate("open_scenarios"))
    await asyncio.sleep(0)
    with pytest.raises(BridgeFailure, match="operation_in_progress"):
        await bridge.navigate("open_scenarios")
    assert bridge._poll(session, "device") == {"error": "stale_screen"}
    assert (await pending)["result"] == "stale_screen"
    assert not bridge.status()["active"]

    assert "session" in bridge._start("home")
    session = bridge.session
    session.heartbeat = monotonic() - 31
    with pytest.raises(BridgeFailure, match="no_active_session"):
        await bridge.navigate("open_scenarios")

    assert "session" in bridge._start("home")
    pending = asyncio.create_task(bridge.navigate("open_scenarios"))
    await asyncio.sleep(0)
    job = bridge._poll(bridge.session, "home")
    assert bridge._claim(job["job"], "home")["ok"]
    assert bridge._claim(job["job"], "home") == {"error": "claim_rejected"}
    assert (await pending)["result"] == "claim_rejected"
    assert not bridge.status()["active"]

    assert "session" in bridge._start("home")
    monkeypatch.setattr(pixel_bridge, "JOB_WINDOW", 0.02)
    assert (await bridge.navigate("open_scenarios"))["result"] == "operation_timeout"
    assert not bridge.status()["active"]

    admin, _ = await authorization(core, GROUP_ID_ADMIN)
    with pytest.raises(Invalid):
        await core.services.async_call(
            DOMAIN,
            "pixel_navigate",
            {"operation": "open_scenarios; arbitrary"},
            blocking=True,
            return_response=True,
            context=Context(user_id=admin.id),
        )


@pytest.mark.asyncio
async def test_pixel_editor_revokes_plan_and_reports_an_ambiguous_save(ha):
    """Late or repeated save claims cannot produce a second write."""
    from time import monotonic

    from test_pixel_editor import DEVICE, HOUSE

    from custom_components.yandex_smart_home_manager.pixel_bridge import (
        BridgeFailure,
        Plan,
    )
    from custom_components.yandex_smart_home_manager.pixel_flow import PIXEL_BRIDGE

    core, _ = ha
    await install_station_reader(core)
    bridge = core.data[PIXEL_BRIDGE]
    bridge._start("home", editor=True)
    session = bridge.session
    session.screen = "scenario_editor"
    arguments = {
        "before": {
            "id": DEVICE,
            "house_id": HOUSE,
            "house": "Test House",
            "name": "Test",
            "enabled": True,
        },
        "changes": {"enabled": False},
        "revision": "0" * 64,
    }
    plan_id = "1" * 32
    bridge.plan = Plan(
        plan_id, "owner", session.id, monotonic() - 1, "set_scenario_enabled", arguments
    )
    with pytest.raises(BridgeFailure, match="plan_unavailable"):
        await bridge.execute("owner", plan_id, True)
    bridge.plan = Plan(
        plan_id,
        "owner",
        session.id,
        monotonic() + 60,
        "set_scenario_enabled",
        arguments,
    )
    pending = asyncio.create_task(bridge.execute("owner", plan_id, True))
    await asyncio.sleep(0)
    job = bridge._poll(session, "scenario_editor")
    assert bridge._claim(job["job"], "scenario_editor", "enabled")["ok"]
    assert bridge._claim(job["job"], "scenario_editor", "save")["ok"]
    assert bridge._claim(job["job"], "scenario_editor", "save") == {
        "error": "claim_rejected"
    }
    assert (await pending)["result"] == "save_unverified"
    assert not bridge.status()["active"]
    with pytest.raises(BridgeFailure, match="plan_unavailable"):
        await bridge.execute("owner", plan_id, True)
