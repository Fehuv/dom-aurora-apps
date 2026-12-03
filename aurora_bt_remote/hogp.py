"""BlueZ external HID service with one notification socket per selected ATT peer."""

import asyncio
import os
import socket

from dbus_next import DBusError, PropertyAccess, Variant
from dbus_next.service import ServiceInterface, dbus_property, method


ROOT = "/org/aurora/hid"
SERVICE = ROOT + "/service0"
READ = PropertyAccess.READ
CHARACTERISTIC = "org.bluez.GattCharacteristic1"
ENCRYPT_READ = ["encrypt-read"]
ENCRYPT_WRITE = ["write-without-response", "encrypt-write"]
INPUT_FLAGS = [*ENCRYPT_READ, "notify", "encrypt-notify"]

# Report 1: eight-byte keyboard input and one-byte LED output.
# Report 2: one little-endian 16-bit Consumer usage. ATT carries no report ID.
REPORT_MAP = bytes.fromhex(
    "05 01 09 06 A1 01 85 01 05 07 19 E0 29 E7 15 00 25 01 75 01 95 08 81 02 "
    "95 01 75 08 81 01 95 06 75 08 15 00 25 65 05 07 19 00 29 65 81 00 "
    "05 08 19 01 29 05 15 00 25 01 75 01 95 05 91 02 95 01 75 03 91 01 C0 "
    "05 0C 09 01 A1 01 85 02 15 00 26 FF 03 19 00 2A FF 03 75 10 95 01 81 00 C0"
)
KEYS = {
    "up": ("keyboard", 0x52),
    "down": ("keyboard", 0x51),
    "left": ("keyboard", 0x50),
    "right": ("keyboard", 0x4F),
    "ok": ("consumer", 0x41),
    "back": ("consumer", 0x224),
    "home": ("consumer", 0x223),
    "menu": ("consumer", 0x40),
    "volume_up": ("consumer", 0xE9),
    "volume_down": ("consumer", 0xEA),
    "mute": ("consumer", 0xE2),
    "play_pause": ("consumer", 0xCD),
    "next": ("consumer", 0xB5),
    "previous": ("consumer", 0xB6),
    "power": ("consumer", 0x0030),
}


def uuid(number):
    return f"{number:08x}-0000-1000-8000-00805f9b34fb"


def option(options, name, signature, default):
    return options.get(name, Variant(signature, default)).value


def read_slice(value, options):
    offset = option(options, "offset", "q", 0)
    if offset > len(value):
        raise DBusError("org.bluez.Error.InvalidOffset", "Offset exceeds value")
    return value[offset:]


class Service(ServiceInterface):
    def __init__(self, number):
        super().__init__("org.bluez.GattService1")
        self.number = number

    @dbus_property(access=READ)
    def UUID(self) -> 's':
        return uuid(self.number)

    @dbus_property(access=READ)
    def Primary(self) -> 'b':
        return True

    @dbus_property(access=READ)
    def Includes(self) -> 'ao':
        return []


class Characteristic(ServiceInterface):
    def __init__(self, profile, number, flags, initial, label, service=SERVICE):
        super().__init__(CHARACTERISTIC)
        self.profile = profile
        self.number = number
        self.flags = flags
        self.value = initial
        self.label = label
        self.service = service

    @dbus_property(access=READ)
    def UUID(self) -> 's':
        return uuid(self.number)

    @dbus_property(access=READ)
    def Service(self) -> 'o':
        return self.service

    @dbus_property(access=READ)
    def Flags(self) -> 'as':
        return self.flags

    @method()
    def ReadValue(self, options: 'a{sv}') -> 'ay':
        self.profile.authorize(option(options, "device", "o", "/"))
        if "encrypt-read" not in self.flags:
            raise DBusError("org.bluez.Error.NotPermitted", "Read denied")
        self.profile.log(f"GATT read {self.label}")
        result = read_slice(self.value, options)
        self.profile.observe_encrypted(options)
        return result

    @method()
    def WriteValue(self, value: 'ay', options: 'a{sv}'):
        self.write(value, options)

    def write(self, value, options):
        self.profile.authorize(option(options, "device", "o", "/"))
        if "encrypt-write" not in self.flags:
            raise DBusError("org.bluez.Error.NotPermitted", "Write denied")
        if option(options, "offset", "q", 0) != 0:
            raise DBusError("org.bluez.Error.InvalidOffset", "HID writes start at zero")
        if len(value) != 1:
            raise DBusError("org.bluez.Error.InvalidValueLength", "Expected one byte")
        if self.label in {"protocol", "control"} and value[0] not in (0, 1):
            raise DBusError("org.bluez.Error.NotSupported", "Expected 0 or 1")
        self.value = bytes(value)
        if self.label == "protocol":
            self.profile.protocol = value[0]
        if self.label == "control":
            self.profile.suspended = value[0] == 0
        self.profile.observe_encrypted(options)
        self.profile.log(f"GATT write {self.label}")


class InputReport(Characteristic):
    def __init__(self, profile, number, label, size):
        super().__init__(profile, number, INPUT_FLAGS, bytes(size), label)
        self.size = size
        self.channel = None
        self.loop = None

    @dbus_property(access=READ)
    def NotifyAcquired(self) -> 'b':
        return self.ready

    @method()
    def AcquireNotify(self, options: 'a{sv}') -> 'hq':
        # The controller sends the actual reply so it can close the passed FD
        # once dbus-next confirms sendmsg completed.
        raise DBusError("org.bluez.Error.Failed", "No notification channel")

    @method()
    def StartNotify(self):
        self.profile.log(f"BlueZ requested unscoped StartNotify for {self.label}")
        raise DBusError("org.bluez.Error.NotSupported", "Peer-scoped AcquireNotify required")

    @method()
    def StopNotify(self):
        # This call has no peer identity. The socket lifecycle owns cleanup.
        pass

    @property
    def ready(self):
        return self.channel is not None

    def acquire(self, peer):
        self.profile.authorize(peer)
        if self.ready:
            raise DBusError("org.bluez.Error.Failed", "Notification channel already open")
        sender, receiver = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        sender.setblocking(False)
        receiver.setblocking(False)
        self.channel = sender
        self.loop = asyncio.get_running_loop()
        self.loop.add_reader(sender.fileno(), self.close)
        self.profile.encrypted_le = True
        self.profile.log(f"GATT subscribed {self.label}")
        return receiver

    def close(self):
        if self.channel is not None:
            self.loop.remove_reader(self.channel.fileno())
            self.channel.close()
            self.channel = None
            if not any(report.ready for report in self.profile.reports.values()):
                self.profile.encrypted_le = False
                self.profile.log("Last selected LE notification channel closed")
        self.value = bytes(self.size)

    def send(self, channel, value):
        if channel is None or self.channel is not channel:
            raise RuntimeError("Соединение HID разорвано")
        try:
            os.write(channel.fileno(), value)
        except OSError:
            self.close()
            raise RuntimeError("Соединение HID разорвано") from None
        # A read can observe the report, but there is no broadcast Value property.
        self.value = value


class ReportReference(ServiceInterface):
    def __init__(self, profile, characteristic, report_id, report_type):
        super().__init__("org.bluez.GattDescriptor1")
        self.profile = profile
        self.characteristic = characteristic
        self.value = bytes((report_id, report_type))

    @dbus_property(access=READ)
    def UUID(self) -> 's':
        return uuid(0x2908)

    @dbus_property(access=READ)
    def Characteristic(self) -> 'o':
        return self.characteristic

    @dbus_property(access=READ)
    def Flags(self) -> 'as':
        return ENCRYPT_READ

    @method()
    def ReadValue(self, options: 'a{sv}') -> 'ay':
        return self.read(options)

    def read(self, options):
        self.profile.authorize(option(options, "device", "o", "/"))
        self.profile.log("GATT read Report Reference")
        result = read_slice(self.value, options)
        self.profile.observe_encrypted(options)
        return result


class Profile:
    def __init__(self, accepts_peer, log):
        self.accepts_peer = accepts_peer
        self.log = log
        self.protocol = 1
        self.suspended = False
        self.encrypted_le = False
        self.objects = {SERVICE: Service(0x1812)}
        self.characteristics = {}
        self.reports = {}
        self.references = {}
        self.notify_paths = {}

        self.add("information", 0x2A4A, ENCRYPT_READ, bytes.fromhex("11010002"))
        self.add("map", 0x2A4B, ENCRYPT_READ, REPORT_MAP)
        self.add("protocol", 0x2A4E, [*ENCRYPT_READ, *ENCRYPT_WRITE], b'\x01')
        self.add("control", 0x2A4C, ENCRYPT_WRITE, b'\x00')
        self.add_report("keyboard", 0x2A4D, 8, report_id=1)
        self.add_report("consumer", 0x2A4D, 2, report_id=2)
        self.add("leds", 0x2A4D, [*ENCRYPT_READ, *ENCRYPT_WRITE], b'\x00')
        self.add_reference("leds", 1, 2)
        self.add_report("boot", 0x2A22, 8)
        self.add("boot_leds", 0x2A32, [*ENCRYPT_READ, *ENCRYPT_WRITE], b'\x00')

        dis = ROOT + "/service1"
        battery = ROOT + "/service2"
        self.objects[dis] = Service(0x180A)
        self.add("manufacturer", 0x2A29, ENCRYPT_READ, b"DOM Aurora", dis)
        self.add("model", 0x2A24, ENCRYPT_READ, b"Aurora TV Remote", dis)
        # Bluetooth SIG 0xFFFF is reserved for internal/testing use.
        self.add("pnp", 0x2A50, ENCRYPT_READ, bytes.fromhex("01ffff00000001"), dis)
        self.objects[battery] = Service(0x180F)
        # Fixed level for a mains-powered virtual accessory.
        self.add("battery_level", 0x2A19, ENCRYPT_READ, b'\x64', battery)

    def add(self, label, number, flags, initial, service=SERVICE):
        characteristic = Characteristic(self, number, flags, initial, label, service)
        self.characteristics[label] = characteristic
        self.objects[f"{service}/char_{label}"] = characteristic

    def add_report(self, label, number, size, report_id=None):
        path = f"{SERVICE}/char_{label}"
        report = InputReport(self, number, label, size)
        self.reports[label] = self.objects[path] = self.notify_paths[path] = report
        if report_id is not None:
            self.add_reference(label, report_id, 1)

    def add_reference(self, label, report_id, report_type):
        path = f"{SERVICE}/char_{label}"
        reference = ReportReference(self, path, report_id, report_type)
        self.references[label] = self.objects[path + "/desc0"] = reference

    def authorize(self, path):
        if not self.accepts_peer(path):
            raise DBusError("org.bluez.Error.Failed", "HID peer is not the selected TV")

    def reset(self):
        for report in self.reports.values():
            report.close()
        self.protocol = 1
        self.suspended = False
        self.encrypted_le = False
        self.characteristics["protocol"].value = b'\x01'
        for label in ("control", "leds", "boot_leds"):
            self.characteristics[label].value = b'\x00'

    def observe_encrypted(self, options):
        # Called only after BlueZ dispatches an encrypted operation from the
        # selected peer. Device1.Connected/ServicesResolved provide no evidence.
        if not self.encrypted_le and option(options, "link", "s", "") == "LE":
            self.encrypted_le = True
            self.log("Encrypted LE GATT access observed for selected TV")

    def notifications_complete(self):
        names = ("keyboard", "consumer") if self.protocol else ("boot",)
        return all(self.reports[name].ready for name in names)

    def keys_available(self, *, power_enabled=False):
        if self.suspended:
            return []
        return [
            key for key in KEYS
            if (key != "power" or power_enabled)
            and (report := self.report_for(key)[0]) is not None and report.ready
        ]

    def report_for(self, key):
        kind, usage = KEYS[key]
        if self.protocol == 0:
            if key == "ok":
                return self.reports["boot"], bytes((0, 0, 0x28, 0, 0, 0, 0, 0))
            if kind != "keyboard":
                return None, b""
            report = self.reports["boot"]
        else:
            report = self.reports[kind]
        value = (bytes((0, 0, usage, 0, 0, 0, 0, 0)) if kind == "keyboard"
                 else usage.to_bytes(2, "little"))
        return report, value
