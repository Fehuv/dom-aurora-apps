import asyncio
import os
import shutil
import socket
import unittest
from unittest.mock import AsyncMock, patch

from dbus_next import Message, MessageType, Variant

from aurora_bt_remote import hid, hogp
from test_remote import OTHER_PATH, TV, TV_PATH


@unittest.skipUnless(shutil.which("dbus-daemon"), "dbus-daemon required")
class DbusNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.daemon = await asyncio.create_subprocess_exec(
            "dbus-daemon", "--session", "--nofork", "--print-address=1",
            stdout=asyncio.subprocess.PIPE,
        )
        self.addAsyncCleanup(self.stop_daemon)
        self.address = (await asyncio.wait_for(self.daemon.stdout.readline(), 3)).decode().strip()
        try:
            self.bluez = await self.open_bus()
        except OSError as exc:
            self.skipTest(f"isolated D-Bus socket unavailable: {exc}")
        await self.bluez.request_name(hid.BLUEZ)
        self.app_bus = await self.open_bus()
        self.remote = hid.Controller(hid.Settings("hci0", TV))
        self.remote.bus = self.app_bus
        self.remote.bluez_owner = self.bluez.unique_name
        self.remote.target_path = TV_PATH
        self.remote.registered = True
        self.app_bus.add_message_handler(self.remote.event)
        for path, interface in self.remote.profile.objects.items():
            self.app_bus.export(path, interface)
        self.addAsyncCleanup(self.remote.stop)

    async def open_bus(self):
        bus = await hid.ManagedBus(bus_address=self.address, negotiate_unix_fd=True).connect()

        async def close():
            if bus.connected:
                bus.disconnect()
            await bus.wait_for_disconnect()
            self.assertEqual(bus._sock.fileno(), -1)

        self.addAsyncCleanup(close)
        return bus

    async def stop_daemon(self):
        if self.daemon.returncode is None:
            self.daemon.terminate()
        await self.daemon.communicate()

    async def acquire(self, bus, path, link="LE"):
        return await bus.call(Message(
            destination=self.app_bus.unique_name,
            path=hogp.SERVICE + "/char_keyboard",
            interface=hogp.CHARACTERISTIC,
            member="AcquireNotify",
            signature="a{sv}",
            body=[{"device": Variant("o", path), "mtu": Variant("q", 64), "link": Variant("s", link)}],
        ))

    async def test_unix_fd_transfers_only_for_selected_peer_and_bluez_sender(self):
        stranger = await self.open_bus()
        for sender, path, link in [(stranger, TV_PATH, "LE"), (self.bluez, OTHER_PATH, "LE"),
                                   (self.bluez, TV_PATH, "BR/EDR")]:
            reply = await self.acquire(sender, path, link)
            self.assertEqual(reply.message_type, MessageType.ERROR)
            self.assertEqual(reply.unix_fds, [])

        reply = await self.acquire(self.bluez, TV_PATH)
        self.assertEqual(reply.message_type, MessageType.METHOD_RETURN)
        self.assertEqual(reply.body, [0, 64])
        self.assertEqual(len(reply.unix_fds), 1)
        with socket.socket(fileno=reply.unix_fds[0]) as receiver:
            with patch.object(self.remote, "find_tv", AsyncMock(
                return_value=hid.Television(TV_PATH, True, True, True, True),
            )):
                await self.remote.send_key("up")
            self.assertEqual(os.read(receiver.fileno(), 8), b'\x00\x00\x52' + bytes(5))
            self.assertEqual(os.read(receiver.fileno(), 8), bytes(8))
        for _ in range(10):
            if not self.remote.profile.reports["keyboard"].ready:
                break
            await asyncio.sleep(0.01)
        self.assertFalse(self.remote.profile.reports["keyboard"].ready)
