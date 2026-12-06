import errno
import socket
import unittest
from unittest.mock import MagicMock
from .classic_preflight import selected_peer, local_psms, outgoing_channels, UUID

LOCAL = "02:00:00:00:00:01"
TV = "02:00:00:00:00:02"
ADAPTER = "/org/bluez/hci0"
PEER = ADAPTER + "/dev_" + TV.replace(":", "_")

def snapshot():
    return {
        ADAPTER: {"org.bluez.Adapter1": {"Address": LOCAL, "Powered": True, "UUIDs": []}},
        PEER: {"org.bluez.Device1": {"Address": TV, "Paired": True, "Connected": False, "Blocked": False},
               "org.bluez.Bearer.BREDR1": {"Paired": True, "Bonded": True, "Connected": False}}
    }

class ClassicPreflightTests(unittest.TestCase):
    def test_exact_bond_and_adapter_required(self):
        state = snapshot()
        self.assertEqual(selected_peer(state, "hci0", TV), LOCAL)
        state[PEER]["org.bluez.Bearer.BREDR1"]["Bonded"] = False
        with self.assertRaisesRegex(ValueError, "no_verified_classic_bond"):
            selected_peer(state, "hci0", TV)

    def test_no_interference_with_active_link_or_existing_profile(self):
        state = snapshot()
        state[PEER]["org.bluez.Device1"]["Connected"] = True
        with self.assertRaisesRegex(ValueError, "already_connected"):
            selected_peer(state, "hci0", TV)
        state = snapshot()
        state[ADAPTER]["org.bluez.Adapter1"]["UUIDs"] = [UUID]
        with self.assertRaisesRegex(ValueError, "already_advertised"):
            selected_peer(state, "hci0", TV)

    def test_local_bind_only(self):
        busy, available = MagicMock(), MagicMock()
        busy.__enter__.return_value = busy
        available.__enter__.return_value = available
        busy.bind.side_effect = OSError(errno.EADDRINUSE, "busy")
        self.assertEqual(local_psms(LOCAL, MagicMock(side_effect=[busy, available])),
                         {"0x11": "EADDRINUSE", "0x13": "available"})
        available.listen.assert_not_called()
        available.connect.assert_not_called()
        available.send.assert_not_called()

    def test_successful_outbound_closes_both_and_sends_nothing(self):
        control, interrupt = MagicMock(), MagicMock()
        result = outgoing_channels(LOCAL, TV, MagicMock(side_effect=[control, interrupt]))
        self.assertEqual(result, {"0x11": "connected", "0x13": "connected"})
        control.connect.assert_called_once_with((TV, 17))
        interrupt.connect.assert_called_once_with((TV, 19))
        for s in (control, interrupt):
            s.bind.assert_called_once_with((LOCAL, 0))
            s.setsockopt.assert_called_once()
            s.close.assert_called_once()
            s.send.assert_not_called()
            s.sendall.assert_not_called()
            s.listen.assert_not_called()

    def test_error_stops_before_second_channel(self):
        control = MagicMock()
        control.connect.side_effect = TimeoutError()
        factory = MagicMock(return_value=control)
        self.assertEqual(outgoing_channels(LOCAL, TV, factory), {"0x11": "timeout"})
        factory.assert_called_once()
        control.close.assert_called_once()
        control.send.assert_not_called()
