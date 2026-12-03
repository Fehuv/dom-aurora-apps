"""Send allow-listed commands through the add-on's internal HTTP API."""

import asyncio
import logging
from datetime import timedelta
from math import isclose

import aiohttp
import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.media_player.const import ATTR_MEDIA_VOLUME_LEVEL, MediaPlayerEntityFeature
from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_HOLD_SECS,
    ATTR_NUM_REPEATS,
    DEFAULT_DELAY_SECS,
    PLATFORM_SCHEMA,
    RemoteEntity,
)
from homeassistant.const import (
    ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES, CONF_HOST, CONF_NAME, CONF_TOKEN,
    STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN,
)
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event

from .power import POWER_STATES, PowerControl

DOMAIN = "aurora_bt_remote"
SERVICE_SEND_KEY = "send_key"
SERVICE_SET_POWER = "set_power"
CONF_VOLUME_ENTITY = "volume_entity"
CONF_POWER_STATE_ENTITY = "power_state_entity"
CONF_POWER_CEC_REMOTE = "power_cec_remote"
CONF_POWER_ON = "power_on_transport"
CONF_POWER_OFF = "power_off_transport"
ATTR_COMMAND = "command"
SCAN_INTERVAL = timedelta(seconds=5)
DEFAULT_HOST = "abf2067d-aurora-bt-remote.local.hass.io"
KEYS = frozenset({
    "up", "down", "left", "right", "ok", "back", "home", "menu",
    "volume_up", "volume_down", "mute", "play_pause", "next", "previous",
})
VOLUME_STEPS = {"volume_step_up": 0.01, "volume_step_down": -0.01}
VOLUME_FEEDBACK_SECONDS = 5
_LOGGER = logging.getLogger(__name__)
SERVICE_SCHEMA = vol.Schema({
    vol.Required(ATTR_COMMAND): vol.All(str, vol.In(sorted(KEYS | VOLUME_STEPS.keys()))),
})
POWER_SCHEMA = vol.Schema({vol.Required("state"): vol.In(POWER_STATES)})


def validate_power_config(config):
    transports = {config[CONF_POWER_ON], config[CONF_POWER_OFF]} - {"disabled"}
    if transports and CONF_POWER_STATE_ENTITY not in config:
        raise vol.Invalid("A verified TV power sensor is required", path=[CONF_POWER_STATE_ENTITY])
    if "cec" in transports and CONF_POWER_CEC_REMOTE not in config:
        raise vol.Invalid("An Apple TV remote is required for CEC", path=[CONF_POWER_CEC_REMOTE])
    return config


PLATFORM_SCHEMA = vol.All(PLATFORM_SCHEMA.extend({
    vol.Optional(CONF_NAME, default="Aurora Kitchen TV"): str,
    vol.Optional(CONF_HOST, default=DEFAULT_HOST):
        vol.Match(r"^[a-z0-9]+-aurora-bt-remote(?:\.local)?\.hass\.io\Z"),
    vol.Required(CONF_TOKEN): vol.Match(r"^[A-Za-z0-9_-]{32,128}\Z"),
    vol.Optional(CONF_VOLUME_ENTITY): vol.Match(r"^media_player\.[a-z0-9_]+\Z"),
    vol.Optional(CONF_POWER_STATE_ENTITY): vol.Match(r"^binary_sensor\.[a-z0-9_]+\Z"),
    vol.Optional(CONF_POWER_CEC_REMOTE): vol.Match(r"^remote\.[a-z0-9_]+\Z"),
    vol.Optional(CONF_POWER_ON, default="disabled"): vol.In(("disabled", "hid", "cec")),
    vol.Optional(CONF_POWER_OFF, default="disabled"): vol.In(("disabled", "hid", "cec")),
}), validate_power_config)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    remote = AuroraRemote(
        async_get_clientsession(hass), config[CONF_HOST], config[CONF_TOKEN], config[CONF_NAME],
        config.get(CONF_VOLUME_ENTITY),
    )
    routes = {STATE_ON: config[CONF_POWER_ON], STATE_OFF: config[CONF_POWER_OFF]}
    if any(route != "disabled" for route in routes.values()):
        remote.power = PowerControl(remote, config[CONF_POWER_STATE_ENTITY], routes, config.get(CONF_POWER_CEC_REMOTE))
    async_add_entities([remote], update_before_add=True)


class AuroraRemote(RemoteEntity):
    """The entity reflects control readiness and never infers television power."""

    _attr_available = False
    _attr_is_on = False
    _attr_unique_id = "aurora_kitchen_tv"

    def __init__(self, session, host, token, name, volume_entity=None):
        self.session = session
        self.base_url = f"http://{host}:8099/remote"
        self.headers = {"Authorization": f"Bearer {token}"}
        self._attr_name = name
        self.volume_entity = volume_entity
        self.command_lock = asyncio.Lock()
        self._volume_lock = asyncio.Lock()
        self._unconfirmed_volume = None
        self.power = None
        self.power_hid_ready = False
        self._app_available = False

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        if self.power is not None:
            try:
                await self.power.async_start()
            except (HomeAssistantError, NotImplementedError, OSError, ValueError):
                self.power.storage_ready = False
                _LOGGER.exception("Could not load Aurora's optional TV power state")
        self.async_publish_power()
        self.hass.services.async_register(DOMAIN, SERVICE_SEND_KEY, self.async_press, SERVICE_SCHEMA)
        self.hass.services.async_register(DOMAIN, SERVICE_SET_POWER, self.async_set_power, POWER_SCHEMA)

    async def async_will_remove_from_hass(self):
        self.hass.services.async_remove(DOMAIN, SERVICE_SEND_KEY)
        self.hass.services.async_remove(DOMAIN, SERVICE_SET_POWER)
        await super().async_will_remove_from_hass()

    async def check_control(self, context, *, allow_internal=False):
        user_id = context.user_id
        # Authenticated HA network calls carry a user. Internal automations
        # with no user can request the same fixed, commissioned operation.
        if user_id is None and allow_internal:
            return None
        user = await self.hass.auth.async_get_user(user_id) if user_id else None
        if user is None or not user.is_active or not user.permissions.check_entity(self.entity_id, POLICY_CONTROL):
            raise Unauthorized(context=context, entity_id=self.entity_id, permission=POLICY_CONTROL)
        return user

    async def async_set_power(self, call):
        user = await self.check_control(call.context, allow_internal=True)
        if self.power is None:
            raise ServiceValidationError("Локальное питание ТВ не настроено")
        await self.power.set_state(call.data["state"], call.context, user)

    def power_attributes(self):
        if self.power is None:
            return {"power_pending": False, "power_on_available": False, "power_off_available": False}
        return self.power.attributes()

    def refresh_availability(self):
        # CEC is independent of the App. Keep its controls and power status
        # visible when the App is offline without reporting ready HID keys.
        cec_available = self.power is not None and "cec" in self.power.routes.values() and self.power.cec_connected()
        self._attr_available = self._app_available or cec_available

    @callback
    def async_publish_power(self):
        self.refresh_availability()
        attributes = self._attr_extra_state_attributes.copy()
        attributes.pop("power_state", None)
        attributes.update(self.power_attributes())
        self._attr_extra_state_attributes = attributes
        self.async_write_ha_state()

    async def async_press(self, call):
        user = await self.check_control(call.context)
        command = call.data[ATTR_COMMAND]
        if command in VOLUME_STEPS:
            if self.volume_entity and not user.permissions.check_entity(self.volume_entity, POLICY_CONTROL):
                raise Unauthorized(context=call.context, entity_id=self.volume_entity, permission=POLICY_CONTROL)
            await self.async_step_volume(VOLUME_STEPS[command], call.context)
            return
        try:
            await self.async_send_command([command])
        except HomeAssistantError as exc:
            raise ServiceValidationError("Команда Bluetooth недоступна для выбранного ТВ") from exc

    def volume_level(self):
        if self.volume_entity is None:
            return None
        state = self.hass.states.get(self.volume_entity)
        if state is None or state.state in {STATE_OFF, STATE_UNKNOWN, STATE_UNAVAILABLE}:
            return None
        features = state.attributes.get(ATTR_SUPPORTED_FEATURES)
        level = state.attributes.get(ATTR_MEDIA_VOLUME_LEVEL)
        if (not isinstance(features, int) or not features & MediaPlayerEntityFeature.VOLUME_SET
                or type(level) not in (float, int) or not 0 <= level <= 1):
            return None
        return level

    async def async_step_volume(self, step, context):
        async with self._volume_lock:
            level = self.volume_level()
            if level is None:
                raise ServiceValidationError("Точная громкость выбранного ТВ недоступна")
            state = self.hass.states.get(self.volume_entity)
            baseline = (level, state.last_reported)
            if self._unconfirmed_volume == baseline:
                raise ServiceValidationError("Home Assistant ожидает новое значение громкости ТВ")
            updated = min(1, max(0, round(level + step, 6)))
            if isclose(updated, level, rel_tol=0, abs_tol=1e-6):
                return
            feedback = asyncio.get_running_loop().create_future()

            @callback
            def observe_volume(_event):
                current = self.volume_level()
                if current is not None and not feedback.done() and not isclose(current, level, rel_tol=0, abs_tol=1e-6):
                    feedback.set_result(isclose(current, updated, rel_tol=0, abs_tol=1e-6))

            unsubscribe = async_track_state_change_event(self.hass, [self.volume_entity], observe_volume)
            self._unconfirmed_volume = baseline
            try:
                async with asyncio.timeout(VOLUME_FEEDBACK_SECONDS):
                    await self.hass.services.async_call(
                        "media_player", "volume_set", {ATTR_MEDIA_VOLUME_LEVEL: updated},
                        target={ATTR_ENTITY_ID: self.volume_entity}, blocking=True, context=context,
                    )
                    observe_volume(None)
                    matched = await feedback
            except TimeoutError:
                raise ServiceValidationError("ТВ пока не подтвердил изменение громкости") from None
            finally:
                unsubscribe()
            self._unconfirmed_volume = None
            if not matched:
                raise ServiceValidationError("ТВ сообщил другое значение громкости")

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
        keys = []
        self.power_hid_ready = False
        try:
            data = await self.request("GET", "/status")
        except HomeAssistantError:
            self._app_available = False
        else:
            self._app_available = True
            reported = data.get("ready_keys")
            if isinstance(reported, list):
                keys = [key for key in reported if isinstance(key, str) and key in KEYS]
                self.power_hid_ready = "power" in reported
        self._attr_is_on = bool(keys)
        self.refresh_availability()
        self._attr_extra_state_attributes = {
            "ready_keys": keys,
            "volume_step_available": self._app_available and self.volume_level() is not None,
            **self.power_attributes(),
        }

    async def async_send_command(self, command, **kwargs):
        keys = list(command)
        if not keys or any(key not in KEYS for key in keys):
            raise HomeAssistantError("Unsupported Aurora remote command")
        if kwargs.get(ATTR_HOLD_SECS, 0):
            raise HomeAssistantError("Aurora remote only supports short key presses")
        repeats = kwargs.get(ATTR_NUM_REPEATS, 1)
        delay = kwargs.get(ATTR_DELAY_SECS, DEFAULT_DELAY_SECS)
        async with self.command_lock:
            for repeat in range(repeats):
                for index, key in enumerate(keys):
                    if repeat or index:
                        await asyncio.sleep(delay)
                    await self.request("POST", "/key", json={"key": key})

    async def async_turn_on(self, **kwargs):
        raise HomeAssistantError("Aurora cannot turn on the television")

    async def async_turn_off(self, **kwargs):
        raise HomeAssistantError("Aurora cannot turn off the television")
