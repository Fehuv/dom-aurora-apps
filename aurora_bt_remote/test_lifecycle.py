import asyncio
import errno
import hashlib
import json
import socket
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from dbus_next import DBusError, Message, MessageType, Variant

from aurora_bt_remote import diagnostics, hid, hogp


TV = "02:00:00:00:00:01"
TV_PATH = "/org/bluez/hci0/dev_02_00_00_00_00_01"
OTHER_PATH = "/org/bluez/hci0/dev_02_00_00_00_00_02"


def device(address=TV, connected=True, paired=True, bonded=True):
    return {
        hid.DEVICE: {
            "Address": Variant("s", address),
            "Connected": Variant("b", connected),
            "Paired": Variant("b", paired),
            "Bonded": Variant("b", bonded),
        }
    }


class RemoteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.remote = hid.Controller(hid.Settings("hci0", TV))
        self.remote.adapter = "/org/bluez/hci0"
        self.remote.manager = SimpleNamespace(
            call_get_managed_objects=AsyncMock(return_value={TV_PATH: device()})
        )
        self.remote.bus = Mock()
        self.remote.bluez_owner = ":1.2"
        self.remote.registered = True
        self.addCleanup(self.remote.profile.reset)

    async def test_home_assistant_name_matches_advertisement_and_device_information(self):
        for pairing in (True, False):
            advertisement = hid.Advertisement(self.remote, pairing, 120 if pairing else 0)
            self.assertEqual(advertisement.LocalName, "Home Assistant")
            self.assertEqual(advertisement.ServiceUUIDs, [hogp.uuid(0x1812)])
            self.assertEqual(advertisement.Discoverable, pairing)
        self.assertEqual(self.remote.profile.characteristics["model"].value, b"Home Assistant")

    async def test_selection_is_exact_and_adapter_scoped(self):
        self.remote.manager.call_get_managed_objects.return_value = {
            OTHER_PATH: device("02:00:00:00:00:02"),
            TV_PATH.replace("hci0", "hci1"): device(),
        }
        self.assertIsNone(await self.remote.find_tv())
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device()
        self.assertEqual((await self.remote.find_tv()).path, TV_PATH)

    async def test_targeted_reports_are_neutral_after_release(self):
        await self.remote.find_tv()
        report = self.remote.profile.reports["keyboard"]
        receiver = report.acquire(TV_PATH)
        self.addCleanup(receiver.close)
        with self.assertRaises(DBusError):
            report.acquire(OTHER_PATH)
        for key, usage in [("up", 0x52), ("down", 0x51), ("left", 0x50), ("right", 0x4F)]:
            await self.remote.send_key(key)
            self.assertEqual(receiver.recv(8), bytes([0, 0, usage, 0, 0, 0, 0, 0]))
            self.assertEqual(receiver.recv(8), bytes(8))

    async def test_boot_protocol_routes_keyboard_only(self):
        await self.remote.find_tv()
        self.remote.profile.protocol = 0
        boot = self.remote.profile.reports["boot"].acquire(TV_PATH)
        self.addCleanup(boot.close)
        report = self.remote.profile.reports["keyboard"].acquire(TV_PATH)
        self.addCleanup(report.close)
        await self.remote.send_key("ok")
        self.assertEqual(boot.recv(8)[2], 0x28)
        with self.assertRaises(BlockingIOError):
            report.recv(8)
        with self.assertRaisesRegex(RuntimeError, "Boot"):
            await self.remote.send_key("volume_up")

    async def test_commands_require_bond_and_active_channel(self):
        await self.remote.find_tv()
        with self.assertRaisesRegex(RuntimeError, "CCCD"):
            await self.remote.send_key("up")
        receiver = self.remote.profile.reports["keyboard"].acquire(TV_PATH)
        self.addCleanup(receiver.close)
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(bonded=False)
        with self.assertRaisesRegex(RuntimeError, "bond"):
            await self.remote.send_key("up")
        with self.assertRaises(BlockingIOError):
            receiver.recv(8, socket.MSG_DONTWAIT)

    async def test_power_disabled_by_default_keeps_existing_consumer_keys(self):
        await self.remote.find_tv()
        receiver = self.remote.profile.reports["consumer"].acquire(TV_PATH)
        self.addCleanup(receiver.close)
        status = await self.remote.remote_status()
        self.assertEqual(status, {"ok": True, "ready_keys": [
            "ok", "back", "home", "menu", "volume_up", "volume_down", "mute",
            "play_pause", "next", "previous",
        ]})
        with self.assertRaisesRegex(ValueError, "power"):
            await self.remote.send_key("power")
        with self.assertRaises(BlockingIOError):
            receiver.recv(2)

    async def test_power_writes_one_consumer_press_and_release(self):
        self.remote.settings = replace(self.remote.settings, power_enabled=True)
        await self.remote.find_tv()
        consumer = self.remote.profile.reports["consumer"].acquire(TV_PATH)
        self.addCleanup(consumer.close)
        keyboard = self.remote.profile.reports["keyboard"].acquire(TV_PATH)
        self.addCleanup(keyboard.close)
        self.assertIn("power", (await self.remote.remote_status())["ready_keys"])
        await self.remote.send_key("power")
        self.assertEqual(consumer.recv(2), bytes.fromhex("30 00"))
        self.assertEqual(consumer.recv(2), bytes.fromhex("00 00"))
        for receiver in (consumer, keyboard):
            with self.assertRaises(BlockingIOError):
                receiver.recv(8)
        for key in ("0x0030", "power_on", "power_off", "reset", "restart", 0x0030):
            with self.subTest(key=key), self.assertRaises(ValueError):
                await self.remote.send_key(key)

    async def test_power_requires_the_selected_bonded_tv_and_report_subscription(self):
        self.remote.settings = replace(self.remote.settings, power_enabled=True)
        await self.remote.find_tv()
        report = self.remote.profile.reports["consumer"]
        with self.assertRaises(DBusError):
            report.acquire(OTHER_PATH)
        with self.assertRaisesRegex(RuntimeError, "CCCD"):
            await self.remote.send_key("power")
        self.assertNotIn("power", (await self.remote.remote_status())["ready_keys"])
        objects = self.remote.manager.call_get_managed_objects.return_value
        objects[OTHER_PATH] = device("02:00:00:00:00:02")
        for unavailable, selected in (("unbonded", device(bonded=False)), ("unpaired", device(paired=False)),
                                      ("disconnected", device(connected=False)), ("missing", None)):
            objects[TV_PATH] = device()
            await self.remote.find_tv()
            with self.subTest(unavailable=unavailable), report.acquire(TV_PATH) as receiver:
                if selected is None:
                    del objects[TV_PATH]
                else:
                    objects[TV_PATH] = selected
                self.assertNotIn("power", (await self.remote.remote_status())["ready_keys"])
                with self.assertRaisesRegex(RuntimeError, "bond"):
                    await self.remote.send_key("power")
                if report.ready:
                    with self.assertRaises(BlockingIOError):
                        receiver.recv(2)
                else:
                    self.assertEqual(receiver.recv(2), b"")
                report.close()

    async def test_power_does_not_send_in_boot_mode_or_when_suspended(self):
        self.remote.settings = replace(self.remote.settings, power_enabled=True)
        await self.remote.find_tv()
        consumer = self.remote.profile.reports["consumer"].acquire(TV_PATH)
        self.addCleanup(consumer.close)
        boot = self.remote.profile.reports["boot"].acquire(TV_PATH)
        self.addCleanup(boot.close)
        self.remote.profile.protocol = 0
        status = await self.remote.remote_status()
        self.assertEqual(status["ready_keys"], ["up", "down", "left", "right", "ok"])
        with self.assertRaisesRegex(RuntimeError, "Boot"):
            await self.remote.send_key("power")
        self.remote.profile.protocol = 1
        self.remote.profile.suspended = True
        self.assertNotIn("power", (await self.remote.remote_status())["ready_keys"])
        with self.assertRaises(RuntimeError):
            await self.remote.send_key("power")
        for receiver in (consumer, boot):
            with self.assertRaises(BlockingIOError):
                receiver.recv(8)

    async def test_power_does_not_retry_after_press_when_release_fails(self):
        self.remote.settings = replace(self.remote.settings, power_enabled=True)
        await self.remote.find_tv()
        report = self.remote.profile.reports["consumer"]
        receiver = report.acquire(TV_PATH)
        self.addCleanup(receiver.close)
        channel_fd = report.channel.fileno()
        original_write = hogp.os.write
        frames = []

        def fail_release(fd, value):
            if fd == channel_fd:
                frames.append(value)
                if value == bytes(2):
                    raise OSError(errno.EPIPE, "simulated lost link")
            return original_write(fd, value)

        with patch.object(hogp.os, "write", side_effect=fail_release):
            with self.assertRaisesRegex(RuntimeError, "разорвано"):
                await self.remote.send_key("power")
        self.assertEqual(frames, [b"\x30\x00", b"\x00\x00"])
        self.assertEqual(receiver.recv(2), b"\x30\x00")
        self.assertEqual(receiver.recv(2), b"")
        self.assertNotIn("power", (await self.remote.remote_status())["ready_keys"])

    async def test_disconnect_closes_old_channel_and_resets_mode(self):
        await self.remote.find_tv()
        self.remote.profile.protocol = 0
        report = self.remote.profile.reports["boot"]
        receiver = report.acquire(TV_PATH)
        self.addCleanup(receiver.close)
        self.remote.event(
            Message(
                message_type=MessageType.SIGNAL,
                sender=":1.2",
                path=TV_PATH,
                interface=hid.PROPERTIES,
                member="PropertiesChanged",
                signature="sa{sv}as",
                body=[hid.DEVICE, {"Connected": Variant("b", False)}, []],
            )
        )
        self.assertEqual(receiver.recv(8), b"")
        self.assertFalse(report.ready)
        self.assertEqual(self.remote.profile.protocol, 1)

    async def test_hid_characteristic_rejects_foreign_writes(self):
        await self.remote.find_tv()
        protocol = self.remote.profile.characteristics["protocol"]
        with self.assertRaises(DBusError):
            protocol.write(b"\x00", {"device": Variant("o", OTHER_PATH)})
        protocol.write(b"\x00", {"device": Variant("o", TV_PATH)})
        self.assertEqual(self.remote.profile.protocol, 0)
        with self.assertRaises(DBusError):
            protocol.write(b"\x02", {"device": Variant("o", TV_PATH)})

    async def test_report_descriptors_and_encrypted_cccd(self):
        await self.remote.find_tv()
        for kind, report_id, size in [("keyboard", 1, 8), ("consumer", 2, 2)]:
            report = self.remote.profile.reports[kind]
            self.assertEqual(report.value, bytes(size))
            self.assertIn("encrypt-notify", report.Flags)
            self.assertEqual(
                self.remote.profile.references[kind].read({"device": Variant("o", TV_PATH)}),
                bytes((report_id, 1)),
            )
        self.assertIn(bytes((0x85, 0x01)), hogp.REPORT_MAP)
        self.assertIn(bytes((0x85, 0x02)), hogp.REPORT_MAP)
        self.assertEqual(hashlib.sha256(hogp.REPORT_MAP).hexdigest(),
                         "20757dfc4afbd3cc7aac815b6e9f296f9f97baea3c38095f051244b05dd89b60")
        self.assertEqual(self.remote.profile.references["leds"].value, bytes((1, 2)))

    async def test_incoming_pairing_requires_system_pairability_without_writes(self):
        self.remote.manager.call_get_managed_objects.return_value = {}
        self.remote.props = SimpleNamespace(call_get=AsyncMock(return_value=Variant("b", False)))
        self.remote.agent_manager = SimpleNamespace(call_register_agent=AsyncMock())
        self.remote.gatt = Mock()
        with patch.object(hid.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "не разрешил"):
                await self.remote.start_window(incoming=True)
        self.remote.agent_manager.call_register_agent.assert_awaited_once_with(hid.AGENT + "/1", "DisplayYesNo")
        self.assertIsNone(self.remote.bus)
        self.assertFalse(self.remote.incoming_agent_registered)

    async def test_incoming_agent_precedes_advertisement_and_is_released(self):
        self.remote.manager.call_get_managed_objects.return_value = {}
        self.remote.props = SimpleNamespace(call_get=AsyncMock(return_value=Variant("b", True)))
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock(),
        )
        async def advertise(*args):
            self.assertTrue(self.remote.incoming_agent_registered)
            self.assertGreater(self.remote.pair_seconds, 0)
        self.remote.adv = SimpleNamespace(
            call_register_advertisement=AsyncMock(side_effect=advertise),
            call_unregister_advertisement=AsyncMock(),
        )
        await self.remote.start_window(incoming=True)
        self.assertEqual(self.remote.pairing_mode, "incoming")
        agent = self.remote.agent
        self.remote.observe(TV_PATH, device(connected=False, paired=False, bonded=False)[hid.DEVICE])
        agent.verify(TV_PATH)
        with self.assertRaises(DBusError):
            agent.verify(OTHER_PATH)
        await self.remote.action("cancel", {})
        self.remote.agent_manager.call_unregister_agent.assert_awaited_once_with(agent.path)
        self.assertFalse(self.remote.incoming_agent_registered)

    async def test_existing_bond_reconnects_with_no_pairable_window(self):
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        self.remote.adv = SimpleNamespace(call_register_advertisement=AsyncMock())
        await self.remote.reconnect()
        self.assertEqual(self.remote.advertising, "reconnect")
        advertisement = self.remote.bus.export.call_args.args[1]
        self.assertFalse(advertisement.Discoverable)
        self.assertGreater(advertisement.Timeout, 0)
        self.assertLessEqual(advertisement.Timeout, hid.PAIR_SECONDS)

    async def test_pair_only_uses_selected_device_and_scoped_agent(self):
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(paired=False, bonded=False)
        self.remote.advertising = "pair"
        self.remote.pairing_mode = "outgoing"
        self.remote.deadline = asyncio.get_running_loop().time() + 5
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock()
        )
        self.remote.device_proxy = AsyncMock(return_value=SimpleNamespace(
            call_pair=AsyncMock()
        ))
        await self.remote.pair_selected()
        self.remote.device_proxy.assert_awaited_once_with(TV_PATH)
        self.remote.agent_manager.call_register_agent.assert_awaited_once()
        await self.remote.pair_task
        self.remote.agent_manager.call_unregister_agent.assert_not_awaited()
        await self.remote.action("cancel", {})
        self.remote.agent_manager.call_unregister_agent.assert_awaited_once()

    async def test_report_protocol_preserves_existing_consumer_usages(self):
        await self.remote.find_tv()
        receiver = self.remote.profile.reports["consumer"].acquire(TV_PATH)
        self.addCleanup(receiver.close)
        for key, value in [
            ("ok", 0x41), ("back", 0x224), ("home", 0x223), ("menu", 0x40),
            ("volume_up", 0xE9), ("volume_down", 0xEA), ("mute", 0xE2),
            ("play_pause", 0xCD), ("next", 0xB5), ("previous", 0xB6),
        ]:
            await self.remote.send_key(key)
            self.assertEqual(receiver.recv(2), value.to_bytes(2, "little"))
            self.assertEqual(receiver.recv(2), bytes(2))

    async def test_reconnect_keeps_gatt_until_explicit_refresh(self):
        await self.remote.find_tv()
        self.remote.adv = SimpleNamespace(
            call_register_advertisement=AsyncMock(), call_unregister_advertisement=AsyncMock(),
        )
        self.remote.gatt = SimpleNamespace(
            call_register_application=AsyncMock(), call_unregister_application=AsyncMock(),
        )
        await self.remote.reconnect()
        await self.remote.maintain()
        self.remote.gatt.call_unregister_application.assert_not_called()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        await self.remote.maintain()
        self.remote.gatt.call_unregister_application.assert_not_called()
        self.assertTrue(self.remote.refresh_pending)
        self.assertEqual(self.remote.advertising, "reconnect")
        await self.remote.reconnect(refresh=True)
        self.remote.adv.call_unregister_advertisement.assert_awaited_once()
        self.remote.gatt.call_unregister_application.assert_awaited_once_with(hogp.ROOT)
        self.remote.gatt.call_register_application.assert_awaited_once_with(hogp.ROOT, {})
        self.assertFalse(self.remote.refresh_pending)
        self.assertEqual(self.remote.advertising, "reconnect")

    async def test_visible_bonded_recovery_keeps_agent_until_timeout(self):
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        self.remote.adv = SimpleNamespace(
            call_register_advertisement=AsyncMock(), call_unregister_advertisement=AsyncMock(),
        )
        self.remote.props = SimpleNamespace(call_get=AsyncMock(return_value=Variant("b", True)))
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock(),
        )
        self.remote.gatt = Mock()
        await self.remote.reconnect(visible=True)
        self.assertEqual(self.remote.advertising, "recover")
        self.assertGreater(self.remote.pair_seconds, 0)
        self.assertEqual(self.remote.pairing_mode, "recovery")
        self.assertTrue(self.remote.advertisement.Discoverable)
        self.remote.agent_manager.call_register_agent.assert_awaited_once_with(hid.AGENT + "/1", "DisplayYesNo")
        await self.remote.maintain()
        self.assertEqual(self.remote.advertising, "recover")
        self.assertTrue(self.remote.incoming_agent_registered)
        self.remote.deadline = asyncio.get_running_loop().time() - 1
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertising)
        self.assertIsNone(self.remote.advertisement)
        self.remote.agent_manager.call_unregister_agent.assert_awaited_once_with(hid.AGENT + "/1")
        self.assertFalse(self.remote.incoming_agent_registered)
        self.remote.gatt.assert_not_called()

    async def test_recovery_preserves_connected_tv_after_advertisement_release(self):
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        self.remote.adv = SimpleNamespace(
            call_register_advertisement=AsyncMock(), call_unregister_advertisement=AsyncMock(),
        )
        self.remote.props = SimpleNamespace(call_get=AsyncMock(return_value=Variant("b", True)))
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock(),
        )
        await self.remote.reconnect(visible=True)
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=True)
        self.remote.advertisement.Release()
        await self.remote.find_tv()
        self.remote.profile.references["keyboard"].read(
            {"device": Variant("o", TV_PATH), "link": Variant("s", "LE")},
        )
        await self.remote.maintain()
        self.assertTrue(self.remote.incoming_agent_registered)
        self.remote.deadline = asyncio.get_running_loop().time() - 1
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertising)
        self.assertFalse(self.remote.incoming_agent_registered)
        await self.remote.maintain()
        self.remote.adv.call_register_advertisement.assert_awaited_once()

    async def test_window_expires_without_sending_pair_or_changing_adapter_properties(self):
        self.remote.adv = SimpleNamespace(call_unregister_advertisement=AsyncMock())
        self.remote.advertising = "pair"
        self.remote.advertisement = hid.Advertisement(self.remote, True, 1)
        path = self.remote.advertisement.path
        self.remote.pairing_mode = "outgoing"
        self.remote.deadline = asyncio.get_running_loop().time() - 1
        self.remote.manager.call_get_managed_objects.return_value = {}
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertising)
        self.assertIsNone(self.remote.pairing_mode)
        self.remote.adv.call_unregister_advertisement.assert_awaited_once_with(path)

    async def test_pair_timeout_cancels_only_selected_request_and_cleans_agent(self):
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(paired=False, bonded=False)
        self.remote.advertising = "pair"
        self.remote.pairing_mode = "outgoing"
        self.remote.deadline = asyncio.get_running_loop().time() + 5
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock(),
        )
        proxy = SimpleNamespace(
            call_pair=AsyncMock(side_effect=TimeoutError), call_cancel_pairing=AsyncMock(),
        )
        self.remote.device_proxy = AsyncMock(return_value=proxy)
        await self.remote.pair_selected()
        path = self.remote.agent.path
        await self.remote.pair_task
        await self.remote.maintain()
        self.assertEqual(self.remote.window_result, "pair_timed_out")
        self.remote.device_proxy.assert_awaited_once_with(TV_PATH)
        proxy.call_cancel_pairing.assert_awaited_once()
        self.remote.agent_manager.call_unregister_agent.assert_awaited_once_with(path)
        self.remote.bus.unexport.assert_called_once_with(path)

    async def test_outgoing_window_starts_and_releases_own_discovery(self):
        self.remote.manager.call_get_managed_objects.return_value = {}
        self.remote.adv = SimpleNamespace(
            call_register_advertisement=AsyncMock(), call_unregister_advertisement=AsyncMock(),
        )
        self.remote.adapter_api = SimpleNamespace(
            call_set_discovery_filter=AsyncMock(), call_start_discovery=AsyncMock(),
            call_stop_discovery=AsyncMock(),
        )
        await self.remote.start_window()
        self.assertTrue(self.remote.discovery_owned)
        self.remote.adapter_api.call_start_discovery.assert_awaited_once()
        args = self.remote.adapter_api.call_set_discovery_filter.await_args.args[0]
        self.assertEqual(args["Pattern"].value, TV)
        self.assertEqual(args["Transport"].value, "le")
        await self.remote.action("cancel", {})
        self.assertFalse(self.remote.discovery_owned)
        self.remote.adapter_api.call_stop_discovery.assert_awaited_once()
        self.remote.adapter_api.call_set_discovery_filter.assert_awaited_with({})
        await self.remote.stop_discovery()
        self.remote.adapter_api.call_stop_discovery.assert_awaited_once()

    def setup_incoming(self):
        self.remote.adv = SimpleNamespace(
            call_register_advertisement=AsyncMock(), call_unregister_advertisement=AsyncMock(),
        )
        self.remote.props = SimpleNamespace(call_get=AsyncMock(return_value=Variant("b", True)))
        self.remote.agent_manager = SimpleNamespace(
            call_register_agent=AsyncMock(), call_unregister_agent=AsyncMock(),
        )

    async def test_confirmation_accept_and_decline_are_explicit_and_single_use(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value = {}
        await self.remote.start_window(incoming=True)
        agent = self.remote.agent
        self.remote.observe(TV_PATH, device(connected=False, paired=False, bonded=False)[hid.DEVICE])
        for accept, outcome in ((True, "accepted"), (False, "declined")):
            reply = agent.begin_confirmation(TV_PATH, 37)
            prompt = self.remote.confirmation_status()
            self.assertEqual(prompt["code"], "000037")
            self.assertFalse(reply.done())
            with self.assertRaises(RuntimeError):
                await self.remote.action("confirm", {"id": "stale", "accept": True})
            async with self.remote.lock:
                await self.remote.action("confirm", {"id": prompt["id"], "accept": accept})
            self.assertEqual(await reply, outcome)
            self.assertIsNone(self.remote.confirmation_status())
            with self.assertRaises(RuntimeError):
                await self.remote.action("confirm", {"id": prompt["id"], "accept": True})
        self.assertNotIn("000037", json.dumps(list(self.remote.history)))

    async def test_confirmation_rejects_foreign_peer_and_overlapping_request(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value = {}
        await self.remote.start_window(incoming=True)
        agent = self.remote.agent
        with self.assertRaises(DBusError):
            agent.begin_confirmation(OTHER_PATH, 123456)
        self.assertIsNone(self.remote.confirmation_status())
        with self.assertRaises(DBusError):
            agent.begin_confirmation(TV_PATH, 123456)
        self.remote.observe(TV_PATH, device(connected=False, paired=False, bonded=False)[hid.DEVICE])
        reply = agent.begin_confirmation(TV_PATH, 123456)
        with self.assertRaises(DBusError):
            agent.begin_confirmation(TV_PATH, 654321)
        self.assertFalse(reply.done())
        agent.Cancel()
        self.assertEqual(await reply, "bluez_cancelled")

    async def test_newer_device_signal_does_not_lose_fd_to_stale_snapshot(self):
        await self.remote.find_tv()
        report = self.remote.profile.reports["keyboard"]

        async def stale_snapshot():
            self.remote.observe(TV_PATH, {"Connected": Variant("b", True)})
            self.addCleanup(report.acquire(TV_PATH).close)
            self.remote.manager.call_get_managed_objects.side_effect = None
            return {TV_PATH: device(connected=False)}

        self.remote.manager.call_get_managed_objects.side_effect = stale_snapshot
        result = await self.remote.find_tv()
        self.assertTrue(result.connected)
        self.assertTrue(report.ready)

    async def test_visible_advertisement_is_withdrawn_before_agent_unregister(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.reconnect(visible=True)

        async def withdraw(path):
            self.assertIsNotNone(self.remote.agent)
            self.assertEqual(self.remote.pair_seconds, 0)

        self.remote.adv.call_unregister_advertisement.side_effect = withdraw
        await self.remote.action("cancel", {})
        self.remote.adv.call_unregister_advertisement.assert_awaited_once()
        self.remote.agent_manager.call_unregister_agent.assert_awaited_once()

    async def test_address_change_revokes_pending_and_cannot_reuse_peer_path(self):
        self.setup_incoming()
        await self.remote.reconnect(visible=True)
        agent = self.remote.agent
        reply = agent.begin_confirmation(TV_PATH, 123456)
        self.remote.observe(TV_PATH, {"Address": Variant("s", "02:00:00:00:00:02")})
        self.assertEqual(await reply, "peer_changed")
        self.assertIsNone(self.remote.confirmation_status())
        with self.assertRaises(DBusError):
            agent.begin_confirmation(TV_PATH, 123456)
        self.remote.observe(TV_PATH, {"Address": Variant("s", TV)})
        with self.assertRaises(DBusError):
            agent.begin_confirmation(TV_PATH, 123456)
        await self.remote.maintain()
        self.assertIsNone(self.remote.agent)

    async def test_confirmation_times_out_and_late_ui_request_fails(self):
        self.setup_incoming()
        await self.remote.reconnect(visible=True)
        with patch.object(hid, "CONFIRM_SECONDS", 0.01):
            reply = self.remote.agent.begin_confirmation(TV_PATH, 123456)
        prompt = self.remote.confirmation_status()
        self.assertEqual(await asyncio.wait_for(reply, 1), "timed_out")
        with self.assertRaises(RuntimeError):
            await self.remote.action("confirm", {"id": prompt["id"], "accept": True})

    async def test_gatt_registration_ack_cannot_restore_state_after_bluez_loss(self):
        self.remote.registered = False

        async def obsolete_ack(*args):
            self.remote.reset_connection("bluez_lost")

        self.remote.gatt = SimpleNamespace(call_register_application=AsyncMock(side_effect=obsolete_ack))
        with self.assertRaises(RuntimeError):
            await self.remote.register()
        self.assertIsNone(self.remote.bus)
        self.assertFalse(self.remote.registered)

    async def test_window_end_rejects_pending_confirmation(self):
        self.setup_incoming()
        await self.remote.reconnect(visible=True)
        reply = self.remote.agent.begin_confirmation(TV_PATH, 123456)
        self.remote.deadline = 0
        self.remote.manager.call_get_managed_objects.reset_mock()
        await self.remote.maintain()
        self.remote.manager.call_get_managed_objects.assert_not_awaited()
        self.assertEqual(await reply, "window_expired")
        self.assertIsNone(self.remote.agent)

    async def test_bluez_owner_change_discards_confirmation_and_channels(self):
        self.setup_incoming()
        await self.remote.reconnect(visible=True)
        reply = self.remote.agent.begin_confirmation(TV_PATH, 123456)
        receiver = self.remote.profile.reports["keyboard"].acquire(TV_PATH)
        self.addCleanup(receiver.close)
        self.remote.event(Message(
            message_type=MessageType.SIGNAL, sender=hid.DBUS,
            path="/org/freedesktop/DBus", interface=hid.DBUS, member="NameOwnerChanged",
            signature="sss", body=[hid.BLUEZ, ":1.2", ":1.3"],
        ))
        self.assertEqual(await reply, "bluez_lost")
        self.assertEqual(receiver.recv(8), b"")
        self.assertIsNone(self.remote.bus)

    async def test_release_from_old_advertisement_cannot_clear_new_one(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.reconnect()
        old = self.remote.advertisement
        await self.remote.reconnect(visible=True)
        old.Release()
        self.assertIsNot(old, self.remote.advertisement)
        self.assertEqual(self.remote.advertising, "recover")

    async def test_new_bond_keeps_agent_until_hid_subscriptions(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value = {}
        await self.remote.start_window(incoming=True)
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device()
        await self.remote.maintain()
        self.assertTrue(self.remote.incoming_agent_registered)
        for name in ("keyboard", "consumer"):
            self.addCleanup(self.remote.profile.reports[name].acquire(TV_PATH).close)
        await self.remote.maintain()
        self.assertFalse(self.remote.incoming_agent_registered)
        self.assertIsNone(self.remote.advertising)

    async def test_agent_release_cancels_pending_and_leaves_hid_registered(self):
        self.setup_incoming()
        await self.remote.reconnect(visible=True)
        reply = self.remote.agent.begin_confirmation(TV_PATH, 123456)
        self.remote.agent.Release()
        self.assertEqual(await reply, "agent_released")
        await self.remote.maintain()
        self.assertFalse(self.remote.incoming_agent_registered)
        self.assertTrue(self.remote.registered)
        self.remote.agent_manager.call_unregister_agent.assert_not_awaited()

    async def test_manual_reconnect_expires_without_replacing_advertisement(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.reconnect()
        self.remote.reconnect_deadline = 0
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertising)
        self.remote.adv.call_register_advertisement.assert_awaited_once()

    async def test_loss_of_last_le_fd_arms_bounded_reconnect_even_with_other_bearer(self):
        self.setup_incoming()
        await self.remote.find_tv()
        report = self.remote.profile.reports["keyboard"]
        receiver = report.acquire(TV_PATH)
        self.addCleanup(receiver.close)
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertisement)
        report.close()
        await self.remote.maintain()
        self.assertEqual(self.remote.advertising, "reconnect")
        self.assertFalse(self.remote.advertisement.Discoverable)
        self.assertGreater(self.remote.advertisement.Timeout, 0)
        self.assertEqual((await self.remote.status())["ready_keys"], [])
        self.remote.reconnect_deadline = 0
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertisement)

    async def test_connected_and_encrypted_without_fresh_subscription_never_enable_keys(self):
        self.setup_incoming()
        result = await self.remote.status()
        self.assertEqual(result["phase"], "link_unverified")
        report_ref = self.remote.profile.references["keyboard"]
        report_ref.read({"device": Variant("o", TV_PATH), "link": Variant("s", "BR/EDR")})
        self.assertEqual((await self.remote.status())["phase"], "link_unverified")
        report_ref.read({"device": Variant("o", TV_PATH), "link": Variant("s", "LE")})
        result = await self.remote.status()
        self.assertEqual(result["phase"], "encrypted")
        self.assertEqual(result["ready_keys"], [])

    async def test_only_one_concurrent_new_window_is_armed(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value = {}
        results = await asyncio.gather(self.remote.action("connect", {}), self.remote.action("connect", {}),
                                       return_exceptions=True)
        self.assertEqual(results[0], {"ok": True})
        self.assertIsInstance(results[1], RuntimeError)
        self.remote.agent_manager.call_register_agent.assert_awaited_once()
        self.remote.adv.call_register_advertisement.assert_awaited_once()

    async def test_status_does_not_include_address_or_other_devices(self):
        self.remote.props = SimpleNamespace(call_get=AsyncMock(return_value=Variant("b", False)))
        result = await self.remote.status()
        self.assertTrue(result["tv"]["bonded"])
        self.assertNotIn(TV, json.dumps(result))
        self.assertNotIn(TV_PATH, json.dumps(result))

    async def test_bond_recovery_rotates_one_instance_and_times_out_without_pairing(self):
        self.setup_incoming()
        self.remote.device_proxy = AsyncMock()
        self.remote.props.call_set = AsyncMock()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.action("recover_bond", {})
        result = await self.remote.status()
        self.assertEqual(result["bond_recovery"]["state"], "waiting")
        self.assertEqual(result["bond_recovery"]["attempts"], 1)
        self.assertEqual(result["passive_reconnect"]["mode"], "off")
        advertisement = self.remote.advertisement
        self.assertFalse(advertisement.Discoverable)
        self.assertGreater(advertisement.Timeout, 0)
        self.assertLessEqual(advertisement.Timeout, hid.BOND_RECOVERY_SECONDS)
        await self.remote.maintain()
        self.remote.recovery.deadline = 0
        await self.remote.maintain()
        self.assertIsNone(self.remote.advertisement)
        self.assertEqual((await self.remote.status())["bond_recovery"]["reason"], "no_link")
        self.assertEqual((await self.remote.status())["bond_recovery"]["state"], "timed_out")
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        self.remote.adv.call_unregister_advertisement.assert_awaited_once_with(advertisement.path)
        self.remote.device_proxy.assert_not_called()
        self.remote.agent_manager.call_register_agent.assert_not_awaited()
        self.remote.props.call_set.assert_not_called()

    async def test_bond_recovery_requires_encrypted_le_and_both_report_channels(self):
        self.setup_incoming()
        await self.remote.action("recover_bond", {})
        await self.remote.maintain()
        self.assertEqual((await self.remote.status())["bond_recovery"]["reason"], "link_unverified")
        self.remote.adv.call_register_advertisement.assert_not_awaited()
        self.addCleanup(self.remote.profile.reports["keyboard"].acquire(TV_PATH).close)
        await self.remote.maintain()
        status = await self.remote.status()
        self.assertEqual(status["phase"], "partial_hid")
        self.assertEqual(status["bond_recovery"]["state"], "waiting")
        self.assertEqual(status["ready_keys"], ["up", "down", "left", "right"])
        self.addCleanup(self.remote.profile.reports["consumer"].acquire(TV_PATH).close)
        await self.remote.maintain()
        status = await self.remote.status()
        self.assertEqual((status["phase"], status["bond_recovery"]["state"]), ("ready", "ready"))
        self.assertEqual(len(status["ready_keys"]), 14)

    async def test_bond_recovery_does_not_accept_another_or_unbonded_peer(self):
        self.setup_incoming()
        objects = self.remote.manager.call_get_managed_objects.return_value
        objects[TV_PATH] = device(connected=False, bonded=False)
        objects[OTHER_PATH] = device("02:00:00:00:00:02", connected=False)
        with self.assertRaisesRegex(RuntimeError, "сохранённая пара"):
            await self.remote.action("recover_bond", {})
        self.remote.adv.call_register_advertisement.assert_not_awaited()
        objects[TV_PATH] = device(connected=False)
        await self.remote.action("recover_bond", {})
        del objects[TV_PATH]
        await self.remote.maintain()
        self.assertEqual((await self.remote.status())["bond_recovery"]["reason"], "peer_changed")
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        self.remote.agent_manager.call_register_agent.assert_not_awaited()

    async def test_one_recovery_at_a_time_cancel_preserves_continuous_advertising(self):
        self.setup_incoming()
        self.remote.auto_reconnect = True
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        results = await asyncio.gather(self.remote.action("recover_bond", {}),
                                       self.remote.action("recover_bond", {}), return_exceptions=True)
        self.assertEqual(results[0], {"ok": True})
        self.assertIsInstance(results[1], RuntimeError)
        advertisement = self.remote.advertisement
        self.assertEqual(advertisement.Timeout, 0)
        await self.remote.action("cancel_recovery", {})
        await self.remote.maintain()
        result = await self.remote.status()
        self.assertEqual(result["bond_recovery"]["state"], "cancelled")
        self.assertEqual(result["bond_recovery"]["attempts"], 1)
        self.assertEqual(result["passive_reconnect"]["mode"], "continuous")
        self.assertIs(self.remote.advertisement, advertisement)
        self.assertEqual(self.remote.adv.call_register_advertisement.await_count, 2)
        await self.remote.action("stop", {})
        self.assertFalse(self.remote.reconnect_enabled)
        self.assertIsNone(self.remote.advertisement)

    async def test_recovery_cancel_and_bluez_loss_do_not_rearm_bounded_attempt(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.action("recover_bond", {})
        await self.remote.action("cancel_recovery", {})
        self.assertIsNone(self.remote.advertisement)
        self.assertEqual(self.remote.recovery.state, "cancelled")
        await self.remote.action("recover_bond", {})
        self.remote.reset_connection("bluez_lost")
        self.assertEqual(self.remote.recovery.state, "failed")
        self.assertEqual(self.remote.recovery.reason, "bluez_lost")
        self.assertFalse(self.remote.reconnect_enabled)
        self.assertIsNone(self.remote.advertisement)

    async def test_recovery_rechecks_the_peer_after_its_old_advertisement_is_removed(self):
        self.setup_incoming()
        objects = self.remote.manager.call_get_managed_objects.return_value
        objects[TV_PATH] = device(connected=False)
        await self.remote.reconnect()
        self.remote.adv.call_unregister_advertisement.side_effect = lambda _: objects.update({TV_PATH: device()})
        await self.remote.action("recover_bond", {})
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        self.assertIsNone(self.remote.advertisement)
        self.assertEqual((await self.remote.status())["bond_recovery"]["reason"], "link_unverified")

    async def test_recovery_distinguishes_a_classic_link_from_the_le_bond(self):
        self.setup_incoming()
        target = device()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = target
        le = target[hid.LE_BEARER] = {key: Variant("b", False) for key in ("Connected", "Paired", "Bonded")}
        with self.assertRaisesRegex(RuntimeError, "сохранённая пара"):
            await self.remote.action("recover_bond", {})
        le.update({"Paired": Variant("b", True), "Bonded": Variant("b", True)})
        await self.remote.action("recover_bond", {})
        await self.remote.maintain()
        result = await self.remote.status()
        self.assertTrue(result["tv"]["connected"])
        self.assertFalse(result["tv"]["le_connected"])
        self.assertEqual(result["bond_recovery"]["reason"], "waiting_for_host")
        self.assertEqual(result["ready_keys"], [])
        self.remote.adv.call_register_advertisement.assert_not_awaited()

    async def test_le_disconnect_signal_invalidates_fds_with_classic_still_connected(self):
        self.setup_incoming()
        await self.remote.find_tv()
        self.addCleanup(self.remote.profile.reports["keyboard"].acquire(TV_PATH).close)
        self.addCleanup(self.remote.profile.reports["consumer"].acquire(TV_PATH).close)
        revision = self.remote.peer_revision
        self.remote.event(Message(
            message_type=MessageType.SIGNAL, sender=self.remote.bluez_owner,
            path=TV_PATH, interface=hid.PROPERTIES, member="PropertiesChanged", signature="sa{sv}as",
            body=[hid.LE_BEARER, {"Connected": Variant("b", False)}, []],
        ))
        self.assertGreater(self.remote.peer_revision, revision)
        self.assertTrue(self.remote.tv_connected)
        self.assertFalse(self.remote.profile.encrypted_le)
        self.assertFalse(self.remote.profile.reports["keyboard"].ready)
        self.assertEqual((await self.remote.status())["ready_keys"], [])

    async def test_recovery_setup_timeout_is_bounded_and_does_not_open_pairing(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        pending = asyncio.Event()

        async def hang(*args):
            await pending.wait()

        self.remote.adv.call_register_advertisement.side_effect = hang
        with patch.object(hid, "BOND_RECOVERY_SETUP_SECONDS", 0.02), self.assertRaises(TimeoutError):
            await self.remote.action("recover_bond", {})
        self.assertEqual(self.remote.recovery.state, "failed")
        self.assertFalse(self.remote.reconnect_enabled)
        self.assertIsNone(self.remote.advertisement)
        self.assertIsNone(self.remote.agent)
        self.remote.adv.call_register_advertisement.assert_awaited_once()

    async def test_disconnect_during_observation_without_an_ad_keeps_continuous_reconnect(self):
        self.setup_incoming()
        self.remote.auto_reconnect = True
        await self.remote.action("recover_bond", {})
        self.remote.adv.call_register_advertisement.assert_not_awaited()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        self.assertEqual(self.remote.recovery.reason, "link_lost")
        self.assertEqual(self.remote.advertising, "reconnect")
        self.assertTrue(self.remote.auto_reconnect)
        self.remote.adv.call_register_advertisement.assert_awaited_once()

    async def test_recovery_does_not_accept_a_snapshot_returned_after_deadline(self):
        self.setup_incoming()
        await self.remote.action("recover_bond", {})
        for name in ("keyboard", "consumer"):
            self.addCleanup(self.remote.profile.reports[name].acquire(TV_PATH).close)
        manager = self.remote.manager.call_get_managed_objects

        async def late_snapshot():
            self.remote.recovery.deadline = 0
            return manager.return_value

        manager.side_effect = late_snapshot
        await self.remote.maintain()
        self.assertEqual(self.remote.recovery.state, "timed_out")
        self.assertEqual(len(self.remote.ready_keys(await self.remote.find_tv())), 14)


    async def test_switch_on_recovers_working_profile_without_interrupting_it(self):
        self.setup_incoming()
        await self.remote.find_tv()
        for name in ("keyboard", "consumer"):
            self.addCleanup(self.remote.profile.reports[name].acquire(TV_PATH).close)
        self.remote.profile.encrypted_le = True
        self.remote.stop = AsyncMock()
        await self.remote.action("bluetooth", {"enabled": True})
        self.remote.stop.assert_not_awaited()
        self.assertTrue(self.remote.auto_reconnect)
        self.assertTrue(self.remote.bluetooth_enabled)

    async def test_switch_on_automatically_restarts_only_aurora_and_opens_visible_window(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        self.remote.stop = AsyncMock()
        self.remote.register = AsyncMock()
        await self.remote.action("bluetooth", {"enabled": True})
        self.remote.stop.assert_awaited_once()
        self.remote.register.assert_awaited_once()
        self.assertEqual(self.remote.pairing_mode, "recovery")
        self.assertTrue(self.remote.advertisement.Discoverable)
        self.assertTrue(self.remote.auto_reconnect)
        self.assertTrue(self.remote.simple_mode)
        self.assertEqual(self.remote.advertising, "recover")
        await self.remote.close_window("operator_cancelled")
        self.assertTrue(self.remote.auto_reconnect)

    async def test_switch_on_without_saved_pair_opens_normal_visible_pairing(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value = {}
        self.remote.stop = AsyncMock()
        self.remote.register = AsyncMock()
        await self.remote.action("bluetooth", {"enabled": True})
        self.assertEqual(self.remote.pairing_mode, "incoming")
        self.assertTrue(self.remote.advertisement.Discoverable)
        await self.remote.close_window("operator_cancelled")

    async def test_switch_on_temporarily_allows_pairing_and_restores_previous_policy(self):
        self.setup_incoming()
        policy = {"Pairable": Variant("b", False), "PairableTimeout": Variant("u", 0)}
        async def set_property(interface, name, value):
            self.assertEqual(interface, hid.ADAPTER)
            policy[name] = value
        self.remote.props.call_get = AsyncMock(side_effect=lambda _, name: policy[name])
        self.remote.props.call_set = AsyncMock(side_effect=set_property)
        await self.remote.prepare_pairable()
        self.assertTrue(policy["Pairable"].value)
        self.assertEqual(policy["PairableTimeout"].value, hid.PAIR_SECONDS)
        await self.remote.release_pairable()
        self.assertFalse(policy["Pairable"].value)
        self.assertEqual(policy["PairableTimeout"].value, 0)
        self.assertIsNone(self.remote.pairable_lease)
        self.assertEqual([call.args[1] for call in self.remote.props.call_set.await_args_list],
                         ["PairableTimeout", "Pairable", "Pairable", "PairableTimeout"])

    async def test_simple_mode_refreshes_gatt_once_after_actual_disconnect(self):
        self.setup_incoming()
        self.remote.gatt = SimpleNamespace(
            call_register_application=AsyncMock(), call_unregister_application=AsyncMock(),
        )
        self.remote.simple_mode = self.remote.auto_reconnect = True
        await self.remote.find_tv()
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        self.assertEqual(self.remote.advertising, "reconnect")
        self.assertFalse(self.remote.refresh_pending)
        self.remote.gatt.call_unregister_application.assert_awaited_once_with(hid.ROOT)
        await self.remote.maintain()
        self.remote.gatt.call_unregister_application.assert_awaited_once_with(hid.ROOT)
        self.assertTrue((await self.remote.find_tv()).saved_le_pair)

    async def test_automatic_reconnect_rearms_silently_lost_advertisement(self):
        self.setup_incoming()
        self.remote.simple_mode = self.remote.auto_reconnect = True
        objects = self.remote.manager.call_get_managed_objects.return_value
        objects[TV_PATH] = device(connected=False)
        objects[self.remote.adapter] = {
            hid.BLUEZ + ".LEAdvertisingManager1": {
                "SupportedInstances": Variant("y", 2),
                "ActiveInstances": Variant("y", 1),
            }
        }
        await self.remote.maintain()
        first = self.remote.advertisement
        self.assertIsNotNone(first)
        self.assertEqual(self.remote.advertising, "reconnect")
        self.assertEqual(first.Timeout, 0)
        self.assertFalse(first.Discoverable)
        self.assertEqual((first.MinInterval, first.MaxInterval), (20, 30))
        await self.remote.maintain()
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        objects[self.remote.adapter][hid.BLUEZ + ".LEAdvertisingManager1"]["ActiveInstances"] = Variant("y", 0)
        self.remote.auto_retry_not_before = 0
        self.remote.auto_rearm_at = asyncio.get_running_loop().time() + 100
        await self.remote.maintain()
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        await self.remote.maintain()
        self.assertIsNot(first, self.remote.advertisement)
        self.assertEqual(self.remote.adv.call_register_advertisement.await_count, 2)
        self.assertFalse(self.remote.advertisement.Discoverable)
        self.remote.props.call_get.assert_not_awaited()
        self.remote.agent_manager.call_register_agent.assert_not_awaited()
        self.assertTrue((await self.remote.find_tv()).saved_le_pair)

    async def test_automatic_reconnect_rearms_with_backoff_without_rebuilding_gatt(self):
        self.setup_incoming()
        self.remote.fast_reconnect_rejected = True
        self.remote.gatt = SimpleNamespace(
            call_register_application=AsyncMock(), call_unregister_application=AsyncMock(),
        )
        self.remote.simple_mode = self.remote.auto_reconnect = True
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        for attempt in range(1, 5):
            self.remote.auto_retry_not_before = 0
            self.remote.auto_rearm_at = asyncio.get_running_loop().time() - 1
            await self.remote.maintain()
            self.assertEqual(self.remote.adv.call_register_advertisement.await_count, attempt + 1)
            await self.remote.maintain()
            self.assertEqual(self.remote.adv.call_register_advertisement.await_count, attempt + 1)
        self.assertEqual(self.remote.auto_rearm_step, len(hid.AUTO_REARM_DELAYS) - 1)
        self.remote.gatt.call_unregister_application.assert_not_awaited()
        self.remote.agent_manager.call_register_agent.assert_not_awaited()

    async def test_fast_reconnect_advertising_has_no_periodic_gap_or_pairing(self):
        self.setup_incoming()
        self.remote.simple_mode = self.remote.auto_reconnect = True
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        first = self.remote.advertisement
        self.assertIsInstance(first, hid.FastReconnectAdvertisement)
        self.assertEqual((first.MinInterval, first.MaxInterval, first.Timeout), (20, 30, 0))
        self.assertEqual(first.LocalName, "Home Assistant")
        self.assertFalse(first.Discoverable)
        self.remote.auto_retry_not_before = 0
        self.remote.auto_rearm_at = asyncio.get_running_loop().time() - 500
        await self.remote.maintain()
        self.assertIs(self.remote.advertisement, first)
        self.remote.adv.call_unregister_advertisement.assert_not_awaited()
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        self.remote.agent_manager.call_register_agent.assert_not_awaited()
        self.remote.props.call_get.assert_not_awaited()

    async def test_fast_registration_refusal_falls_back_without_rebuilding_or_forgetting(self):
        self.setup_incoming()
        self.remote.gatt = SimpleNamespace(
            call_register_application=AsyncMock(), call_unregister_application=AsyncMock(),
        )
        self.remote.simple_mode = self.remote.auto_reconnect = True
        self.remote.manager.call_get_managed_objects.return_value[TV_PATH] = device(connected=False)
        self.remote.adv.call_register_advertisement.side_effect = [
            DBusError(hid.BLUEZ + ".Error.NotSupported", "unsupported interval"), None,
        ]
        await self.remote.maintain()
        self.assertTrue(self.remote.fast_reconnect_rejected)
        self.assertTrue(self.remote.registered)
        self.assertTrue((await self.remote.find_tv()).saved_le_pair)
        self.assertEqual(self.remote.adv.call_register_advertisement.await_count, 2)
        self.assertNotIsInstance(self.remote.advertisement, hid.FastReconnectAdvertisement)
        self.assertEqual(self.remote.advertisement.Timeout, 0)
        self.assertFalse(self.remote.advertisement.Discoverable)
        self.remote.gatt.call_unregister_application.assert_not_awaited()
        self.remote.agent_manager.call_register_agent.assert_not_awaited()

    async def test_fast_reconnect_refusal_rechecks_for_host_connection_before_fallback(self):
        self.setup_incoming()
        self.remote.simple_mode = self.remote.auto_reconnect = True
        objects = self.remote.manager.call_get_managed_objects.return_value
        objects[TV_PATH] = device(connected=False)
        async def host_connects_then_rejects(*args):
            objects[TV_PATH] = device()
            raise DBusError(hid.BLUEZ + ".Error.NotSupported", "unsupported interval")
        self.remote.adv.call_register_advertisement.side_effect = host_connects_then_rejects
        await self.remote.maintain()
        self.assertTrue(self.remote.fast_reconnect_rejected)
        self.assertTrue((await self.remote.find_tv()).connected)
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        self.assertTrue(self.remote.registered)

    async def test_automatic_reconnect_stale_le_channels_with_classic_link(self):
        self.setup_incoming()
        self.remote.gatt = SimpleNamespace(
            call_register_application=AsyncMock(), call_unregister_application=AsyncMock(),
        )
        self.remote.simple_mode = self.remote.auto_reconnect = True
        await self.remote.find_tv()
        for name in ("keyboard", "consumer"):
            self.addCleanup(self.remote.profile.reports[name].acquire(TV_PATH).close)
        obj = self.remote.manager.call_get_managed_objects.return_value[TV_PATH]
        obj[hid.LE_BEARER] = {"Connected": Variant("b", False),
                              "Paired": Variant("b", True), "Bonded": Variant("b", True)}
        await self.remote.maintain()
        self.assertFalse(self.remote.profile.encrypted_le)
        self.assertEqual(self.remote.ready_keys(await self.remote.find_tv()), [])
        self.assertEqual(self.remote.advertising, "reconnect")
        self.remote.gatt.call_unregister_application.assert_not_awaited()

    async def test_automatic_reconnect_two_sleep_wake_cycles_keep_bond(self):
        self.setup_incoming()
        self.remote.gatt = SimpleNamespace(
            call_register_application=AsyncMock(), call_unregister_application=AsyncMock(),
        )
        self.remote.simple_mode = self.remote.auto_reconnect = True
        objects = self.remote.manager.call_get_managed_objects.return_value
        for cycle in range(1, 3):
            objects[TV_PATH] = device()
            await self.remote.find_tv()
            for name in ("keyboard", "consumer"):
                self.addCleanup(self.remote.profile.reports[name].acquire(TV_PATH).close)
            await self.remote.maintain()
            self.assertEqual(len(self.remote.ready_keys(await self.remote.find_tv())), 14)
            self.assertEqual(self.remote.auto_rearm_at, 0)
            objects[TV_PATH] = device(connected=False)
            await self.remote.maintain()
            self.assertEqual(self.remote.ready_keys(await self.remote.find_tv()), [])
            self.assertEqual(self.remote.advertising, "reconnect")
            self.assertEqual(self.remote.gatt.call_unregister_application.await_count, cycle)
            await self.remote.maintain()
            self.assertEqual(self.remote.gatt.call_unregister_application.await_count, cycle)
            self.assertTrue((await self.remote.find_tv()).saved_le_pair)
        objects[TV_PATH] = device()
        await self.remote.find_tv()
        for name in ("keyboard", "consumer"):
            self.addCleanup(self.remote.profile.reports[name].acquire(TV_PATH).close)
        before = self.remote.adv.call_register_advertisement.await_count
        await self.remote.maintain()
        self.assertEqual(len(self.remote.ready_keys(await self.remote.find_tv())), 14)
        self.assertEqual(self.remote.adv.call_register_advertisement.await_count, before)
        self.remote.agent_manager.call_register_agent.assert_not_awaited()

    async def test_automatic_rearm_rechecks_peer_after_removing_old_advertisement(self):
        self.setup_incoming()
        self.remote.fast_reconnect_rejected = True
        self.remote.simple_mode = self.remote.auto_reconnect = True
        objects = self.remote.manager.call_get_managed_objects.return_value
        objects[TV_PATH] = device(connected=False)
        await self.remote.maintain()
        async def host_connects(*args):
            objects[TV_PATH] = device()
        self.remote.adv.call_unregister_advertisement.side_effect = host_connects
        self.remote.auto_retry_not_before = 0
        self.remote.auto_rearm_at = asyncio.get_running_loop().time() - 1
        await self.remote.maintain()
        self.remote.adv.call_register_advertisement.assert_awaited_once()
        self.assertTrue((await self.remote.find_tv()).connected)
        self.remote.agent_manager.call_register_agent.assert_not_awaited()

    async def test_expired_visible_window_restores_pairability_lease(self):
        self.setup_incoming()
        self.remote.manager.call_get_managed_objects.return_value = {}
        policy = {"Pairable": Variant("b", False), "PairableTimeout": Variant("u", 0)}
        self.remote.props.call_get = AsyncMock(side_effect=lambda _, name: policy[name])
        async def change(interface, name, value):
            policy[name] = value
        self.remote.props.call_set = AsyncMock(side_effect=change)
        await self.remote.prepare_pairable()
        await self.remote.start_window(incoming=True)
        self.remote.deadline = 0
        await self.remote.maintain()
        self.assertFalse(policy["Pairable"].value)
        self.assertEqual(policy["PairableTimeout"].value, 0)
        self.assertIsNone(self.remote.pairable_lease)
        self.assertIsNone(self.remote.advertisement)

    async def test_existing_pairability_policy_is_left_alone(self):
        self.setup_incoming()
        self.remote.props.call_set = AsyncMock()
        await self.remote.prepare_pairable()
        await self.remote.release_pairable()
        self.remote.props.call_set.assert_not_awaited()

    async def test_switch_off_does_not_forget_bond_and_clears_old_observation(self):
        self.setup_incoming()
        self.remote.auto_reconnect = True
        self.remote.window_result = "window_expired"
        await self.remote.action("bluetooth", {"enabled": False})
        self.assertFalse(self.remote.bluetooth_enabled)
        self.assertFalse(self.remote.auto_reconnect)
        self.assertIsNone(self.remote.window_result)
        self.assertIsNone(self.remote.recovery)
        self.assertTrue(self.remote.manager.call_get_managed_objects.return_value[TV_PATH][hid.DEVICE]["Bonded"].value)
        for data in ({}, {"enabled": 1}, {"enabled": True, "peer": OTHER_PATH}):
            with self.assertRaises(ValueError):
                await self.remote.action("bluetooth", data)


class SettingsTests(unittest.TestCase):
    def test_power_requires_explicit_boolean_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.assertFalse(hid.Settings.load(path).power_enabled)
            options = path / "options.json"
            for setting, enabled in (({}, False), ({"power_enabled": False}, False), ({"power_enabled": True}, True)):
                options.write_text(json.dumps(setting))
                self.assertIs(hid.Settings.load(path).power_enabled, enabled)
            for invalid in ("true", 1, None):
                options.write_text(json.dumps({"power_enabled": invalid}))
                with self.assertRaisesRegex(ValueError, "power_enabled"):
                    hid.Settings.load(path)

    def test_empty_config_never_arms_hid_or_trusts_legacy_target(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "target.json").write_text(json.dumps({"address": TV}))
            self.assertEqual(hid.Settings.load(path), hid.Settings())
            (path / "options.json").write_text(json.dumps({
                "adapter": "hci2", "tv_address": "02:00:00:00:00:ab", "auto_reconnect": True,
            }))
            self.assertEqual(hid.Settings.load(path), hid.Settings("hci2", "02:00:00:00:00:AB", True))

    def test_invalid_address_and_short_token_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for options in ({"tv_address": "TV"}, {"remote_token": "short"}):
                (path / "options.json").write_text(json.dumps(options))
                with self.assertRaises(ValueError):
                    hid.Settings.load(path)


class DiagnosticsTests(unittest.TestCase):
    def test_socket_failure_has_errno_and_confinement_context(self):
        with patch.object(diagnostics.socket, "socket", side_effect=OSError(errno.EAFNOSUPPORT, "unavailable")):
            data = diagnostics.runtime_status()
        self.assertEqual(data["hci_socket"], "EAFNOSUPPORT")
        self.assertIn("seccomp", data)
        self.assertIn("cap_net_raw", data)


if __name__ == "__main__":
    unittest.main()
