"""Send allow-listed commands through the add-on's internal HTTP API."""

import asyncio

import aiohttp
import voluptuous as vol

from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_HOLD_SECS,
    ATTR_NUM_REPEATS,
    DEFAULT_DELAY_SECS,
    PLATFORM_SCHEMA,
    RemoteEntity,
)
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_TOKEN
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

DEFAULT_HOST = "abf2067d-aurora-bt-remote.local.hass.io"
KEYS = frozenset({
    "up", "down", "left", "right", "ok", "back", "home", "menu",
    "volume_up", "volume_down", "mute", "play_pause", "next", "previous",
})
PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend({
    vol.Optional(CONF_NAME, default="Aurora Kitchen TV"): str,
    vol.Optional(CONF_HOST, default=DEFAULT_HOST):
        vol.Match(r"^[a-z0-9]+-aurora-bt-remote(?:\.local)?\.hass\.io\Z"),
    vol.Required(CONF_TOKEN): vol.Match(r"^[A-Za-z0-9_-]{32,128}\Z"),
})


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    remote = AuroraRemote(
        async_get_clientsession(hass), config[CONF_HOST], config[CONF_TOKEN], config[CONF_NAME],
    )
    async_add_entities([remote], update_before_add=True)


class AuroraRemote(RemoteEntity):
    """The entity reflects control readiness and never infers television power."""

    _attr_available = False
    _attr_is_on = False
    _attr_unique_id = "aurora_kitchen_tv"

    def __init__(self, session, host, token, name):
        self.session = session
        self.base_url = f"http://{host}:8099/remote"
        self.headers = {"Authorization": f"Bearer {token}"}
        self._attr_name = name
        self._command_lock = asyncio.Lock()

    async def request(self, method, path, **kwargs):
        try:
            async with self.session.request(
                method, self.base_url + path, headers=self.headers,
                timeout=aiohttp.ClientTimeout(total=8), allow_redirects=False, **kwargs,
            ) as response:
                if response.status == 403:
                    raise HomeAssistantError("Aurora remote token is rejected")
                data = await response.json()
                if not isinstance(data, dict):
                    raise ValueError("Unexpected Aurora response")
                if response.status != 200 or data.get("ok") is not True:
                    raise HomeAssistantError(data.get("error") or "Aurora remote command failed")
                return data
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise HomeAssistantError("Aurora remote add-on is unavailable") from exc

    async def async_update(self):
        try:
            data = await self.request("GET", "/status")
        except HomeAssistantError:
            self._attr_available = False
            self._attr_is_on = False
        else:
            self._attr_available = True
            self._attr_is_on = bool(data.get("ready_keys"))

    async def async_send_command(self, command, **kwargs):
        keys = list(command)
        if not keys or any(key not in KEYS for key in keys):
            raise HomeAssistantError("Unsupported Aurora remote command")
        if kwargs.get(ATTR_HOLD_SECS, 0):
            raise HomeAssistantError("Aurora remote only supports short key presses")
        repeats = kwargs.get(ATTR_NUM_REPEATS, 1)
        delay = kwargs.get(ATTR_DELAY_SECS, DEFAULT_DELAY_SECS)
        async with self._command_lock:
            for repeat in range(repeats):
                for index, key in enumerate(keys):
                    if repeat or index:
                        await asyncio.sleep(delay)
                    await self.request("POST", "/key", json={"key": key})

    async def async_turn_on(self, **kwargs):
        raise HomeAssistantError("Aurora cannot turn on the television")

    async def async_turn_off(self, **kwargs):
        raise HomeAssistantError("Aurora cannot turn off the television")
