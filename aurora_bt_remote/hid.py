"""Pairing and reconnect lifecycle for the Home Assistant add-on."""

import asyncio
import json
import re
import signal
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from dbus_next import BusType, DBusError, Message, MessageType, PropertyAccess, Variant
from dbus_next.aio import MessageBus
from dbus_next.service import ServiceInterface, dbus_property, method

from .diagnostics import runtime_status
from .hogp import CHARACTERISTIC, KEYS, ROOT, Profile, option, uuid


VERSION = "0.3.4"
PAIR_SECONDS = 120
BLUEZ = "org.bluez"
DEVICE = BLUEZ + ".Device1"
ADAPTER = BLUEZ + ".Adapter1"
PROPERTIES = "org.freedesktop.DBus.Properties"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
DBUS = "org.freedesktop.DBus"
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
        if not isinstance(adapter, str) or not re.fullmatch(r"hci[0-9]+", adapter):
            raise ValueError("Некорректный adapter, ожидается hciN")
        if not isinstance(address, str) or (address and not re.fullmatch(ADDRESS, address.upper())):
            raise ValueError("Некорректный tv_address")
        if type(auto_reconnect) is not bool:
            raise ValueError("Некорректный auto_reconnect")
        if not isinstance(token, str) or (token and not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token)):
            raise ValueError("remote_token должен содержать 32–128 символов base64url")
        return cls(adapter, address.upper(), auto_reconnect, token)


@dataclass(frozen=True)
class Television:
    path: str
    connected: bool
    paired: bool
    bonded: bool
    services_resolved: bool


class Advertisement(ServiceInterface):
    def __init__(self, owner, pairing):
        super().__init__(BLUEZ + ".LEAdvertisement1")
        self.owner = owner
        self.pairing = pairing

    @dbus_property(access=READ)
    def Type(self) -> 's':
        return "peripheral"

    @dbus_property(access=READ)
    def ServiceUUIDs(self) -> 'as':
        return [uuid(0x1812)]

    @dbus_property(access=READ)
    def LocalName(self) -> 's':
        return "Aurora TV Remote"

    @dbus_property(access=READ)
    def Appearance(self) -> 'q':
        return 0x03C1

    @dbus_property(access=READ)
    def Discoverable(self) -> 'b':
        return self.pairing

    @dbus_property(access=READ)
    def Timeout(self) -> 'q':
        return PAIR_SECONDS if self.pairing else 0

    @method()
    def Release(self):
        if self.owner.advertisement is self:
            self.owner.advertising = None
            self.owner.log("BlueZ released advertisement")


class Agent(ServiceInterface):
    """Agent for Device1.Pair. BlueZ may promote its first registered agent."""

    def __init__(self, owner, peer):
        super().__init__(BLUEZ + ".Agent1")
        self.owner = owner
        self.peer = peer

    def verify(self, peer):
        if peer != self.peer or self.owner.pair_seconds <= 0:
            raise DBusError("org.bluez.Error.Rejected", "Pairing window or peer mismatch")

    @method()
    def RequestAuthorization(self, device: 'o'):
        self.verify(device)
        self.owner.log("Selected TV authorized by scoped agent")

    @method()
    def RequestConfirmation(self, device: 'o', passkey: 'u'):
        self.verify(device)
        raise DBusError("org.bluez.Error.Rejected", "Use system agent for numeric comparison")

    @method()
    def AuthorizeService(self, device: 'o', service: 's'):
        self.verify(device)
        if service.lower() != uuid(0x1812):
            raise DBusError("org.bluez.Error.Rejected", "Only HID is allowed")

    @method()
    def Cancel(self):
        self.owner.log("BlueZ cancelled pairing")

    @method()
    def Release(self):
        pass


class ManagedBus(MessageBus):
    def _finalize(self, err=None):
        # dbus-next 0.2.3 unregisters event-loop handlers but leaves file
        # wrappers open. Releasing them here avoids buildup on BlueZ restarts.
        try:
            super()._finalize(err)
        finally:
            self._stream.close()
            self._sock.close()


class Controller:
    def __init__(self, settings):
        self.settings = settings
        self.adapter = f"/org/bluez/{settings.adapter}"
        self.adapter_status = {}
        self.discovery_owned = False
        self.incoming_agent_registered = False
        self.bus = None
        self.bluez_owner = None
        self.registered = False
        self.advertising = None
        self.advertisement = None
        self.deadline = 0
        self.pairing_mode = None
        self.target_path = None
        self.tv_connected = False
        self.refresh_pending = False
        self.error = None
        self.reconnect_enabled = settings.auto_reconnect
        self.lock = asyncio.Lock()
        self.history = deque(maxlen=48)
        self.profile = Profile(self.accepts_peer, self.log)
        self.runtime = runtime_status()

    def log(self, event):
        self.history.append({"time": time.strftime("%H:%M:%S"), "event": event})
        print(event, flush=True)

    @property
    def pair_seconds(self):
        return max(0, self.deadline - asyncio.get_running_loop().time())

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
            bus.add_message_handler(self.event)
            for rule in (
                "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.Properties'",
                "type='signal',sender='org.bluez',interface='org.freedesktop.DBus.ObjectManager'",
                "type='signal',sender='org.freedesktop.DBus',member='NameOwnerChanged',arg0='org.bluez'",
            ):
                await self.bus_call(bus, "AddMatch", "s", [rule])
            self.manager = await self.interface(bus, "/", OBJECTS)
            objects = await self.manager.call_get_managed_objects()
            adapter = objects.get(self.adapter, {})
            if not all(BLUEZ + "." + name in adapter for name in ("GattManager1", "LEAdvertisingManager1", "Adapter1")):
                raise RuntimeError("На выбранном адаптере нет GATT или LE Advertising Manager")
            intro = await bus.introspect(BLUEZ, self.adapter)
            proxy = bus.get_proxy_object(BLUEZ, self.adapter, intro)
            self.gatt = proxy.get_interface(BLUEZ + ".GattManager1")
            self.adv = proxy.get_interface(BLUEZ + ".LEAdvertisingManager1")
            self.props = proxy.get_interface(PROPERTIES)
            self.adapter_api = proxy.get_interface(ADAPTER)
            self.agent_manager = await self.interface(bus, "/org/bluez", BLUEZ + ".AgentManager1")
            self.bus = bus
        except BaseException:
            bus.disconnect()
            bus._finalize()
            self.bluez_owner = None
            raise

    @staticmethod
    async def interface(bus, path, interface):
        intro = await bus.introspect(BLUEZ, path)
        return bus.get_proxy_object(BLUEZ, path, intro).get_interface(interface)

    async def device_proxy(self, path):
        return await self.interface(self.bus, path, DEVICE)

    def event(self, message):
        if message.message_type == MessageType.METHOD_CALL:
            return self.handle_bluez_method(message)
        if message.message_type != MessageType.SIGNAL:
            return False
        if message.sender == DBUS and message.member == "NameOwnerChanged":
            if message.body[:2] == [BLUEZ, self.bluez_owner]:
                self.reset_connection()
                self.log("BlueZ owner changed")
            return False
        if message.sender != self.bluez_owner:
            return False
        if message.interface == OBJECTS and message.member == "InterfacesAdded":
            path, interfaces = message.body
            self.observe(path, interfaces.get(DEVICE, {}))
        elif message.interface == OBJECTS and message.member == "InterfacesRemoved":
            path, interfaces = message.body
            if path == self.target_path and DEVICE in interfaces:
                self.target_path = None
                self.profile.reset()
                self.log("Selected TV removed by BlueZ")
        elif message.interface == PROPERTIES and message.member == "PropertiesChanged":
            interface, changes, _ = message.body
            if interface == DEVICE:
                self.observe(message.path, changes)
            elif interface == ADAPTER and message.path == self.adapter:
                if changes.get("Powered") == Variant("b", False):
                    self.profile.reset()
        return False

    def observe(self, path, changes):
        if not path.startswith(self.adapter + "/"):
            return
        if self.is_selected(changes):
            if self.target_path != path:
                self.profile.reset()
                self.target_path = path
                self.log("Selected TV visible to BlueZ")
        if path != self.target_path:
            return
        if "Address" in changes and not self.is_selected(changes):
            self.target_path = None
            self.profile.reset()
            return
        if "Connected" in changes:
            self.track_connection(changes["Connected"].value)
        if any(changes.get(key) == Variant("b", False) for key in ("Paired", "Bonded")):
            self.profile.reset()
        for key in ("Connected", "Paired", "Bonded", "ServicesResolved"):
            if key in changes:
                self.log(f"Selected TV {key}={changes[key].value}")

    def handle_bluez_method(self, message):
        if not message.path or not (message.path.startswith(ROOT + "/") or message.path in (ADV, AGENT)):
            return False
        if not (message.interface or "").startswith(BLUEZ + "."):
            return False
        if message.sender != self.bluez_owner:
            raise DBusError("org.bluez.Error.Failed", "Expected BlueZ sender")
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
        try:
            reply = Message.new_method_return(message, "hq", [0, mtu], [receiver.fileno()])
            sent = self.bus.send(reply)
        except BaseException:
            receiver.close()
            report.close()
            raise

        def close_sender_copy(future):
            receiver.close()
            if (future.cancelled() or future.exception()) and report.channel is channel:
                report.close()

        sent.add_done_callback(close_sender_copy)
        return True

    def reset_connection(self):
        if self.bus is not None:
            self.bus.disconnect()
        self.bus = None
        self.bluez_owner = None
        self.discovery_owned = False
        self.incoming_agent_registered = False
        self.registered = False
        self.advertising = None
        self.advertisement = None
        self.deadline = 0
        self.pairing_mode = None
        self.target_path = None
        self.tv_connected = False
        self.refresh_pending = False
        self.profile.reset()

    def track_connection(self, connected):
        if self.tv_connected and not connected:
            self.profile.reset()
            self.refresh_pending = self.registered
        self.tv_connected = connected

    def is_selected(self, properties):
        return bool(self.settings.address) and option(properties, "Address", "s", "").upper() == self.settings.address

    async def find_tv(self):
        objects = await self.manager.call_get_managed_objects()
        adapter = objects.get(self.adapter, {})
        properties = adapter.get(ADAPTER, {})
        advertising = adapter.get(BLUEZ + ".LEAdvertisingManager1", {})
        self.adapter_status = {
            "powered": option(properties, "Powered", "b", False),
            "discovering": option(properties, "Discovering", "b", False),
            "roles": option(properties, "Roles", "as", []),
            "advertising_supported": option(advertising, "SupportedInstances", "y", 0),
            "advertising_active": option(advertising, "ActiveInstances", "y", 0),
        }
        matches = [
            (path, interfaces[DEVICE])
            for path, interfaces in objects.items()
            if path.startswith(self.adapter + "/") and DEVICE in interfaces and self.is_selected(interfaces[DEVICE])
        ]
        if len(matches) != 1:
            self.track_connection(False)
            self.target_path = None
            self.profile.reset()
            return None
        path, fields = matches[0]
        if self.target_path != path:
            self.profile.reset()
            self.target_path = path
        tv = Television(path, *(option(fields, key, "b", False) for key in
                                ("Connected", "Paired", "Bonded", "ServicesResolved")))
        self.track_connection(tv.connected)
        return tv

    async def register(self):
        await self.connect()
        if self.registered:
            return
        try:
            for path, interface in self.profile.objects.items():
                self.bus.export(path, interface)
            await asyncio.wait_for(self.gatt.call_register_application(ROOT, {}), 8)
        except BaseException:
            self.reset_connection()
            raise
        self.registered = True
        self.log("GATT HID registered")

    async def advertise(self, mode, reset=True):
        if reset:
            await self.stop_advertisement()
        ad = Advertisement(self, mode in ("pair", "recover"))
        self.advertisement = ad
        self.bus.export(ADV, ad)
        try:
            await asyncio.wait_for(self.adv.call_register_advertisement(ADV, {}), 8)
        except BaseException:
            # A timed-out registration may have succeeded on BlueZ.
            self.reset_connection()
            raise
        self.advertising = mode

    async def start_discovery(self):
        # Discovery sessions and filters belong to this unique D-Bus sender.
        # Never stop another client's discovery or change adapter properties.
        if self.discovery_owned:
            return
        try:
            await asyncio.wait_for(self.adapter_api.call_set_discovery_filter({
                "Transport": Variant("s", "auto"),
                "Pattern": Variant("s", self.settings.address),
                "DuplicateData": Variant("b", False),
            }), 5)
            await asyncio.wait_for(self.adapter_api.call_start_discovery(), 8)
            self.discovery_owned = True
            self.log("Aurora target discovery started (auto transport)")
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

    async def close_incoming_agent(self):
        if not self.incoming_agent_registered:
            return
        try:
            await asyncio.wait_for(self.agent_manager.call_unregister_agent(AGENT), 5)
        except DBusError as exc:
            if exc.type != "org.bluez.Error.DoesNotExist":
                self.reset_connection()
                raise
        except BaseException:
            self.reset_connection()
            raise
        self.incoming_agent_registered = False
        self.bus.unexport(AGENT)
        self.log("Scoped incoming agent removed")

    async def stop_advertisement(self):
        await self.stop_discovery()
        if self.advertisement is not None:
            if self.advertising:
                try:
                    await asyncio.wait_for(self.adv.call_unregister_advertisement(ADV), 5)
                except DBusError as exc:
                    if exc.type != "org.bluez.Error.DoesNotExist":
                        self.reset_connection()
                        raise
                except BaseException:
                    self.reset_connection()
                    raise
            self.bus.unexport(ADV)
        self.advertisement = None
        self.advertising = None
        self.deadline = 0
        self.pairing_mode = None
        await self.close_incoming_agent()

    def require_target(self):
        if not self.settings.address:
            raise RuntimeError("Укажите проверенный Bluetooth-адрес ТВ в настройках дополнения")

    async def arm_incoming(self, tv, pairing_mode, advertising_mode):
        # A user-initiated window for one configured peer. Register the
        # agent before advertising; never request default agent or change
        # global adapter properties.
        await self.stop_advertisement()
        self.deadline = asyncio.get_running_loop().time() + PAIR_SECONDS
        self.pairing_mode = pairing_mode
        peer = tv.path if tv else self.adapter + "/dev_" + self.settings.address.replace(":", "_")
        self.bus.export(AGENT, Agent(self, peer))
        try:
            await asyncio.wait_for(self.agent_manager.call_register_agent(AGENT, "NoInputNoOutput"), 5)
            self.incoming_agent_registered = True
            self.log("Scoped incoming agent registered before advertising")
            pairable = False
            for _ in range(10):
                pairable = (await self.props.call_get(ADAPTER, "Pairable")).value
                if pairable:
                    break
                await asyncio.sleep(.2)
            self.log(f"Incoming preflight Pairable={pairable}")
            if not pairable:
                raise RuntimeError("BlueZ не разрешил входящее сопряжение; системные настройки не изменены")
            await self.advertise(advertising_mode, reset=False)
        except BaseException:
            self.reset_connection()
            raise

    async def start_window(self, incoming=False):
        self.require_target()
        await self.connect()
        tv = await self.find_tv()
        if tv and tv.bonded:
            raise RuntimeError("Bond ТВ уже сохранён. Используйте переподключение")
        await self.register()
        if incoming:
            await self.arm_incoming(tv, "incoming", "pair")
        else:
            await self.advertise("pair")
            self.deadline = asyncio.get_running_loop().time() + PAIR_SECONDS
            self.pairing_mode = "outgoing"
            await self.start_discovery()
        self.log(f"Pairing window opened ({self.pairing_mode})")

    async def pair_selected(self):
        if self.advertising != "pair" or self.pairing_mode != "outgoing" or self.pair_seconds <= 0:
            raise RuntimeError("Откройте окно исходящего сопряжения")
        tv = await self.find_tv()
        if not tv:
            raise RuntimeError("BlueZ пока не видит выбранный ТВ. Откройте поиск на ТВ")
        if tv.paired or tv.bonded:
            raise RuntimeError("В BlueZ уже есть запись о сопряжении ТВ. Проверьте состояние bond")
        # Release our discovery session before pairing; other clients keep theirs.
        await self.stop_discovery()
        proxy = await self.device_proxy(tv.path)
        agent = Agent(self, tv.path)
        self.bus.export(AGENT, agent)
        try:
            await asyncio.wait_for(self.agent_manager.call_register_agent(AGENT, "NoInputNoOutput"), 5)
            try:
                await asyncio.wait_for(proxy.call_pair(), min(35, self.pair_seconds))
                self.log("Device1.Pair completed for selected TV")
            except asyncio.TimeoutError:
                try:
                    await asyncio.wait_for(proxy.call_cancel_pairing(), 4)
                except (DBusError, asyncio.TimeoutError):
                    self.log("BlueZ did not acknowledge cancellation")
                raise RuntimeError("Время ожидания Device1.Pair истекло") from None
        finally:
            if self.bus is not None:
                try:
                    await asyncio.wait_for(self.agent_manager.call_unregister_agent(AGENT), 5)
                except DBusError as exc:
                    if exc.type != "org.bluez.Error.DoesNotExist":
                        self.reset_connection()
                        raise
                except BaseException:
                    self.reset_connection()
                    raise
                finally:
                    if self.bus is not None:
                        self.bus.unexport(AGENT)

    async def refresh_profile(self):
        # BlueZ retains a bonded peer's CCC values after the notification FD
        # closes. Removing this application invalidates CCC only for its handles.
        await self.stop_advertisement()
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
        await self.connect()
        tv = await self.find_tv()
        if not tv or not tv.paired or not tv.bonded:
            raise RuntimeError("Для переподключения нужен сохранённый bond выбранного ТВ")
        if refresh and tv.connected:
            raise RuntimeError("Перед обновлением GATT отключите Aurora на ТВ, сохранив bond")
        # Keep the previously successful GATT registration on normal reconnect.
        # Explicit refresh is available for a stale CCCD/cache after link recovery.
        if self.registered and not tv.connected and refresh:
            await self.refresh_profile()
        await self.register()
        self.reconnect_enabled = True
        if visible:
            await self.arm_incoming(tv, "recovery", "recover")
            self.log("Bonded recovery window opened for 120 seconds with scoped agent; no bond deletion")
        elif self.advertising != "reconnect" and not tv.connected:
            await self.advertise("reconnect")
            self.log("Connectable, non-discoverable advertising enabled")

    async def maintain(self):
        if not (self.advertisement or self.reconnect_enabled):
            return
        await self.connect()
        tv = await self.find_tv()
        paired = tv and tv.paired and tv.bonded
        if self.pairing_mode == "recovery":
            # The old bond must not end a repair window prematurely.
            # Keep the scoped agent until the window expires, even if
            # BlueZ releases the advertisement when the TV connects.
            if self.pair_seconds:
                return
            await self.stop_advertisement()
            self.log("Bonded recovery window ended")
            if paired:
                await self.reconnect()
            return
        if self.pairing_mode:
            if paired or not self.pair_seconds or not self.advertising:
                await self.stop_advertisement()
                self.log("Pairing window closed")
                if paired:
                    await self.reconnect()
            return
        if self.reconnect_enabled and paired:
            if self.advertising != "reconnect" and not tv.connected:
                await self.reconnect()
        elif self.advertising == "reconnect" and not paired:
            await self.stop_advertisement()
            self.log("Reconnect advertisement closed because bond is missing")

    async def send_key(self, key):
        if not isinstance(key, str) or key not in KEYS:
            raise ValueError("Неизвестная команда HID")
        if not self.registered:
            raise RuntimeError("HID не зарегистрирован")
        tv = await self.find_tv()
        if not tv or not (tv.connected and tv.paired and tv.bonded):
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
        ready = self.registered and tv and tv.connected and tv.paired and tv.bonded
        return self.profile.keys_available() if ready else []

    async def status(self):
        await self.connect()
        tv = await self.find_tv()
        return {
            "ok": True, "ready_keys": self.ready_keys(tv),
            "version": VERSION, "registered": self.registered,
            "target_configured": bool(self.settings.address),
            "tv": {"known": bool(tv), "connected": bool(tv and tv.connected),
                   "paired": bool(tv and tv.paired), "bonded": bool(tv and tv.bonded),
                   "services_resolved": bool(tv and tv.services_resolved)},
            "advertising": self.advertising, "seconds": int(self.pair_seconds),
            "pairing_mode": self.pairing_mode, "gatt_refresh_pending": self.refresh_pending,
            "discovery_owned": self.discovery_owned,
            "incoming_agent_registered": self.incoming_agent_registered,
            "reconnect_enabled": self.reconnect_enabled,
            "pairable": (await self.props.call_get(ADAPTER, "Pairable")).value,
            "protocol": "report" if self.profile.protocol else "boot",
            "subscribed": {name: report.ready for name, report in self.profile.reports.items()},
            "suspended": self.profile.suspended, "runtime": self.runtime,
            "adapter": self.settings.adapter, "adapter_status": self.adapter_status,
            "last_error": self.error,
            "history": list(self.history),
        }

    async def stop(self):
        self.reconnect_enabled = False
        self.reset_connection()
        self.log("HID stopped")

    async def action(self, action, data):
        async with self.lock:
            if action == "register":
                await self.register()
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
