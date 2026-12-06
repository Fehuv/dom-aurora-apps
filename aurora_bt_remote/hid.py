"""Pairing and reconnect lifecycle for the Home Assistant add-on."""

import asyncio
import json
import math
import re
import secrets
import signal
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from dbus_next import BusType, DBusError, Message, MessageFlag, MessageType, PropertyAccess, Variant
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, dbus_property, method

from .diagnostics import runtime_status
from .hogp import CHARACTERISTIC, KEYS, ROOT, Profile, option, uuid


VERSION = "0.4.5"
PAIR_SECONDS = 120
CONFIRM_SECONDS = 30
BOND_RECOVERY_SECONDS = 45
BOND_RECOVERY_SETUP_SECONDS = 12
AUTO_REARM_DELAYS = (15, 30, 60, 120)
AUTO_REARM_MIN_GAP = 5
BLUEZ = "org.bluez"
DEVICE = BLUEZ + ".Device1"
LE_BEARER = BLUEZ + ".Bearer.LE1"
ADAPTER = BLUEZ + ".Adapter1"
PROPERTIES = "org.freedesktop.DBus.Properties"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
DBUS = "org.freedesktop.DBus"
FAST_ADV_MIN_MS = 20
FAST_ADV_MAX_MS = 30
FAST_ADV_REJECTED = {BLUEZ + ".Error." + name for name in ("NotSupported", "InvalidArguments", "Failed")}
ADV = "/org/aurora/advertisement"
AGENT = "/org/aurora/agent"
READ = PropertyAccess.READ
ADDRESS = r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}"


@dataclass(frozen=True)
class Settings:
    adapter: str = "hci0"
    address: str = ""
    auto_reconnect: bool = False
    remote_token: str = ""
    power_enabled: bool = False

    @classmethod
    def load(cls, directory):
        try:
            options = json.loads((directory / "options.json").read_text())
        except FileNotFoundError:
            return cls()
        if not isinstance(options, dict):
            raise ValueError("Ожидается объект в options.json")
        adapter = options.get("adapter", "hci0")
        address = options.get("tv_address", "")
        auto_reconnect = options.get("auto_reconnect", False)
        token = options.get("remote_token", "")
        power_enabled = options.get("power_enabled", False)
        if not isinstance(adapter, str) or not re.fullmatch(r"hci[0-9]+", adapter):
            raise ValueError("Некорректный adapter, ожидается hciN")
        if not isinstance(address, str) or (address and not re.fullmatch(ADDRESS, address.upper())):
            raise ValueError("Некорректный tv_address")
        if type(auto_reconnect) is not bool:
            raise ValueError("Некорректный auto_reconnect")
        if not isinstance(token, str) or (token and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token)):
            raise ValueError("remote_token должен содержать 32–128 символов base64url")
        if type(power_enabled) is not bool:
            raise ValueError("Некорректный power_enabled")
        return cls(adapter, address.upper(), auto_reconnect, token, power_enabled)


@dataclass(frozen=True)
class Television:
    path: str
    connected: bool
    paired: bool
    bonded: bool
    services_resolved: bool
    le_connected: bool | None = None
    le_paired: bool | None = None
    le_bonded: bool | None = None

    @property
    def saved_le_pair(self):
        return self.paired and self.bonded and self.le_paired is not False and self.le_bonded is not False


@dataclass
class BondRecovery:
    peer: str
    started: float
    deadline: float
    state: str = "waiting"
    reason: str = "waiting_for_host"
    link_seen: bool = False
    advertisement: "Advertisement | None" = None
    ended: float | None = None


class Advertisement(ServiceInterface):
    def __init__(self, owner, pairing, timeout):
        super().__init__(BLUEZ + ".LEAdvertisement1")
        self.owner = owner
        self.pairing = pairing
        self.path = owner.object_path(ADV)
        self.timeout = timeout
        self.released = False

    @dbus_property(access=READ)
    def Type(self) -> 's':
        return "peripheral"

    @dbus_property(access=READ)
    def ServiceUUIDs(self) -> 'as':
        return [uuid(0x1812)]

    @dbus_property(access=READ)
    def LocalName(self) -> 's':
        return "Home Assistant"

    @dbus_property(access=READ)
    def Appearance(self) -> 'q':
        return 0x03C1

    @dbus_property(access=READ)
    def Discoverable(self) -> 'b':
        return self.pairing

    @dbus_property(access=READ)
    def Timeout(self) -> 'q':
        return self.timeout

    @method()
    def Release(self):
        self.released = True
        if self.owner.advertisement is self:
            self.owner.advertising = None
            self.owner.log("BlueZ released advertisement")


class FastReconnectAdvertisement(Advertisement):
    """HOGP link-loss intervals; request, not measured on-air timing."""

    @dbus_property(access=READ)
    def MinInterval(self) -> 'u':
        return FAST_ADV_MIN_MS

    @dbus_property(access=READ)
    def MaxInterval(self) -> 'u':
        return FAST_ADV_MAX_MS


class Agent(ServiceInterface):
    """An address-scoped agent registered only during a user-initiated window."""

    METHODS = {
        "RequestAuthorization", "RequestConfirmation", "AuthorizeService",
        "RequestPinCode", "DisplayPinCode", "RequestPasskey", "DisplayPasskey",
        "Cancel", "Release",
    }

    def __init__(self, owner, peer):
        super().__init__(BLUEZ + ".Agent1")
        self.owner = owner
        self.peer = peer
        self.path = owner.object_path(AGENT)
        self.released = False
        self.invalidated = False

    def verify(self, peer, operation="Verify"):
        if peer != self.owner.target_path or self.peer not in (None, peer):
            self.reject(operation, "foreign_or_unverified_peer")
        if self.owner.agent is not self or self.released or self.invalidated or not self.owner.pair_seconds:
            self.reject(operation, "window_closed")
        self.peer = peer

    def reject(self, operation, reason):
        self.owner.log(f"Agent1.{operation} rejected: {reason}")
        raise DBusError(BLUEZ + ".Error.Rejected", reason)

    @method()
    def RequestAuthorization(self, device: 'o'):
        self.verify(device, "RequestAuthorization")
        self.owner.log("Agent1.RequestAuthorization accepted for selected TV")

    @method()
    def RequestConfirmation(self, device: 'o', passkey: 'u'):
        # Export the method signature. The authenticated message handler
        # sends the deferred reply when the operator decides or time expires.
        raise DBusError(BLUEZ + ".Error.Rejected", "Confirmation was not dispatched")

    def begin_confirmation(self, device, passkey):
        self.verify(device, "RequestConfirmation")
        if not 0 <= passkey <= 999999:
            self.reject("RequestConfirmation", "invalid_code")
        if self.owner.confirmation is not None:
            self.reject("RequestConfirmation", "already_pending")
        loop = asyncio.get_running_loop()
        deadline = min(self.owner.deadline, loop.time() + CONFIRM_SECONDS)
        reply = loop.create_future()
        reason = "window_expired" if deadline == self.owner.deadline else "timed_out"
        timer = loop.call_at(deadline, self.owner.finish_confirmation, reason, self)
        self.owner.confirmation = Confirmation(self, secrets.token_urlsafe(16), passkey, deadline, reply, timer)
        self.owner.confirmation_result = None
        self.owner.log("Agent1.RequestConfirmation pending for selected TV")
        return reply

    @method()
    def AuthorizeService(self, device: 'o', service: 's'):
        self.verify(device, "AuthorizeService")
        if service.lower() != uuid(0x1812):
            self.reject("AuthorizeService", "non_hid_service")
        self.owner.log("Agent1.AuthorizeService accepted for HID")

    @method()
    def Cancel(self):
        self.owner.log("Agent1.Cancel")
        self.owner.finish_confirmation("bluez_cancelled", self)

    @method()
    def Release(self):
        self.released = True
        self.owner.log("Agent1.Release")
        self.owner.finish_confirmation("agent_released", self)


@dataclass(repr=False)
class Confirmation:
    agent: Agent
    request_id: str
    code: int
    deadline: float
    reply: asyncio.Future
    timer: asyncio.TimerHandle

class ManagedBus(MessageBus):
    def __init__(self, **kwargs):
        self.pending_fds = set()
        super().__init__(**kwargs)

    def _finalize(self, err=None):
        # dbus-next 0.2.3 unregisters event-loop handlers but leaves file
        # wrappers open. Releasing them here avoids buildup on BlueZ restarts.
        try:
            super()._finalize(err)
        finally:
            for receiver in self.pending_fds:
                receiver.close()
            self.pending_fds.clear()
            self._stream.close()
            self._sock.close()


class Controller:
    def __init__(self, settings):
        self.settings = settings
        self.adapter = f"/org/bluez/{settings.adapter}"
        self.adapter_status = {}
        self.discovery_owned = False
        self.agent = None
        self.bus = None
        self.bluez_owner = None
        self.registered = False
        self.advertising = None
        self.advertisement = None
        self.deadline = 0
        self.pairing_mode = None
        self.window_result = None
        self.confirmation = None
        self.confirmation_result = None
        self.pair_task = None
        self.pair_proxy = None
        self.object_counter = 0
        self.peer_revision = 0
        self.reconnect_deadline = 0
        self.recovery = None
        self.recovery_attempts = 0
        self.was_ready = False
        self.resume_on_loss = False
        self.target_path = None
        self.tv_connected = False
        self.refresh_pending = False
        self.error = None
        self.auto_reconnect = settings.auto_reconnect
        self.simple_mode = settings.auto_reconnect
        self.pairable_lease = None
        self.fast_reconnect_rejected = False
        self.reset_auto_rearm()
        self.lock = asyncio.Lock()
        self.history = deque(maxlen=48)
        self.profile = Profile(self.accepts_peer, self.log)
        self.runtime = runtime_status()

    def log(self, event):
        self.history.append({"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event})
        print(event, flush=True)

    @property
    def pair_seconds(self):
        return max(0, self.deadline - asyncio.get_running_loop().time())

    @property
    def incoming_agent_registered(self):
        return self.agent is not None and not self.agent.released and self.pairing_mode != "outgoing"

    @property
    def reconnect_enabled(self):
        return self.auto_reconnect or self.reconnect_deadline > asyncio.get_running_loop().time()

    @property
    def bluetooth_enabled(self):
        return bool(self.registered or self.reconnect_enabled or self.pairing_mode)

    @property
    def recovery_active(self):
        return self.recovery is not None and self.recovery.state == "waiting"

    def object_path(self, base):
        self.object_counter += 1
        return f"{base}/{self.object_counter}"

    def finish_confirmation(self, reason, agent=None):
        pending = self.confirmation
        if pending is None or (agent is not None and agent is not pending.agent):
            return
        self.confirmation = None
        pending.timer.cancel()
        self.confirmation_result = reason
        self.log(f"Agent1.RequestConfirmation result: {reason}")
        if not pending.reply.done():
            pending.reply.set_result(reason)

    def confirmation_status(self):
        pending = self.confirmation
        if pending is None:
            return None
        remaining = min(pending.deadline, self.deadline) - asyncio.get_running_loop().time()
        if remaining <= 0:
            return None
        return {"id": pending.request_id, "code": f"{pending.code:06d}", "seconds": math.ceil(remaining),
                "remaining_ms": int(remaining * 1000)}

    def confirm(self, data):
        request_id, accept = data.get("id"), data.get("accept")
        if not isinstance(request_id, str) or type(accept) is not bool:
            raise ValueError("Некорректное решение о сопряжении")
        prompt = self.confirmation_status()
        if prompt is None or prompt["id"] != request_id:
            raise RuntimeError("Запрос подтверждения уже закрыт")
        self.finish_confirmation("accepted" if accept else "declined")

    def accepts_peer(self, path):
        return self.registered and self.target_path is not None and path == self.target_path

    @staticmethod
    async def bus_call(bus, member, signature, body):
        reply = await bus.call(
            Message(destination=DBUS, path="/org/freedesktop/DBus", interface=DBUS,
                    member=member, signature=signature, body=body)
        )
        if reply.message_type == MessageType.ERROR:
            raise DBusError(reply.error_name, reply.body[0])
        return reply.body

    async def connect(self):
        if self.bus is not None and self.bus.connected and self.bluez_owner:
            return
        if self.bus is not None:
            self.reset_connection()
        bus = ManagedBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True)
        try:
            await bus.connect()
            self.bluez_owner, = await self.bus_call(bus, "GetNameOwner", "s", [BLUEZ])
            self.bus = bus
            bus.add_message_handler(lambda message: self.event(message) if self.bus is bus else False)
            for rule in (
                "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.Properties'",
                "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.ObjectManager'",
                "type='signal',sender='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.bluez'",
            ):
                await self.bus_call(bus, "AddMatch", "s", [rule])
            destination = self.bluez_owner
            current_owner, = await self.bus_call(bus, "GetNameOwner", "s", [BLUEZ])
            if self.bus is not bus or current_owner != destination:
                raise RuntimeError("BlueZ перезапустился во время подключения")
            self.manager = await self.interface(bus, "/", OBJECTS, destination)
            objects = await self.manager.call_get_managed_objects()
            adapter = objects.get(self.adapter, {})
            if not all(BLUEZ + "." + name in adapter for name in ("GattManager1", "LEAdvertisingManager1", "Adapter1")):
                raise RuntimeError("На выбранном адаптере нет GATT или LE Advertising Manager")
            intro = await bus.introspect(destination, self.adapter)
            proxy = bus.get_proxy_object(destination, self.adapter, intro)
            self.gatt = proxy.get_interface(BLUEZ + ".GattManager1")
            self.adv = proxy.get_interface(BLUEZ + ".LEAdvertisingManager1")
            self.props = proxy.get_interface(PROPERTIES)
            self.adapter_api = proxy.get_interface(ADAPTER)
            self.agent_manager = await self.interface(bus, "/org/bluez", BLUEZ + ".AgentManager1", destination)
            if self.bus is not bus:
                raise RuntimeError("BlueZ перезапустился во время подключения")
        except BaseException:
            bus.disconnect()
            bus._finalize()
            if self.bus is bus:
                self.reset_connection()
            raise

    @staticmethod
    async def interface(bus, path, interface, destination):
        intro = await bus.introspect(destination, path)
        return bus.get_proxy_object(destination, path, intro).get_interface(interface)

    async def device_proxy(self, path):
        return await self.interface(self.bus, path, DEVICE, self.bluez_owner)

    def event(self, message):
        if message.message_type == MessageType.METHOD_CALL:
            return self.handle_bluez_method(message)
        if message.message_type != MessageType.SIGNAL:
            return False
        if message.sender == DBUS and message.member == "NameOwnerChanged":
            if message.body[:2] == [BLUEZ, self.bluez_owner]:
                self.reset_connection("bluez_lost")
                self.log("BlueZ owner changed")
            return False
        if message.sender != self.bluez_owner:
            return False
        if message.interface == OBJECTS and message.member == "InterfacesAdded":
            path, interfaces = message.body
            self.observe(path, interfaces.get(DEVICE, {}))
            if path == self.target_path and LE_BEARER in interfaces:
                self.peer_revision += 1
        elif message.interface == OBJECTS and message.member == "InterfacesRemoved":
            path, interfaces = message.body
            if path == self.target_path and DEVICE in interfaces:
                self.select_peer(None, "peer_removed")
                self.log("Selected TV removed by BlueZ")
            elif path == self.target_path and LE_BEARER in interfaces:
                self.peer_revision += 1
                self.profile.reset()
                self.finish_bond_recovery("failed", "bond_lost")
        elif message.interface == PROPERTIES and message.member == "PropertiesChanged":
            interface, changes, invalidated = message.body
            if interface == DEVICE:
                if message.path == self.target_path and "Address" in invalidated:
                    self.select_peer(None)
                else:
                    self.observe(message.path, changes)
            elif interface == LE_BEARER and message.path == self.target_path:
                properties = {"Connected", "Paired", "Bonded"}
                if properties.intersection(changes.keys() | set(invalidated)):
                    self.peer_revision += 1
                if any(changes.get(key) == Variant("b", False) for key in properties):
                    self.profile.reset()
                    if changes.get("Connected") == Variant("b", False):
                        self.refresh_pending = self.registered
                    if any(changes.get(key) == Variant("b", False) for key in ("Paired", "Bonded")):
                        self.finish_bond_recovery("failed", "bond_lost")
                elif self.recovery_active and changes.get("Connected") == Variant("b", True):
                    self.recovery.link_seen = True
            elif interface == ADAPTER and message.path == self.adapter:
                if changes.get("Powered") == Variant("b", False):
                    self.reset_connection("adapter_powered_off")
        return False

    def observe(self, path, changes):
        if not path.startswith(self.adapter + "/"):
            return
        if self.is_selected(changes):
            if self.target_path != path:
                self.select_peer(path)
                self.log("Selected TV visible to BlueZ")
        if path != self.target_path:
            return
        if changes.keys() & {"Address", "Connected", "Paired", "Bonded", "ServicesResolved"}:
            self.peer_revision += 1
        if "Address" in changes and not self.is_selected(changes):
            self.select_peer(None)
            return
        if "Connected" in changes:
            self.track_connection(changes["Connected"].value)
        if any(changes.get(key) == Variant("b", False) for key in ("Paired", "Bonded")):
            self.profile.reset()
            self.finish_bond_recovery("failed", "bond_lost")
        for key in ("Connected", "Paired", "Bonded", "ServicesResolved"):
            if key in changes:
                self.log(f"Selected TV {key}={changes[key].value}")

    def handle_bluez_method(self, message):
        if not message.path or not (message.path.startswith((ROOT + "/", ADV + "/", AGENT + "/"))):
            return False
        if not (message.interface or "").startswith(BLUEZ + "."):
            return False
        if message.sender != self.bluez_owner:
            raise DBusError("org.bluez.Error.Failed", "Expected BlueZ sender")
        if message.interface == BLUEZ + ".Agent1":
            return self.handle_agent_method(message)
        if message.interface != CHARACTERISTIC or message.member != "AcquireNotify":
            return False
        report = self.profile.notify_paths.get(message.path)
        if report is None or message.signature != "a{sv}":
            raise DBusError("org.bluez.Error.Failed", "Invalid notification request")
        options, = message.body
        if option(options, "link", "s", "") != "LE":
            raise DBusError("org.bluez.Error.Failed", "HID notifications require an LE link")
        mtu = option(options, "mtu", "q", 23)
        if mtu < 23 or mtu > 517:
            raise DBusError("org.bluez.Error.Failed", "Invalid ATT MTU")
        receiver = report.acquire(option(options, "device", "o", "/"))
        channel = report.channel
        bus = self.bus
        bus.pending_fds.add(receiver)
        try:
            reply = Message.new_method_return(message, "hq", [0, mtu], [receiver.fileno()])
            sent = bus.send(reply)
        except BaseException:
            bus.pending_fds.discard(receiver)
            receiver.close()
            report.close()
            raise

        def close_sender_copy(future):
            bus.pending_fds.discard(receiver)
            receiver.close()
            if (future.cancelled() or future.exception()) and report.channel is channel:
                report.close()

        sent.add_done_callback(close_sender_copy)
        return True

    def handle_agent_method(self, message):
        agent = self.agent
        if agent is None or message.path != agent.path:
            raise DBusError(BLUEZ + ".Error.Rejected", "Inactive agent")
        member = message.member
        if member not in Agent.METHODS:
            return False
        if member in {"RequestPinCode", "DisplayPinCode", "RequestPasskey", "DisplayPasskey"}:
            agent.reject(member, "unsupported_io_method")
        if member != "RequestConfirmation":
            return False
        if message.signature != "ou" or message.flags & MessageFlag.NO_REPLY_EXPECTED:
            agent.reject(member, "invalid_call")
        reply = agent.begin_confirmation(*message.body)
        bus = self.bus

        def send_decision(future):
            if self.bus is not bus or not bus.connected:
                return
            result = future.result()
            if result == "accepted" and (
                self.agent is not agent or agent.released or agent.invalidated or not self.pair_seconds
            ):
                result = "window_closed"
            if result == "accepted":
                response = Message.new_method_return(message)
            else:
                error = "Rejected" if result == "declined" else "Canceled"
                response = Message.new_error(message, f"{BLUEZ}.Error.{error}", result)
            bus.send(response).add_done_callback(self.check_confirmation_reply)

        reply.add_done_callback(send_decision)
        return True

    def check_confirmation_reply(self, sent):
        if not sent.cancelled() and sent.exception() is not None:
            self.log("Agent1.RequestConfirmation reply could not be sent")

    def reset_connection(self, reason="bluez_lost"):
        self.finish_bond_recovery("cancelled" if reason == "stopped" else "failed", reason)
        self.finish_confirmation(reason)
        if self.pair_task is not None:
            self.pair_task.cancel()
        self.pair_task = self.pair_proxy = None
        bus, self.bus = self.bus, None
        if bus is not None:
            bus.disconnect()
        self.bluez_owner = None
        self.discovery_owned = False
        self.agent = None
        self.registered = False
        self.advertising = None
        self.advertisement = None
        self.deadline = 0
        if self.pairing_mode:
            self.window_result = reason
        self.pairing_mode = None
        self.target_path = None
        self.tv_connected = False
        self.was_ready = False
        self.resume_on_loss = False
        self.refresh_pending = False
        self.reset_auto_rearm()
        self.profile.reset()

    def track_connection(self, connected):
        if self.tv_connected and not connected:
            self.profile.reset()
            self.finish_confirmation("peer_disconnected")
            self.refresh_pending = self.registered
        self.tv_connected = connected

    def select_peer(self, path, reason="peer_changed"):
        if path == self.target_path:
            return
        self.peer_revision += 1
        if self.recovery_active and path != self.recovery.peer:
            self.finish_bond_recovery("failed", "peer_changed")
        if self.agent is not None and self.target_path is not None:
            self.agent.invalidated = True
            self.finish_confirmation(reason)
        self.track_connection(False)
        self.profile.reset()
        self.target_path = path

    def is_selected(self, properties):
        return bool(self.settings.address) and option(properties, "Address", "s", "").upper() == self.settings.address

    async def find_tv(self):
        bus = self.bus
        for _ in range(3):
            revision = self.peer_revision
            objects = await self.manager.call_get_managed_objects()
            if self.bus is not bus:
                raise RuntimeError("Связь с BlueZ потеряна во время проверки ТВ")
            if revision == self.peer_revision:
                break
        else:
            raise RuntimeError("Состояние ТВ меняется. Повторите действие")
        adapter = objects.get(self.adapter, {})
        properties = adapter.get(ADAPTER, {})
        advertising = adapter.get(BLUEZ + ".LEAdvertisingManager1", {})
        self.adapter_status = {
            "powered": option(properties, "Powered", "b", False),
            "discovering": option(properties, "Discovering", "b", False),
            "roles": option(properties, "Roles", "as", []),
            "advertising_supported": option(advertising, "SupportedInstances", "y", 0),
            "advertising_active": option(advertising, "ActiveInstances", "y", 0),
            "advertising_count_known": "ActiveInstances" in advertising,
        }
        matches = [
            (path, interfaces[DEVICE])
            for path, interfaces in objects.items()
            if path.startswith(self.adapter + "/") and DEVICE in interfaces and self.is_selected(interfaces[DEVICE])
        ]
        if len(matches) != 1:
            if len(matches) > 1 and self.agent is not None:
                self.agent.invalidated = True
                self.finish_confirmation("ambiguous_peer")
            self.select_peer(None)
            return None
        path, fields = matches[0]
        self.select_peer(path)
        le_bearer = objects[path].get(LE_BEARER, {})
        tv = Television(
            path, *(option(fields, key, "b", False) for key in ("Connected", "Paired", "Bonded", "ServicesResolved")),
            *(le_bearer[key].value if key in le_bearer else None for key in ("Connected", "Paired", "Bonded")),
        )
        self.track_connection(tv.connected)
        return tv

    async def register(self):
        await self.connect()
        if self.registered:
            return
        bus = self.bus
        try:
            for path, interface in self.profile.objects.items():
                bus.export(path, interface)
            await asyncio.wait_for(self.gatt.call_register_application(ROOT, {}), 8)
            if self.bus is not bus:
                raise RuntimeError("BlueZ перезапустился во время регистрации HID")
        except BaseException:
            if self.bus is bus:
                self.reset_connection()
            raise
        self.registered = True
        self.log("GATT HID registered")

    async def advertise(self, mode, deadline, *, fast=False):
        if fast and (mode != "reconnect" or deadline):
            raise ValueError("Fast advertising is only for continuous bonded reconnect")
        await self.stop_advertisement()
        timeout = math.ceil(deadline - asyncio.get_running_loop().time()) if deadline else 0
        if deadline and timeout <= 0:
            return
        cls = FastReconnectAdvertisement if fast else Advertisement
        ad = cls(self, mode in ("pair", "recover"), timeout)
        self.advertisement = ad
        bus = self.bus
        bus.export(ad.path, ad)
        try:
            await asyncio.wait_for(self.adv.call_register_advertisement(ad.path, {}), 8)
        except DBusError as exc:
            if fast and exc.type in FAST_ADV_REJECTED and self.bus is bus and self.advertisement is ad:
                # A definite negative registration reply. Unexport only the
                # rejected object; keep the registered HID profile intact.
                self.advertisement = None
                self.advertising = None
                bus.unexport(ad.path)
            elif self.bus is bus:
                self.reset_connection()
            raise
        except BaseException:
            # A timed-out registration may have succeeded on BlueZ.
            if self.bus is bus:
                self.reset_connection()
            raise
        if self.advertisement is ad and not ad.released:
            self.advertising = mode

    async def start_discovery(self):
        # Discovery sessions and filters belong to this unique D-Bus sender.
        # Never stop another client's discovery or change adapter properties.
        if self.discovery_owned:
            return
        bus = self.bus
        try:
            await asyncio.wait_for(self.adapter_api.call_set_discovery_filter({
                "Transport": Variant("s", "le"),
                "Pattern": Variant("s", self.settings.address),
                "DuplicateData": Variant("b", False),
            }), 5)
            if self.bus is not bus:
                raise RuntimeError("BlueZ перезапустился во время настройки поиска")
            await asyncio.wait_for(self.adapter_api.call_start_discovery(), 8)
            if self.bus is not bus:
                raise RuntimeError("BlueZ перезапустился во время запуска поиска")
            self.discovery_owned = True
            self.log("Aurora target discovery started (LE)")
        except BaseException:
            # A timed-out request may have succeeded; closing this sender
            # releases only its own discovery session/filter and advertisement.
            self.reset_connection()
            raise

    async def stop_discovery(self):
        if not self.discovery_owned:
            return
        try:
            await asyncio.wait_for(self.adapter_api.call_stop_discovery(), 5)
            await asyncio.wait_for(self.adapter_api.call_set_discovery_filter({}), 5)
        except BaseException:
            self.reset_connection()
            raise
        self.discovery_owned = False
        self.log("Aurora target discovery stopped")

    async def open_agent(self, peer):
        agent = Agent(self, peer)
        self.agent = agent
        self.bus.export(agent.path, agent)
        try:
            await asyncio.wait_for(self.agent_manager.call_register_agent(agent.path, "DisplayYesNo"), 5)
        except BaseException:
            # A timed-out call may have registered the agent on this sender.
            self.reset_connection()
            raise
        if self.agent is not agent or agent.released:
            raise RuntimeError("BlueZ освободил агент сопряжения")
        self.log("Scoped Agent1 registered with DisplayYesNo")

    async def close_agent(self):
        agent, self.agent = self.agent, None
        if agent is None:
            return
        bus = self.bus
        try:
            if not agent.released:
                await asyncio.wait_for(self.agent_manager.call_unregister_agent(agent.path), 5)
        except DBusError as exc:
            if exc.type != BLUEZ + ".Error.DoesNotExist":
                self.reset_connection()
                raise
        except BaseException:
            self.reset_connection()
            raise
        if self.bus is bus:
            bus.unexport(agent.path)
        self.log("Scoped Agent1 removed")

    async def stop_advertisement(self):
        ad, self.advertisement = self.advertisement, None
        self.advertising = None
        if ad is None:
            return
        bus = self.bus
        try:
            if not ad.released:
                await asyncio.wait_for(self.adv.call_unregister_advertisement(ad.path), 5)
        except DBusError as exc:
            if exc.type != BLUEZ + ".Error.DoesNotExist":
                self.reset_connection()
                raise
        except BaseException:
            self.reset_connection()
            raise
        if self.bus is bus:
            bus.unexport(ad.path)

    async def close_window(self, reason):
        try:
            await self._close_window(reason)
        finally:
            await self.release_pairable()

    async def _close_window(self, reason):
        self.finish_confirmation(reason)
        self.deadline = 0
        self.pairing_mode = None
        self.window_result = reason
        await self.stop_advertisement()
        if self.pair_task is not None:
            task, self.pair_task = self.pair_task, None
            proxy, self.pair_proxy = self.pair_proxy, None
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if proxy is not None and self.bus is not None:
                await self.cancel_outgoing(proxy)
        await self.close_agent()
        await self.stop_discovery()
        self.log(f"Pairing window closed: {reason}")

    def require_target(self):
        if not self.settings.address:
            raise RuntimeError("Укажите проверенный Bluetooth-адрес ТВ в настройках дополнения")

    def require_idle_window(self):
        if self.pairing_mode is not None:
            raise RuntimeError("Сначала завершите текущее окно сопряжения")
        if self.recovery_active:
            raise RuntimeError("Уже идёт проверка восстановления сохранённой пары")

    async def arm_incoming(self, tv, mode):
        # A user-initiated window for one peer. Register before advertising.
        # With an existing system agent BlueZ may send incoming requests there.
        self.deadline = asyncio.get_running_loop().time() + PAIR_SECONDS
        self.pairing_mode = mode
        self.window_result = self.confirmation_result = None
        self.reconnect_deadline = 0
        peer = tv.path if tv else None
        try:
            await self.open_agent(peer)
            pairable = False
            for _ in range(10):
                pairable = (await asyncio.wait_for(self.props.call_get(ADAPTER, "Pairable"), 2)).value
                if pairable:
                    break
                await asyncio.sleep(.2)
            self.log(f"Incoming preflight Pairable={pairable}")
            if not pairable:
                raise RuntimeError("BlueZ не разрешил входящее сопряжение")
            if self.advertisement is None or not self.tv_connected:
                await self.advertise("recover" if mode == "recovery" else "pair", self.deadline)
        except BaseException:
            self.reset_connection("window_start_failed")
            raise
        self.log(f"Pairing window opened: {mode}")

    async def prepare_pairable(self):
        """Only for an explicit user switch-on: bounded, adapter-wide permission.
        Do not change global discoverability, adapter power, peers or trust.
        BlueZ's timeout also limits the permission if this process crashes.
        """
        await self.release_pairable()
        if self.pairable_lease is not None:
            raise RuntimeError("Не удалось завершить предыдущее окно подключения")
        if (await self.props.call_get(ADAPTER, "Pairable")).value:
            return
        previous = (await self.props.call_get(ADAPTER, "PairableTimeout")).value
        self.pairable_lease = (previous, PAIR_SECONDS)
        try:
            await asyncio.wait_for(self.props.call_set(ADAPTER, "PairableTimeout", Variant("u", PAIR_SECONDS)), 5)
            await asyncio.wait_for(self.props.call_set(ADAPTER, "Pairable", Variant("b", True)), 5)
        except BaseException:
            await self.release_pairable()
            raise

    async def release_pairable(self):
        if self.pairable_lease is None:
            return
        previous, temporary = self.pairable_lease
        try:
            await asyncio.wait_for(self.connect(), 5)
            current = (await asyncio.wait_for(self.props.call_get(ADAPTER, "PairableTimeout"), 5)).value
            # Do not overwrite another client's subsequently changed timeout.
            if current == temporary:
                await asyncio.wait_for(self.props.call_set(ADAPTER, "Pairable", Variant("b", False)), 5)
                await asyncio.wait_for(self.props.call_set(ADAPTER, "PairableTimeout", Variant("u", previous)), 5)
            else:
                self.log("Pairable lease superseded by another adapter policy")
            self.pairable_lease = None
        except Exception as exc:
            self.log("Pairable lease cleanup pending: " + public_error(exc))

    async def set_bluetooth(self, enabled):
        """One user-facing switch; retain bonds and reset only Aurora's GATT."""
        if type(enabled) is not bool:
            raise ValueError("Ожидается логическое значение Bluetooth")
        if not enabled:
            await self.stop()
            self.recovery = self.window_result = self.confirmation_result = None
            self.error = None
            return
        self.require_target()
        self.simple_mode = True
        await self.connect()
        tv = await self.find_tv()
        if self.full_report_ready(self.ready_keys(tv)):
            # An already working connection is never disturbed by a repeat ON.
            self.auto_reconnect = True
            self.recovery = self.window_result = self.confirmation_result = None
            return
        if self.pairing_mode and self.pair_seconds:
            # Do not invalidate an outstanding confirmation or restart a live window.
            self.auto_reconnect = True
            return
        await self.stop()
        self.recovery = self.window_result = self.confirmation_result = None
        self.recovery_attempts = 0
        self.error = None
        try:
            self.auto_reconnect = True
            await self.connect()
            tv = await self.find_tv()
            await self.register()
            await self.prepare_pairable()
            await self.arm_incoming(tv, "recovery" if tv and tv.bonded else "incoming")
            self.log("Bluetooth switch enabled: visible connection window")
        except BaseException:
            await self.stop()
            raise

    async def start_window(self, incoming=False):
        self.require_target()
        self.require_idle_window()
        await self.connect()
        tv = await self.find_tv()
        if tv and tv.bonded:
            raise RuntimeError("Bond ТВ уже сохранён. Используйте переподключение")
        await self.register()
        if incoming:
            await self.arm_incoming(tv, "incoming")
        else:
            self.deadline = asyncio.get_running_loop().time() + PAIR_SECONDS
            self.pairing_mode = "outgoing"
            self.window_result = self.confirmation_result = None
            await self.stop_advertisement()
            await self.start_discovery()
            self.log("Pairing window opened: outgoing")

    async def pair_selected(self):
        if self.pairing_mode != "outgoing" or not self.pair_seconds or self.agent is not None:
            raise RuntimeError("Откройте новое окно исходящего сопряжения")
        tv = await self.find_tv()
        if not tv:
            raise RuntimeError("BlueZ пока не видит выбранный ТВ. Откройте поиск на ТВ")
        if tv.paired or tv.bonded:
            raise RuntimeError("В BlueZ уже есть запись о сопряжении ТВ. Проверьте состояние bond")
        await self.stop_discovery()
        proxy = await self.device_proxy(tv.path)
        await self.open_agent(tv.path)
        if not tv.connected:
            await self.advertise("pair", self.deadline)
        self.pair_proxy = proxy
        # Agent1 may wait for a human while Device1.Pair is in flight.
        self.pair_task = asyncio.create_task(self.run_outgoing(self.agent, proxy))

    async def cancel_outgoing(self, proxy):
        try:
            await asyncio.wait_for(proxy.call_cancel_pairing(), 4)
        except (DBusError, asyncio.TimeoutError):
            self.log("BlueZ did not acknowledge cancellation")

    async def run_outgoing(self, agent, proxy):
        try:
            await asyncio.wait_for(proxy.call_pair(), self.pair_seconds)
        except asyncio.TimeoutError:
            if self.agent is agent:
                self.finish_confirmation("window_expired", agent)
                await self.cancel_outgoing(proxy)
                if self.agent is agent:
                    self.window_result = "pair_timed_out"
        except Exception as exc:
            if self.agent is agent:
                self.window_result = "pair_failed"
                self.log(public_error(exc))
        else:
            if self.agent is agent:
                self.log("Device1.Pair completed for selected TV")
        finally:
            if self.pair_task is asyncio.current_task():
                self.pair_task = self.pair_proxy = None

    async def refresh_profile(self, peer):
        # A bonded client can retain CCC values after the notification FD
        # closes. Remove only this application while the selected TV is offline.
        await self.stop_advertisement()
        tv = await self.find_tv()
        if not tv or tv.path != peer or not tv.saved_le_pair:
            raise RuntimeError("Перед обновлением GATT нужна сохранённая пара выбранного ТВ")
        if tv.connected:
            raise RuntimeError("ТВ подключился до обновления GATT")
        try:
            await asyncio.wait_for(self.gatt.call_unregister_application(ROOT), 5)
            self.registered = False
            for path in reversed(self.profile.objects):
                self.bus.unexport(path)
            self.profile.reset()
            await self.register()
        except BaseException:
            self.reset_connection()
            raise
        self.refresh_pending = False
        self.log("Aurora GATT refreshed after selected TV disconnect")

    async def reconnect(self, refresh=False, visible=False):
        self.require_target()
        self.require_idle_window()
        await self.connect()
        tv = await self.find_tv()
        if not tv or not tv.paired or not tv.bonded:
            raise RuntimeError("Для переподключения нужен сохранённый bond выбранного ТВ")
        if not visible and not tv.saved_le_pair:
            raise RuntimeError("Нет сохранённой LE-пары выбранного ТВ")
        if refresh and tv.connected:
            raise RuntimeError("Перед обновлением GATT отключите Aurora на ТВ, сохранив bond")
        if visible and self.profile.encrypted_le:
            raise RuntimeError("Пульт уже подключён. Для восстановления сначала отключите его на ТВ")
        if self.registered and refresh:
            await self.refresh_profile(tv.path)
        await self.register()
        if visible:
            await self.arm_incoming(tv, "recovery")
        else:
            self.window_result = self.confirmation_result = None
            self.reconnect_deadline = asyncio.get_running_loop().time() + PAIR_SECONDS
            if not self.profile.encrypted_le and (not tv.connected or self.advertisement is None):
                await self.advertise("reconnect", 0 if self.auto_reconnect else self.reconnect_deadline)
                self.log("Connectable, non-discoverable advertising enabled")

    def finish_bond_recovery(self, state, reason):
        if self.recovery_active:
            self.recovery.state = state
            self.recovery.reason = reason
            self.recovery.ended = asyncio.get_running_loop().time()
            self.log(f"Bond recovery: {state} ({reason})")

    def full_report_ready(self, keys):
        return bool(keys and self.profile.encrypted_le and self.profile.protocol
                    and self.profile.notifications_complete())

    def observe_bond_recovery(self, tv):
        self.expire_bond_recovery()
        attempt = self.recovery
        if not self.recovery_active:
            return
        if tv is None or tv.path != attempt.peer:
            self.finish_bond_recovery("failed", "peer_changed")
        elif not tv.saved_le_pair:
            self.finish_bond_recovery("failed", "bond_lost")
        elif tv.le_connected is not False and self.full_report_ready(self.ready_keys(tv)):
            self.finish_bond_recovery("ready", "hid_ready")
        elif tv.connected and tv.le_connected is not False:
            attempt.link_seen = True
            if not self.profile.encrypted_le:
                attempt.reason = "link_unverified"
            elif self.profile.suspended:
                attempt.reason = "suspended"
            elif self.ready_keys(tv):
                attempt.reason = "partial_hid"
            else:
                attempt.reason = "waiting_for_reports"
        elif attempt.advertisement is not None and attempt.advertisement.released:
            self.finish_bond_recovery("failed", "advertisement_released")
        else:
            attempt.reason = "waiting_for_host"

    async def start_bond_recovery(self):
        self.require_target()
        self.require_idle_window()
        try:
            async with asyncio.timeout(BOND_RECOVERY_SETUP_SECONDS):
                await self.connect()
                tv = await self.find_tv()
                if not tv or not tv.saved_le_pair:
                    raise RuntimeError("Для восстановления нужна сохранённая пара выбранного ТВ")
                if tv.le_connected is not False and self.full_report_ready(self.ready_keys(tv)):
                    return
                started = asyncio.get_running_loop().time()
                attempt = self.recovery = BondRecovery(tv.path, started, started + BOND_RECOVERY_SECONDS)
                self.recovery_attempts += 1
                self.log("Bond recovery started (passive)")
                await self.register()
                tv = await self.find_tv()
                self.observe_bond_recovery(tv)
                if self.recovery_active and not tv.connected:
                    # Restart only our existing advertisement. The host still
                    # initiates LE. Re-read after the unregister race window.
                    await self.stop_advertisement()
                    tv = await self.find_tv()
                    self.observe_bond_recovery(tv)
                    if self.recovery_active and not tv.connected:
                        deadline = 0 if self.auto_reconnect else max(self.reconnect_deadline, attempt.deadline)
                        await self.advertise("reconnect", deadline)
                        attempt.advertisement = self.advertisement
                        self.observe_bond_recovery(await self.find_tv())
                        if not self.recovery_active and not self.reconnect_enabled:
                            await self.stop_advertisement()
                if self.recovery_active and attempt.advertisement is None:
                    attempt.advertisement = self.advertisement
        except BaseException:
            self.finish_bond_recovery("failed", "setup_failed")
            raise

    async def cancel_bond_recovery(self):
        if not self.recovery_active:
            return
        self.finish_bond_recovery("cancelled", "operator_cancelled")
        if not self.reconnect_enabled and self.advertisement is self.recovery.advertisement:
            await self.stop_advertisement()

    def expire_bond_recovery(self):
        attempt = self.recovery
        if not self.recovery_active or attempt.deadline > asyncio.get_running_loop().time():
            return
        if attempt.reason == "waiting_for_host":
            reason = "link_lost" if attempt.link_seen else "no_link"
        elif attempt.reason == "link_unverified":
            reason = "no_encrypted_le"
        elif attempt.reason == "suspended":
            reason = "suspended"
        else:
            reason = "no_notifications"
        self.finish_bond_recovery("timed_out", reason)

    def reconnect_status(self):
        now = asyncio.get_running_loop().time()
        seconds = math.ceil(max(0, self.reconnect_deadline - now))
        passive = {"mode": "continuous" if self.auto_reconnect else "bounded" if seconds else "off",
                   "remaining_seconds": None if self.auto_reconnect else seconds}
        attempt = self.recovery
        if attempt is None:
            recovery = {"state": "idle", "reason": None, "elapsed_seconds": 0, "remaining_seconds": 0}
        else:
            recovery = {"state": attempt.state, "reason": attempt.reason,
                        "elapsed_seconds": int((attempt.ended or now) - attempt.started),
                        "remaining_seconds": math.ceil(max(0, attempt.deadline - now)) if self.recovery_active else 0}
        recovery["attempts"] = self.recovery_attempts
        return {"bond_recovery": recovery, "passive_reconnect": passive,
                "bluetooth_enabled": self.bluetooth_enabled}

    def window_end_reason(self):
        if not self.pairing_mode:
            return None
        if not self.pair_seconds:
            return "window_expired"
        if self.agent is not None and self.agent.released:
            return "agent_released"
        if self.agent is not None and self.agent.invalidated:
            return "peer_changed"
        if self.window_result in {"pair_failed", "pair_timed_out"}:
            return self.window_result
        return None

    def reset_auto_rearm(self):
        self.auto_rearm_at = 0
        self.auto_retry_not_before = 0
        self.auto_rearm_step = 0
        self.auto_zero_reads = 0

    @staticmethod
    def has_le_link(tv):
        return bool(tv and tv.connected and tv.le_connected is not False)

    async def maintain_automatic_reconnect(self, tv):
        """Keep this peripheral's saved-bond advertisement healthy.

        No outgoing Device1.Connect, automatic pairing, trust changes,
        adapter-wide reset or deletion of keys. Only the TV can initiate the
        HOGP central link. Periodic rearm is a bounded recovery strategy,
        not evidence that the remote host has scanned or connected.
        """
        if not tv or not tv.saved_le_pair:
            self.reset_auto_rearm()
            return
        if self.has_le_link(tv):
            # Never refresh GATT or rotate advertising during an active
            # LE link (including an incomplete HID subscription).
            self.reset_auto_rearm()
            return

        # A fresh bearer snapshot is authoritative even if a disconnect
        # signal or the last notification socket close was missed.
        if self.profile.encrypted_le or any(report.ready for report in self.profile.reports.values()):
            self.profile.reset()
            self.refresh_pending = self.registered
            self.log("Selected LE absent; discarded stale HID channels")

        if self.refresh_pending and self.registered and not tv.connected:
            await self.refresh_profile(tv.path)
            self.reset_auto_rearm()
            tv = await self.find_tv()
            if not tv or not tv.saved_le_pair or self.has_le_link(tv):
                return

        now = asyncio.get_running_loop().time()
        owned = bool(self.advertising == "reconnect" and self.advertisement is not None
                     and not self.advertisement.released)
        zero = (owned and self.adapter_status.get("advertising_count_known")
                and self.adapter_status.get("advertising_active") == 0)
        self.auto_zero_reads = self.auto_zero_reads + 1 if zero else 0
        fast_active = owned and isinstance(self.advertisement, FastReconnectAdvertisement)
        upgrade = owned and not fast_active and not self.fast_reconnect_rejected
        if owned and not self.auto_rearm_at:
            self.auto_rearm_at = now + AUTO_REARM_DELAYS[0]
        if now < self.auto_retry_not_before:
            return
        # A healthy fast advertisement must stay on-air throughout the
        # host's boot scan. Periodic rotations are only the legacy fallback.
        if owned and self.auto_zero_reads < 2 and not upgrade:
            if fast_active or now < self.auto_rearm_at:
                return

        reason = ("missing" if not owned else "controller_zero" if self.auto_zero_reads >= 2
                  else "fast_upgrade" if upgrade else "periodic")
        delay = AUTO_REARM_DELAYS[self.auto_rearm_step]
        self.auto_retry_not_before = now + AUTO_REARM_MIN_GAP
        self.auto_rearm_at = now + delay
        self.auto_rearm_step = min(self.auto_rearm_step + 1, len(AUTO_REARM_DELAYS) - 1)
        self.auto_zero_reads = 0

        # Removal and registration can yield to a host connection. Re-read
        # the configured peer after each operation; never interrupt a link
        # that arrived while we were preparing an advertisement.
        await self.stop_advertisement()
        current = await self.find_tv()
        if not current or current.path != tv.path or not current.saved_le_pair or self.has_le_link(current):
            return
        await self.register()
        current = await self.find_tv()
        if not current or current.path != tv.path or not current.saved_le_pair or self.has_le_link(current):
            return
        if not self.fast_reconnect_rejected:
            try:
                await self.advertise("reconnect", 0, fast=True)
            except DBusError as exc:
                if exc.type not in FAST_ADV_REJECTED:
                    raise
                self.fast_reconnect_rejected = True
                self.log("Fast reconnect advertising rejected by BlueZ; using standard intervals")
                await self.connect()
                current = await self.find_tv()
                if not current or current.path != tv.path or not current.saved_le_pair or self.has_le_link(current):
                    return
                await self.register()
                current = await self.find_tv()
                if not current or current.path != tv.path or not current.saved_le_pair or self.has_le_link(current):
                    return
                await self.advertise("reconnect", 0)
            else:
                self.log(f"Automatic reconnect advertising ({reason}); requested {FAST_ADV_MIN_MS}-{FAST_ADV_MAX_MS} ms, continuous")
                return
        else:
            await self.advertise("reconnect", 0)
        self.log(f"Automatic reconnect advertisement armed ({reason}); next check in {delay}s")

    async def maintain(self):
        if self.pairable_lease is not None and not self.pairing_mode:
            await self.release_pairable()
        if reason := self.window_end_reason():
            await self.close_window(reason)
            return
        self.expire_bond_recovery()
        if not (self.registered or self.advertisement or self.pairing_mode or self.reconnect_enabled or self.recovery_active):
            return
        await self.connect()
        tv = await self.find_tv()
        bonded = bool(tv and tv.saved_le_pair)
        connected = bool(tv and tv.connected)
        keys = self.ready_keys(tv)
        if keys:
            self.was_ready = self.resume_on_loss = True
        if self.recovery_active:
            self.observe_bond_recovery(tv)
            if self.recovery_active and not connected and self.advertisement is None:
                reason = "link_lost" if self.recovery.link_seen else "advertisement_released"
                self.finish_bond_recovery("failed", reason)
            if self.recovery_active:
                # Do not replace an advertisement automatically during the
                # observation window. Continuous policy resumes on exit.
                return
        if self.pairing_mode:
            if reason := self.window_end_reason():
                await self.close_window(reason)
            elif keys and not self.confirmation and self.profile.notifications_complete():
                await self.close_window("hid_ready")
            else:
                mode = "recover" if self.pairing_mode == "recovery" else "pair"
                if not connected and self.agent is not None and self.advertising != mode:
                    await self.advertise(mode, self.deadline)
            return
        if self.resume_on_loss and not self.profile.encrypted_le:
            self.resume_on_loss = False
            if bonded:
                self.reconnect_deadline = asyncio.get_running_loop().time() + PAIR_SECONDS
                self.log("Selected LE HID lost; bounded reconnect armed")
        if self.simple_mode and self.auto_reconnect and bonded:
            await self.maintain_automatic_reconnect(tv)
        elif self.reconnect_enabled and bonded:
            if self.advertising != "reconnect" and not self.profile.encrypted_le:
                await self.register()
                await self.advertise("reconnect", 0 if self.auto_reconnect else self.reconnect_deadline)
                self.log("Connectable, non-discoverable advertising enabled")
        elif self.advertisement is not None:
            await self.stop_advertisement()
            self.log("Reconnect advertisement closed")

    async def send_key(self, key):
        if not isinstance(key, str) or key not in KEYS:
            raise ValueError("Неизвестная команда HID")
        if key == "power" and not self.settings.power_enabled:
            raise ValueError("Команда power отключена в настройках приложения")
        if not self.registered:
            raise RuntimeError("HID не зарегистрирован")
        tv = await self.find_tv()
        if not tv or not (tv.connected and tv.saved_le_pair) or tv.le_connected is False:
            raise RuntimeError("Нужно подключение к выбранному ТВ с сохранённым bond")
        if self.profile.suspended:
            raise RuntimeError("Выбранный ТВ приостановил HID")
        report, pressed = self.profile.report_for(key)
        if report is None:
            raise RuntimeError("Эта клавиша недоступна в режиме Boot")
        channel = report.channel
        if channel is None:
            raise RuntimeError("Выбранный ТВ не подписан на этот отчёт (CCCD)")
        report.send(channel, pressed)
        try:
            await asyncio.sleep(0.09)
        finally:
            if report.channel is channel:
                report.send(channel, bytes(len(pressed)))
        if report.channel is not channel:
            raise RuntimeError("Соединение HID разорвалось до отпускания")
        self.log(f"HID press/release written: {key}")

    async def remote_status(self):
        await self.connect()
        tv = await self.find_tv()
        return {"ok": True, "ready_keys": self.ready_keys(tv)}

    def ready_keys(self, tv):
        ready = self.registered and tv and tv.connected and tv.saved_le_pair and tv.le_connected is not False
        return self.profile.keys_available(power_enabled=self.settings.power_enabled) if ready else []

    def phase(self, tv, keys):
        if not self.settings.address:
            return "unconfigured"
        if self.confirmation_status():
            return "confirmation"
        if keys:
            return "ready" if self.full_report_ready(keys) else "partial_hid"
        if tv and tv.connected and tv.le_connected is not False:
            if any(report.ready for report in self.profile.reports.values()):
                return "subscribed"
            if self.profile.encrypted_le:
                return "encrypted"
            if not tv.bonded:
                return "pairing"
            return "link_lost" if self.was_ready else "link_unverified"
        if self.pairing_mode == "outgoing":
            return "searching" if not tv else "target_found"
        if self.pairing_mode:
            return "waiting_for_tv"
        if self.advertising == "reconnect":
            return "reconnecting"
        if self.was_ready:
            return "link_lost"
        if tv and tv.bonded:
            return "bonded"
        return "idle"

    async def status(self):
        await self.connect()
        tv = await self.find_tv()
        pairable = (await self.props.call_get(ADAPTER, "Pairable")).value
        keys = self.ready_keys(tv)
        return {
            "ok": True, "ready_keys": keys,
            "version": VERSION, "registered": self.registered,
            "target_configured": bool(self.settings.address),
            "power_enabled": self.settings.power_enabled,
            "phase": self.phase(tv, keys),
            "tv": {"known": bool(tv), "connected": bool(tv and tv.connected),
                   "paired": bool(tv and tv.paired), "bonded": bool(tv and tv.bonded),
                   "le_connected": tv.le_connected if tv else None,
                   "le_paired": tv.le_paired if tv else None, "le_bonded": tv.le_bonded if tv else None,
                   "encrypted_le_observed": bool(tv and tv.connected and self.profile.encrypted_le),
                   "services_resolved": bool(tv and tv.services_resolved)},
            "advertising": self.advertising, "seconds": math.ceil(self.pair_seconds),
            "reconnect_advertising_interval_ms": [FAST_ADV_MIN_MS, FAST_ADV_MAX_MS]
                if isinstance(self.advertisement, FastReconnectAdvertisement) and self.advertising == "reconnect" else None,
            "fast_advertising_fallback": self.fast_reconnect_rejected,
            "pairing_mode": self.pairing_mode, "window_result": self.window_result,
            "confirmation_result": self.confirmation_result,
            "gatt_refresh_pending": self.refresh_pending,
            "discovery_owned": self.discovery_owned,
            "incoming_agent_registered": self.incoming_agent_registered,
            "reconnect_enabled": self.reconnect_enabled, "auto_reconnect": self.auto_reconnect,
            "pairable": pairable,
            "protocol": "report" if self.profile.protocol else "boot",
            "subscribed": {name: report.ready for name, report in self.profile.reports.items()},
            "suspended": self.profile.suspended, "runtime": self.runtime,
            **self.reconnect_status(),
            "adapter": self.settings.adapter, "adapter_status": self.adapter_status,
            "last_error": self.error,
            "history": list(self.history),
        }

    async def stop(self):
        self.auto_reconnect = False
        self.reconnect_deadline = 0
        self.reset_auto_rearm()
        try:
            if self.pairing_mode:
                await self.close_window("stopped")
            else:
                await self.release_pairable()
        finally:
            self.reset_connection("stopped")
        self.log("HID stopped")

    async def action(self, action, data):
        if action == "confirm":
            # Confirmation state is owned by this event loop and current
            # Agent1 generation. Never wait for a D-Bus operation or the lock.
            self.confirm(data)
            return {"ok": True}
        async with self.lock:
            if action == "bluetooth":
                if set(data) != {"enabled"}:
                    raise ValueError("Нужно только поле enabled")
                await self.set_bluetooth(data["enabled"])
            elif action == "register":
                await self.register()
            elif action == "connect":
                self.require_target()
                self.require_idle_window()
                await self.connect()
                tv = await self.find_tv()
                if tv and tv.bonded:
                    await self.reconnect()
                else:
                    await self.start_window(incoming=True)
            elif action == "pair":
                incoming = data.get("incoming", False)
                if type(incoming) is not bool:
                    raise ValueError("Некорректный режим сопряжения")
                await self.start_window(incoming)
            elif action == "pair_selected":
                await self.pair_selected()
            elif action == "reconnect":
                refresh = data.get("refresh", False)
                visible = data.get("visible", False)
                if type(refresh) is not bool or type(visible) is not bool or (refresh and visible):
                    raise ValueError("Некорректный режим восстановления")
                await self.reconnect(refresh, visible)
            elif action == "recover_bond":
                await self.start_bond_recovery()
            elif action == "cancel_recovery":
                await self.cancel_bond_recovery()
            elif action == "cancel":
                if self.pairing_mode:
                    await self.close_window("operator_cancelled")
                elif self.recovery_active:
                    await self.cancel_bond_recovery()
                else:
                    self.reconnect_deadline = 0
                    self.resume_on_loss = False
                    await self.stop_advertisement()
            elif action == "stop":
                await self.stop()
            elif action == "key":
                await self.send_key(data.get("key"))
            else:
                raise ValueError("Неизвестное действие")
            self.error = None
            return {"ok": True}

    async def background(self):
        while True:
            try:
                async with self.lock:
                    await asyncio.wait_for(self.maintain(), 25)
            except Exception as exc:
                error = public_error(exc)
                if error != self.error:
                    self.log(error)
                    self.error = error
            await asyncio.sleep(2)


def public_error(exc):
    if isinstance(exc, DBusError):
        return f"BlueZ: {exc.type}"
    if isinstance(exc, (ValueError, RuntimeError)):
        return str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        return "Истекло время ожидания BlueZ"
    return f"Системная ошибка: {type(exc).__name__}"


async def main():
    from .web import serve

    directory = Path("/data")
    controller = Controller(Settings.load(directory))
    server = serve(controller, asyncio.get_running_loop())
    background = asyncio.create_task(controller.background())
    done = asyncio.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(name, done.set)
    print(f"Aurora {VERSION} started", flush=True)
    try:
        await done.wait()
    finally:
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        background.cancel()
        await asyncio.gather(background, return_exceptions=True)
        async with controller.lock:
            await controller.stop()


if __name__ == "__main__":
    asyncio.run(main())
