"""Read-only inventory and scenario audit for Home Assistant."""

from pathlib import Path

from homeassistant.components import frontend, panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import InventoryView, register_services, websocket_read
from .const import DOMAIN, VERSION
from .queries import OPERATIONS
from .runtime import InventoryRuntime, storage

_PANEL = "yandex-smart-home-manager"
_ASSET_URL = f"/{_PANEL}-assets/panel.js"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register fixed routes once. Data routes require a live config entry."""
    hass.http.register_view(InventoryView())
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                _ASSET_URL, str(Path(__file__).parent / "frontend" / "panel.js"), False
            ),
        ]
    )
    websocket_api.async_register_command(hass, websocket_read)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Start an independent reader and expose the panel when the first is loaded."""
    runtime = entry.runtime_data = InventoryRuntime(hass, entry)
    await runtime.start()
    if not hass.services.has_service(DOMAIN, "inventory_summary"):
        register_services(hass)
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=_PANEL,
            webcomponent_name=_PANEL,
            sidebar_title="Умный дом Яндекса",
            sidebar_icon="mdi:home-search-outline",
            module_url=f"{_ASSET_URL}?v={VERSION}",
            require_admin=True,
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop only this reader and close shared entry points after the last entry."""
    await entry.runtime_data.stop()
    if not any(
        item.entry_id != entry.entry_id
        and hasattr(item, "runtime_data")
        and not item.runtime_data.closed
        for item in hass.config_entries.async_loaded_entries(DOMAIN)
    ):
        for operation in OPERATIONS:
            hass.services.async_remove(DOMAIN, operation)
        frontend.async_remove_panel(hass, _PANEL, warn_if_unknown=False)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove this entry's private inventory cache."""
    await storage(hass, entry).async_remove()
