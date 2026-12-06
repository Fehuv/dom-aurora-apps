"""Summarize an explicitly selected peer on a passive Linux HCI socket."""

import json
import re
import secrets
import signal
import socket
import struct
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path


COMMAND, EVENT, ACL_TX, ACL_RX = 2, 3, 4, 5
INDEX_LIFECYCLE = {0, 1, 8, 9}  # New/Delete/Open/Close Index
SMP_FAILURES = {
    0x05: "pairing_not_supported",
    0x0C: "numeric_comparison_failed",
}
HCI_STATUS = {
    0x05: "authentication_failure",
    0x06: "pin_or_key_missing",
    0x08: "connection_timeout",
    0x13: "remote_user_terminated",
    0x16: "local_host_terminated",
    0x22: "ll_response_timeout",
    0x3E: "connection_failed_to_be_established",
}


class EventBuffer:
    def __init__(self, att_limit=160, priority_limit=240):
        self.att = deque(maxlen=att_limit)
        self.priority = deque(maxlen=priority_limit)
        self.dropped_att = 0
        self.dropped_priority = 0

    def add(self, event):
        if event["event"] == "ATT":
            self.dropped_att += len(self.att) == self.att.maxlen
            self.att.append(event)
        else:
            self.dropped_priority += len(self.priority) == self.priority.maxlen
            self.priority.append(event)

    def __iter__(self):
        return iter(sorted((*self.att, *self.priority), key=lambda event: event["seq"]))


class Monitor:
    def __init__(self, adapter, address):
        self.adapter = adapter
        self.target = bytes.fromhex(address.replace(":", ""))[::-1]
        self.capture = secrets.token_hex(8)
        self.started = time.monotonic()
        self.handles = {}
        self.next_link = 0
        self.seq = 0

    def connection(self, status, handle, address, bearer):
        handle &= 0x0FFF
        if status == 0:
            # A successful connection for any peer can reuse an old handle.
            self.handles.pop(handle, None)
        if address != self.target:
            return None
        self.next_link += 1
        if status == 0:
            self.handles[handle] = (bearer, self.next_link)
        return {
            "event": "connection_complete", "transport": bearer, "status": status,
            "status_name": HCI_STATUS.get(status), "handle": handle, "link": self.next_link,
        }

    def for_handle(self, handle):
        if handle not in self.handles:
            return None
        bearer, link = self.handles[handle]
        return {"transport": bearer, "handle": handle, "link": link}

    def parse_event(self, data):
        if len(data) < 2 or data[1] != len(data) - 2:
            return None
        code, params = data[0], data[2:]
        if code == 0x03 and len(params) == 11 and params[9] == 1:
            return self.connection(params[0], int.from_bytes(params[1:3], "little"), params[3:9], "BR/EDR")
        if code == 0x3E:
            if len(params) >= 12 and params[0] in (0x01, 0x0A, 0x29):
                return self.connection(params[1], int.from_bytes(params[2:4], "little"), params[6:12], "LE")
            if len(params) == 13 and params[0] == 0x05:
                handle = int.from_bytes(params[1:3], "little") & 0x0FFF
                fields = self.for_handle(handle)
                if fields and fields["transport"] == "LE":
                    return dict(fields, event="ltk_requested")
            return None
        return self.security_event(code, params)

    def security_event(self, code, params):
        events = {
            0x05: ("disconnect", 4),
            0x06: ("authentication_complete", 3),
            0x08: ("encryption_change", 4),
            0x30: ("encryption_key_refresh", 3),
            0x59: ("encryption_change_v2", 5),
        }
        if code not in events or len(params) != events[code][1]:
            return None
        handle = int.from_bytes(params[1:3], "little") & 0x0FFF
        fields = self.for_handle(handle)
        if fields is None:
            return None
        status = params[0]
        fields.update(event=events[code][0], status=status, status_name=HCI_STATUS.get(status))
        if code == 0x05:
            fields.update(reason=params[3], reason_name=HCI_STATUS.get(params[3]))
            if status == 0:
                self.handles.pop(handle)
        if code in (0x08, 0x59):
            fields["encryption_enabled"] = params[3]
        return fields

    def parse_command(self, data):
        if len(data) < 3 or data[2] != len(data) - 3:
            return None
        command, = struct.unpack_from("<H", data)
        if command == 0x0C03 and data[2] == 0:  # HCI Reset
            self.handles.clear()
        if (command, data[2]) not in ((0x201A, 18), (0x201B, 2)):
            return None
        handle, = struct.unpack_from("<H", data, 3)
        fields = self.for_handle(handle & 0x0FFF)
        if fields and fields["transport"] == "LE":
            return dict(fields, event="ltk_reply" if command == 0x201A else "ltk_negative_reply")
        return None

    def parse_acl(self, direction, data):
        if len(data) < 9:
            return None
        raw_handle, length, l2len, cid = struct.unpack_from("<HHHH", data)
        fields = self.for_handle(raw_handle & 0x0FFF)
        if not fields or (raw_handle >> 12) & 3 == 1 or length != len(data) - 4 or not 1 <= length - 4 <= l2len:
            return None
        payload = data[8:]
        fields["direction"] = "tx" if direction == ACL_TX else "rx"
        if cid in (0x0006, 0x0007):
            return self.smp(fields, payload, l2len)
        if cid == 0x0004:
            if payload[0] == 1 and (l2len != 5 or len(payload) < 5):
                return None
            return dict(fields, event="ATT", opcode=payload[0], error=payload[4] if payload[0] == 1 else None)
        if cid == 1 and len(payload) >= 8 and payload[0] == 2:
            psm = int.from_bytes(payload[4:6], "little")
            if psm in (0x01, 0x11, 0x13, 0x19):
                return dict(fields, event="L2CAP_connection_request", psm=psm)
        return None

    @staticmethod
    def smp(fields, payload, declared_length):
        opcode = payload[0]
        result = dict(fields, event="SMP", opcode=opcode)
        if opcode in (1, 2):
            if len(payload) != 7 or declared_length != 7:
                return None
            auth_req = payload[3]
            result.update(io_capability=payload[1], auth_req=auth_req, bonding=auth_req & 3,
                          mitm=bool(auth_req & 4), secure_connections=bool(auth_req & 8))
        elif opcode == 5:
            if len(payload) != 2 or declared_length != 2:
                return None
            result.update(reason=payload[1], reason_name=SMP_FAILURES.get(payload[1]))
        return result

    def parse(self, frame):
        if len(frame) < 6:
            return None
        opcode, adapter, size = struct.unpack_from("<HHH", frame)
        if adapter != self.adapter or len(frame) != 6 + size:
            return None
        if opcode in INDEX_LIFECYCLE:
            self.handles.clear()
            return None
        data = memoryview(frame)[6:]
        if opcode == EVENT:
            event = self.parse_event(data)
        elif opcode in (ACL_TX, ACL_RX):
            event = self.parse_acl(opcode, data)
        elif opcode == COMMAND:
            event = self.parse_command(data)
        else:
            return None
        if event is None:
            return None
        self.seq += 1
        return dict(event, capture=self.capture, seq=self.seq,
                    time=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    elapsed_ms=int((time.monotonic() - self.started) * 1000))


def main():
    cfg = json.loads(Path("/data/options.json").read_text())
    address = cfg.get("tv_address", "").upper()
    adapter = cfg.get("adapter", "hci0")
    duration = int(cfg.get("duration_seconds", 180))
    if (not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address)
            or not re.fullmatch(r"hci[0-9]+", adapter) or not 30 <= duration <= 300):
        raise ValueError("Configure target TV, adapter and duration")
    mode = cfg.get("mode", "passive")
    if mode == "classic_preflight":
        from .classic_preflight import run
        run(adapter, address)
        return
    if mode != "passive":
        raise ValueError("Invalid monitor mode")
    monitor = Monitor(int(adapter[3:]), address)
    events = EventBuffer()
    stopped = False

    def stop(signum, frame):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI) as sock:
        sock.bind((socket.HCI_DEV_NONE, socket.HCI_CHANNEL_MONITOR))
        sock.settimeout(1)
        print(f"Passive HCI monitor ready ({adapter}, {duration}s, capture={monitor.capture}).", flush=True)
        deadline = time.monotonic() + duration
        while not stopped and time.monotonic() < deadline:
            try:
                event = monitor.parse(sock.recv(65535))
            except TimeoutError:
                continue
            if event is not None:
                events.add(event)
    for event in events:
        print(json.dumps(event, separators=(",", ":")), flush=True)
    print(f"Passive HCI monitor finished: {monitor.seq} selected events; "
          f"dropped ATT={events.dropped_att}, dropped priority={events.dropped_priority}.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"HCI monitor failed: {type(exc).__name__}", flush=True)
        sys.exit(1)
