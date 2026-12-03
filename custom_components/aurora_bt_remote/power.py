"""Set confirmed TV power through a single commissioned local route."""

import asyncio
import logging
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

POWER_STATES = (STATE_ON, STATE_OFF)
CEC_COMMANDS = {STATE_ON: "wakeup", STATE_OFF: "suspend"}
POWER_STATE_MAX_AGE = 30
POWER_FEEDBACK_SECONDS = 15
STORE_KEY = "aurora_bt_remote.power"
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PowerObservation:
    state: str
    sampled_at: float


class PowerControl:
    """Power state is independent of HID readiness and the Apple TV connection."""

    def __init__(self, remote, state_entity, routes, cec_remote):
        self.remote = remote
        self.state_entity = state_entity
        self.routes = routes
        self.cec_remote = cec_remote
        self.lock = asyncio.Lock()
        self.pending = None
        self.storage_ready = False

    async def async_start(self):
        hass = self.remote.hass
        store = Store(hass, 1, STORE_KEY, atomic_writes=True)
        data = await store.async_load()
        if data is None:
            # Store renames a corrupt record before returning None. An
            # unreadable attempt must not be treated as a first installation.
            path = Path(store.path)
            if await hass.async_add_executor_job(lambda: any(path.parent.glob(f"{path.name}.corrupt.*"))):
                return
        if data is not None and (not isinstance(data, dict) or "pending" not in data):
            return
        self.pending = data.get("pending") if data else None
        self.storage_ready = self.pending is None or (
            isinstance(self.pending, dict)
            and self.pending.get("source") == self.state_entity
            and self.pending.get("state") in POWER_STATES
            and type(self.pending.get("after")) in (float, int)
        )
        observed = [self.state_entity]
        if self.cec_remote is not None:
            observed.append(self.cec_remote)
        self.remote.async_on_remove(async_track_state_change_event(hass, observed, self._async_state_changed))

    @callback
    def _async_state_changed(self, _event):
        self.async_schedule_settlement()
        self.remote.async_publish_power()

    @callback
    def async_schedule_settlement(self):
        if self.storage_ready and not self.lock.locked() and self.pending is not None and self.confirmed(self.snapshot()):
            self.remote.hass.async_create_task(self.async_settle(self.pending), "Settle the Aurora TV power operation")

    async def async_settle(self, record):
        async with self.lock:
            if self.pending is not record:
                return
            try:
                await self.save_pending(None)
            except (HomeAssistantError, OSError):
                _LOGGER.exception("Could not settle the recorded Aurora power operation")
        self.remote.async_publish_power()

    def snapshot(self):
        state = self.remote.hass.states.get(self.state_entity)
        if state is None or state.state not in POWER_STATES:
            return None
        # Use when the source sampled the TV, not when HA wrote the entity.
        # Restored or retained data can carry a new HA last_reported timestamp.
        actual_sample = state.attributes.get("sampled_at")
        if type(actual_sample) not in (float, int) or state.attributes.get("restored") or state.attributes.get("assumed_state"):
            return None
        now = dt_util.utcnow().timestamp()
        if not now - POWER_STATE_MAX_AGE <= actual_sample <= now:
            return None
        return PowerObservation(state.state, actual_sample)

    def confirmed(self, snapshot):
        return (snapshot is not None and snapshot.state == self.pending["state"]
                and snapshot.sampled_at > self.pending["after"])

    def cec_connected(self):
        hass = self.remote.hass
        state = hass.states.get(self.cec_remote)
        if state is None or state.state != STATE_ON:
            return False
        entry = er.async_get(hass).async_get(self.cec_remote)
        return entry is not None and entry.platform == "apple_tv"

    def attributes(self):
        actual = self.snapshot()
        pending = self.lock.locked() or (self.storage_ready and self.pending is not None and not self.confirmed(actual))
        attributes = {"power_pending": pending}
        if actual is not None:
            attributes["power_state"] = actual.state
        for requested in POWER_STATES:
            route = self.routes[requested]
            available = (route == "hid" and self.remote.power_hid_ready) or (route == "cec" and self.cec_connected())
            attributes[f"power_{requested}_available"] = self.storage_ready and actual is not None and not pending and available
        return attributes

    async def save_pending(self, pending):
        data = {"pending": pending}
        hass = self.remote.hass
        await Store(hass, 1, STORE_KEY, atomic_writes=True).async_save(data)
        # HA Store logs disk-write failures. Verify the record before a toggle
        # so a restart also preserves the lock after an ambiguous outcome.
        if await Store(hass, 1, STORE_KEY).async_load() != data:
            raise ServiceValidationError("Не удалось сохранить состояние команды питания ТВ")
        self.pending = pending

    async def set_state(self, requested, context, user):
        try:
            async with self.lock:
                await self._set_state(requested, context, user)
        finally:
            self.async_schedule_settlement()
            self.remote.async_publish_power()

    async def _set_state(self, requested, context, user):
        if not self.storage_ready:
            raise ServiceValidationError("Сохранённое состояние команд питания ТВ недоступно")
        actual = self.snapshot()
        if self.pending is not None:
            if not self.confirmed(actual):
                raise ServiceValidationError("Результат предыдущей команды питания ТВ всё ещё не подтверждён")
            await self.save_pending(None)

        if self.already_at(requested):
            return
        route = self.routes[requested]
        if route == "disabled":
            raise ServiceValidationError("Локальный маршрут питания для этого действия не настроен")
        if route == "cec" and user is not None and not user.permissions.check_entity(self.cec_remote, POLICY_CONTROL):
            raise Unauthorized(context=context, entity_id=self.cec_remote, permission=POLICY_CONTROL)

        loop = asyncio.get_running_loop()
        feedback = loop.create_future()

        @callback
        def observe(_event):
            if not feedback.done() and self.confirmed(self.snapshot()):
                feedback.set_result(None)

        with ExitStack() as cleanup:
            # Serialize the preflight and single write with normal key writes.
            # Other keys can run while power waits on telemetry.
            async with self.remote.command_lock:
                await self.check_route(route)
                if self.already_at(requested):
                    return
                await self.save_pending({
                    "source": self.state_entity, "state": requested, "after": dt_util.utcnow().timestamp(),
                })
                try:
                    already_at = self.already_at(requested)
                    if route == "cec" and not self.cec_connected():
                        raise ServiceValidationError("Apple TV не подключена к Home Assistant")
                except ServiceValidationError:
                    await self.save_pending(None)
                    raise
                if already_at:
                    await self.save_pending(None)
                    return

                cleanup.callback(async_track_state_change_event(self.remote.hass, [self.state_entity], observe))
                self.remote.async_publish_power()
                deadline = loop.time() + POWER_FEEDBACK_SECONDS
                try:
                    async with asyncio.timeout_at(deadline):
                        await self.send(route, requested, context)
                except Exception as exc:
                    # An exception returned by a Bluetooth or CEC adapter
                    # does not establish whether the device acted.
                    raise ServiceValidationError("Результат команды питания ТВ не подтверждён") from exc

            try:
                observe(None)
                async with asyncio.timeout_at(deadline):
                    await feedback
            except TimeoutError:
                raise ServiceValidationError("Результат команды питания ТВ не подтверждён") from None
            if not self.confirmed(self.snapshot()):
                raise ServiceValidationError("Результат команды питания ТВ не подтверждён")
        await self.save_pending(None)

    def already_at(self, requested):
        actual = self.snapshot()
        if actual is None:
            raise ServiceValidationError("Нет свежих данных о состоянии питания ТВ")
        return actual.state == requested

    async def check_route(self, route):
        if route == "hid":
            try:
                status = await self.remote.request("GET", "/status")
            except HomeAssistantError:
                status = {}
            keys = status.get("ready_keys")
            self.remote.power_hid_ready = isinstance(keys, list) and "power" in keys
            if not self.remote.power_hid_ready:
                raise ServiceValidationError("Bluetooth недоступен для питания выбранного ТВ")
        elif not self.cec_connected():
            raise ServiceValidationError("Apple TV не подключена к Home Assistant")

    async def send(self, route, requested, context):
        if route == "hid":
            await self.remote.request("POST", "/key", json={"key": "power"})
        else:
            await self.remote.hass.services.async_call(
                "remote", "send_command", {"command": [CEC_COMMANDS[requested]], ATTR_ENTITY_ID: self.cec_remote},
                blocking=True, context=context,
            )
