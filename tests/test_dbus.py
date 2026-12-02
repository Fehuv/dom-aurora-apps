import asyncio
import os
import shutil
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from dbus_next import Message, MessageType, Variant

from aurora_bt_remote import hid, hogp
from aurora_bt_remote.test_lifecycle import OTHER_PATH, TV, TV_PATH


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

    async def test_confirmation_waits_for_ui_and_unblocks_on_release(self):
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock(),
        )
        self.remote.deadline = asyncio.get_running_loop().time() + 5
        self.remote.pairing_mode = "incoming"
        await self.remote.open_agent(TV_PATH)
        agent_path = self.remote.agent.path

        def call(bus, member, signature="", body=None):
            return bus.call(Message(destination=self.app_bus.unique_name, path=agent_path,
                                    interface=hid.BLUEZ + ".Agent1", member=member,
                                    signature=signature, body=body or []))

        stranger = await self.open_bus()
        for bus, peer in ((stranger, TV_PATH), (self.bluez, OTHER_PATH)):
            result = await call(bus, "RequestConfirmation", "ou", [peer, 42])
            self.assertEqual(result.message_type, MessageType.ERROR)
            self.assertIsNone(self.remote.confirmation_status())

        async def wait_for_prompt():
            async with asyncio.timeout(2):
                while not (prompt := self.remote.confirmation_status()):
                    await asyncio.sleep(0.01)
                return prompt

        async with self.remote.lock:
            pending = asyncio.create_task(call(self.bluez, "RequestConfirmation", "ou", [TV_PATH, 42]))
            prompt = await wait_for_prompt()
            self.assertFalse(pending.done())
            self.assertEqual(prompt["code"], "000042")
            await self.remote.action("confirm", {"id": prompt["id"], "accept": True})
            self.assertEqual((await asyncio.wait_for(pending, 2)).message_type, MessageType.METHOD_RETURN)

        pending = asyncio.create_task(call(self.bluez, "RequestConfirmation", "ou", [TV_PATH, 42]))
        await wait_for_prompt()
        await call(self.bluez, "Release")
        result = await asyncio.wait_for(pending, 2)
        self.assertEqual(result.error_name, hid.BLUEZ + ".Error.Canceled")
        self.assertIsNone(self.remote.confirmation_status())

    async def test_bus_disconnect_reclaims_fd_before_queued_reply_can_be_written(self):
        reply_pending = asyncio.get_running_loop().create_future()
        message = Message(
            destination=self.app_bus.unique_name, sender=self.bluez.unique_name, serial=1,
            path=hogp.SERVICE + "/char_keyboard", interface=hogp.CHARACTERISTIC,
            member="AcquireNotify", signature="a{sv}",
            body=[{"device": Variant("o", TV_PATH), "link": Variant("s", "LE")}],
        )
        with patch.object(self.app_bus, "send", return_value=reply_pending):
            self.assertTrue(self.remote.handle_bluez_method(message))
        receiver, = self.app_bus.pending_fds
        self.remote.reset_connection("bluez_lost")
        await self.app_bus.wait_for_disconnect()
        self.assertEqual(receiver.fileno(), -1)
        self.assertFalse(self.app_bus.pending_fds)
        self.assertFalse(self.remote.profile.reports["keyboard"].ready)
