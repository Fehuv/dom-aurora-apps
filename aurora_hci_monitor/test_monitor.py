import io
import json
import signal
import struct
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from . import monitor
from .monitor import ACL_RX, ACL_TX, COMMAND, EVENT, EventBuffer, Monitor


ADDRESS = "02:00:00:00:00:01"
PEER = bytes.fromhex("010000000002")


def frame(opcode, data, index=0):
    return struct.pack("<HHH", opcode, index, len(data)) + data


def event(code, params):
    return frame(EVENT, bytes((code, len(params))) + params)


def connect(address=PEER):
    return event(0x3E, bytes.fromhex("010040000100") + address + bytes(7))


def acl(channel, payload, direction=ACL_TX):
    data = struct.pack("<HH", len(payload), channel) + payload
    return frame(direction, struct.pack("<HH", 0x2040, len(data)) + data)


class MonitorTests(unittest.TestCase):
    def test_tracks_link_instances_and_never_attributes_reused_handle_to_foreign_peer(self):
        monitor = Monitor(0, ADDRESS)
        first = monitor.parse(connect())
        self.assertIsNotNone(first["time"])
        self.assertEqual(first["capture"], monitor.parse(acl(6, b"\x0b\x01"))["capture"])
        self.assertEqual(first["link"], monitor.parse(event(5, b"\x00\x40\x00\x16"))["link"])
        second = monitor.parse(connect())
        self.assertNotEqual(first["link"], second["link"])
        self.assertIsNone(monitor.parse(connect(bytes(6))))
        self.assertIsNone(monitor.parse(acl(6, bytes.fromhex("050c"))))

    def test_pairing_fields_and_reasons_contain_only_safe_metadata(self):
        monitor = Monitor(0, ADDRESS)
        monitor.parse(connect())
        request = monitor.parse(acl(6, bytes.fromhex("0101000d100707"), ACL_RX))
        self.assertEqual(
            {key: request[key] for key in ("io_capability", "auth_req", "secure_connections", "mitm", "bonding")},
            {"io_capability": 1, "auth_req": 13, "secure_connections": True, "mitm": True, "bonding": 1},
        )
        self.assertEqual(request["direction"], "rx")
        public = monitor.parse(acl(6, b"\x0c" + bytes(range(64))))
        self.assertIsNone(public.get("reason"))
        self.assertNotIn("payload", public)
        for code, reason in ((5, "pairing_not_supported"), (12, "numeric_comparison_failed")):
            failure = monitor.parse(acl(6, bytes((5, code))))
            self.assertEqual((failure["opcode"], failure["reason"], failure["reason_name"]), (5, code, reason))

    def test_att_flood_leaves_space_for_late_smp_and_encryption_events(self):
        monitor = Monitor(0, ADDRESS)
        events = EventBuffer(att_limit=2, priority_limit=3)
        events.add(monitor.parse(connect()))
        for _ in range(1000):
            events.add(monitor.parse(acl(4, b"\x0a\x10\x00")))
        events.add(monitor.parse(acl(6, bytes.fromhex("0505"))))
        events.add(monitor.parse(event(0x08, bytes.fromhex("00400001"))))
        output = list(events)
        self.assertEqual([item["event"] for item in output],
                         ["connection_complete", "ATT", "ATT", "SMP", "encryption_change"])
        self.assertEqual(output[-1]["encryption_enabled"], 1)
        self.assertEqual(events.dropped_att, 998)

    def test_ltk_events_expose_only_result_and_clear_on_controller_reset(self):
        link = Monitor(0, ADDRESS)
        link.parse(connect())
        ltk_request = event(0x3E, bytes.fromhex("054000") + b"\x57" * 10)
        request = link.parse(ltk_request)
        self.assertEqual(request["event"], "ltk_requested")
        self.assertNotIn("random", request)
        negative = link.parse(frame(COMMAND, bytes.fromhex("1b20024000")))
        self.assertEqual(negative["event"], "ltk_negative_reply")
        key = link.parse(frame(COMMAND, bytes.fromhex("1a20124000") + b"\x57" * 16))
        self.assertEqual(key["event"], "ltk_reply")
        self.assertNotIn("ltk", key)
        self.assertIsNone(link.parse(frame(COMMAND, bytes.fromhex("030c00"))))
        self.assertIsNone(link.parse(ltk_request))

    def test_early_stop_flushes_sanitized_events(self):
        handler = {}
        fake_socket = MagicMock()
        fake_socket.__enter__.return_value = fake_socket
        packets = iter((connect(), acl(6, bytes.fromhex("050c"))))

        def recv(size):
            try:
                return next(packets)
            except StopIteration:
                handler[signal.SIGTERM](signal.SIGTERM, None)
                raise TimeoutError from None

        fake_socket.recv.side_effect = recv
        config = {"adapter": "hci0", "tv_address": ADDRESS, "duration_seconds": 180}
        output = io.StringIO()
        socket_module = SimpleNamespace(
            socket=MagicMock(return_value=fake_socket), AF_BLUETOOTH=31, SOCK_RAW=3,
            BTPROTO_HCI=1, HCI_DEV_NONE=0xFFFF, HCI_CHANNEL_MONITOR=2,
        )
        with (
            patch.object(monitor.Path, "read_text", return_value=json.dumps(config)),
            patch.object(monitor, "socket", socket_module),
            patch.object(monitor.signal, "signal", side_effect=handler.__setitem__),
            redirect_stdout(output),
        ):
            monitor.main()
        trace = [json.loads(line) for line in output.getvalue().splitlines() if line.startswith("{")]
        self.assertEqual([item["event"] for item in trace], ["connection_complete", "SMP"])
        self.assertEqual(trace[-1]["reason_name"], "numeric_comparison_failed")
        self.assertNotIn(ADDRESS, output.getvalue())
