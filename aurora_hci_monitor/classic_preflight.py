"""Opt-in bounded Classic HID feasibility probe. No HID reports, pairing,
global settings, listener, or daemon restart. Always releases own profile."""
import asyncio
import errno
import re
import socket
import os
import struct
import json

UUID = "00001124-0000-1000-8000-00805f9b34fb"
BLUEZ = "org.bluez"
PATH = "/org/dom_aurora/classic_preflight"
ADDRESS = re.compile(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}")
PSMS = (0x11, 0x13)
# Linux Bluetooth socket UAPI; request authenticated/encrypted link.
SOL_BT = getattr(socket, "SOL_BLUETOOTH", 274)
BT_SECURITY = getattr(socket, "BT_SECURITY", 4)
SEC_MEDIUM = 2

def value(properties, name, default=None):
    item = properties.get(name)
    return getattr(item, "value", item) if item is not None else default

def selected_peer(objects, adapter, target):
    """Require the actual selected adapter and a saved Classic bond."""
    ap = "/org/bluez/" + adapter
    adapter_props = objects.get(ap, {}).get(BLUEZ + ".Adapter1", {})
    local = value(adapter_props, "Address", "")
    if not ADDRESS.fullmatch(local) or value(adapter_props, "Powered") is not True:
        raise ValueError("adapter_unavailable")
    peer = objects.get(ap + "/dev_" + target.replace(":", "_"), {})
    dev = peer.get(BLUEZ + ".Device1", {})
    classic = peer.get(BLUEZ + ".Bearer.BREDR1", {})
    if (value(dev, "Address") != target or value(dev, "Blocked") is True
        or value(dev, "Paired") is not True
        or value(classic, "Bonded") is not True
        or value(classic, "Paired") is not True):
        raise ValueError("no_verified_classic_bond")
    if value(dev, "Connected") is not False or value(classic, "Connected") is not False:
        raise ValueError("selected_peer_already_connected")
    if UUID.lower() in [x.lower() for x in value(adapter_props, "UUIDs", [])]:
        raise ValueError("classic_hid_already_advertised")
    return local

def local_psms(local, socket_factory=socket.socket):
    """Bind and close; do not listen, reserve permanently, or change BlueZ."""
    result = {}
    for psm in PSMS:
        try:
            with socket_factory(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP) as s:
                s.bind((local, psm))
            result[hex(psm)] = "available"
        except OSError as exc:
            result[hex(psm)] = errno.errorcode.get(exc.errno, "socket_error")
    return result

def outgoing_channels(local, target, socket_factory=socket.socket):
    """Open control and interrupt in order using the existing bond.
    Send NO bytes. A socket connection is not proof of HID readiness."""
    sockets = []
    result = {}
    try:
        for psm in PSMS:
            key = hex(psm)
            try:
                s = socket_factory(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
                sockets.append(s)
                s.settimeout(8)
                s.setsockopt(SOL_BT, BT_SECURITY, struct.pack("BB", SEC_MEDIUM, 0))
                s.bind((local, 0))
                s.connect((target, psm))
                result[key] = "connected"
            except TimeoutError:
                result[key] = "timeout"
                break
            except OSError as exc:
                result[key] = errno.errorcode.get(exc.errno, "socket_error")
                break
        return result
    finally:
        for s in reversed(sockets):
            s.close()

# Standard keyboard report (no device/brand impersonation).
DESCRIPTOR = "05010906a101050719e029e71500250175019508810295017508810395067508150025650507190029658100c0"
SDP = f"""<record>
<attribute id="0x0001"><sequence><uuid value="0x1124"/></sequence></attribute>
<attribute id="0x0004"><sequence><sequence><uuid value="0x0100"/><uint16 value="0x0011"/></sequence><sequence><uuid value="0x0011"/></sequence></sequence></attribute>
<attribute id="0x0005"><sequence><uuid value="0x1002"/></sequence></attribute>
<attribute id="0x0009"><sequence><sequence><uuid value="0x1124"/><uint16 value="0x0101"/></sequence></sequence></attribute>
<attribute id="0x000d"><sequence><sequence><sequence><uuid value="0x0100"/><uint16 value="0x0013"/></sequence><sequence><uuid value="0x0011"/></sequence></sequence></sequence></attribute>
<attribute id="0x0100"><text value="Aurora Classic preflight"/></attribute>
<attribute id="0x0200"><uint16 value="0x0100"/></attribute>
<attribute id="0x0201"><uint16 value="0x0111"/></attribute>
<attribute id="0x0202"><uint8 value="0x40"/></attribute>
<attribute id="0x0203"><uint8 value="0"/></attribute>
<attribute id="0x0204"><boolean value="true"/></attribute>
<attribute id="0x0205"><boolean value="true"/></attribute>
<attribute id="0x0206"><sequence><sequence><uint8 value="0x22"/><text encoding="hex" value="{DESCRIPTOR}"/></sequence></sequence></attribute>
<attribute id="0x0207"><sequence><sequence><uint16 value="0x0409"/><uint16 value="0x0100"/></sequence></sequence></attribute>
<attribute id="0x020d"><boolean value="false"/></attribute>
<attribute id="0x020e"><boolean value="false"/></attribute>
</record>"""

async def probe(adapter, target):
    from dbus_next import BusType, Message, MessageType, Variant, DBusError
    from dbus_next.aio import MessageBus
    from dbus_next.service import ServiceInterface, method

    class RejectIncoming(ServiceInterface):
        def __init__(self):
            super().__init__(BLUEZ + ".Profile1")

        @method()
        def Release(self):
            pass

        @method()
        def NewConnection(self, device: 'o', fd: 'h', properties: 'a{sv}'):
            if isinstance(fd, int) and fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            raise DBusError(BLUEZ + ".Error.Rejected", "Preflight does not accept incoming connections")

        @method()
        def RequestDisconnection(self, device: 'o'):
            pass

    bus = await asyncio.wait_for(MessageBus(bus_type=BusType.SYSTEM, negotiate_unix_fd=True).connect(), 5)
    result = {"mode": "classic_preflight", "hid_ready": False}
    registered = False
    try:
        async def call(path, interface, member, signature="", body=None):
            message = Message(destination=BLUEZ, path=path, interface=interface,
                              member=member, signature=signature, body=body or [])
            return await asyncio.wait_for(bus.call(message), 6)

        async def snapshot():
            reply = await call("/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
            if reply.message_type == MessageType.ERROR:
                raise RuntimeError("object_manager_unavailable")
            return reply.body[0]

        objects = await snapshot()
        local = selected_peer(objects, adapter, target)
        result["local_psms"] = local_psms(local)
        bus.export(PATH, RejectIncoming())
        reply = await call("/org/bluez", BLUEZ + ".ProfileManager1", "RegisterProfile", "osa{sv}", [
            PATH, UUID, {"Name": Variant("s", "Aurora Classic preflight"),
                         "Role": Variant("s", "server"),
                         "RequireAuthentication": Variant("b", True),
                         "RequireAuthorization": Variant("b", True),
                         "AutoConnect": Variant("b", False),
                         "ServiceRecord": Variant("s", SDP)}])
        if reply.message_type == MessageType.ERROR:
            result["profile_registration"] = reply.error_name
            result["uuid_conflict"] = any("already registered" in str(x).lower() for x in reply.body)
            return result
        registered = True
        result["profile_registration"] = "accepted"
        state = await snapshot()
        props = state.get("/org/bluez/" + adapter, {}).get(BLUEZ + ".Adapter1", {})
        result["sdp_uuid_visible"] = UUID.lower() in [x.lower() for x in value(props, "UUIDs", [])]
        if not result["sdp_uuid_visible"]:
            result["outgoing"] = "skipped_no_verified_service"
            return result
        # Revalidate the target after registering the profile. Do not start
        # if another link arrived or the bond changed during the D-Bus calls.
        props = state["/org/bluez/" + adapter][BLUEZ + ".Adapter1"]
        uuids = props.get("UUIDs")
        # Work with a shallow copy only; the original snapshot is unchanged.
        adapter_path = "/org/bluez/" + adapter
        checking = dict(state)
        checking[adapter_path] = dict(state[adapter_path])
        checking[adapter_path][BLUEZ + ".Adapter1"] = dict(props, UUIDs=[x for x in value(props, "UUIDs", []) if x.lower()!=UUID])
        if selected_peer(checking, adapter, target) != local:
            raise ValueError("adapter_changed")
        result["outgoing"] = await asyncio.to_thread(outgoing_channels, local, target)
        return result
    except (ValueError, RuntimeError) as exc:
        result["blocked"] = str(exc)
        return result
    finally:
        try:
            if registered:
                await call("/org/bluez", BLUEZ + ".ProfileManager1", "UnregisterProfile", "o", [PATH])
        finally:
            # The daemon also removes profiles owned by the disconnected bus.
            bus.disconnect()

def run(adapter, target):
    if not re.fullmatch(r"hci[0-9]+", adapter) or not ADDRESS.fullmatch(target):
        raise ValueError("invalid_config")
    result = asyncio.run(probe(adapter, target))
    print(json.dumps(result, sort_keys=True), flush=True)
