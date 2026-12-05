"""Adapt HA registries and a verified Yandex Station cache."""

from collections.abc import Iterator
from typing import Any

from homeassistant import loader
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry, device_registry, entity_registry
from homeassistant.loader import IntegrationNotFound

from .const import STATION, STATION_VERSIONS
from .model import RegistryIndex
from .source import SourceError
from .values import identifier, label, stable_id


def registry_index(hass: HomeAssistant) -> RegistryIndex:
    """Read public HA registries and copy only matching evidence."""
    index = RegistryIndex(active_entities=set(hass.states.async_entity_ids()))
    entities = entity_registry.async_get(hass)
    devices = device_registry.async_get(hass)
    areas = area_registry.async_get(hass)
    for entity in entities.entities.values():
        device = devices.async_get(entity.device_id) if entity.device_id else None
        integration = (
            hass.config_entries.async_get_entry(entity.config_entry_id)
            if entity.config_entry_id
            else None
        )
        area_id = entity.area_id or (device.area_id if device else None)
        area = areas.async_get_area(area_id) if area_id else None
        domain = entity.entity_id.partition(".")[0]
        index.add(
            {
                "entity_id": entity.entity_id,
                "integration": integration.domain if integration else entity.platform,
                "device_id": device.id if device else None,
                "area_id": area_id,
                "area": label(area.name) if area else None,
                "model": label(device.model) if device else None,
                "manufacturer": label(device.manufacturer) if device else None,
                "virtual": domain
                in {"input_button", "input_boolean", "automation", "script", "scene"}
                or entity.platform in {"template", "input_button", "input_boolean"},
                "physical": bool(
                    device
                    and device.serial_number
                    and entity.platform in {"esphome", "matter", "zha", "zwave_js"}
                ),
                "disabled": entity.disabled,
            },
            identifier(entity.unique_id),
        )
    return index


async def station_cache(hass: HomeAssistant) -> Iterator[tuple[str, list[dict]]]:
    """Return projections of loaded, compatible objects without accessing their sessions."""
    entries = [
        entry
        for entry in hass.config_entries.async_entries(STATION)
        if entry.state is ConfigEntryState.LOADED and entry.unique_id
    ]
    if not entries:
        raise SourceError("station_not_loaded")
    try:
        version = str((await loader.async_get_integration(hass, STATION)).version)
    except IntegrationNotFound:
        raise SourceError("station_not_loaded") from None
    if version not in STATION_VERSIONS:
        raise SourceError("station_version_unsupported")
    data: dict[str, Any] = hass.data.get(STATION, {})

    def iterate() -> Iterator[tuple[str, list[dict]]]:
        # This iterator must be consumed synchronously, with no awaits during the projection.
        for entry in entries:
            quasar = data.get(entry.unique_id)
            if quasar is None:
                continue
            devices = getattr(quasar, "devices", None)
            scenarios = getattr(quasar, "scenarios", None)
            if isinstance(devices, list):
                page = {"devices": devices}
                if isinstance(scenarios, list):
                    page["scenarios"] = scenarios
                yield stable_id("account", STATION, entry.entry_id), [page]

    return iterate()
