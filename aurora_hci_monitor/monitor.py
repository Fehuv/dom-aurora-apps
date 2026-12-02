"""Passive HCI event summaries; no raw packet recording or adapter writes."""
import json
import re
import socket
import struct
import sys
import time
from pathlib import Path

EVENT, ACL_TX, ACL_RX = 3, 4, 5

class Monitor:
    def __init__(self, adapter, address):
        self.adapter = adapter
        self.target = bytes.fromhex(address.replace(":", ""))[::-1]
        self.handles = {}

    def connection(self, status, handle, address, bearer):
        handle &= 0x0fff
        if status == 0:
            self.handles.pop(handle, None)
        if address != self.target:
            return None
        if status == 0:
            self.handles[handle] = bearer
        return {"event": "connection_complete", "transport": bearer, "status": status, "handle": handle}

    def parse(self, frame):
        if len(frame) < 6:
            return None
        opcode, adapter, size = struct.unpack_from("<HHH", frame)
        if adapter != self.adapter or len(frame) != 6 + size:
            return None
        data = frame[6:]
        if opcode == EVENT and len(data) >= 2:
            event, plen = data[:2]
            p = data[2:]
            if len(p) != plen:
                return None
            if event == 0x03 and len(p) >= 11:  # Classic ACL Connection Complete
                if p[9] != 1:  # Do not classify synchronous audio as ACL.
                    return None
                return self.connection(p[0], int.from_bytes(p[1:3], "little"), p[3:9], "BR/EDR")
            if event == 0x3e and len(p) >= 12 and p[0] in (0x01, 0x0a, 0x29):
                return self.connection(p[1], int.from_bytes(p[2:4], "little"), p[6:12], "LE")
            if event in (0x05, 0x06, 0x08, 0x30, 0x59) and len(p) >= 3:
                h = int.from_bytes(p[1:3], "little") & 0x0fff
                if h not in self.handles:
                    return None
                out = {"event": {5:"disconnect",6:"authentication_complete",8:"encryption_change",0x30:"encryption_key_refresh",0x59:"encryption_change_v2"}[event], "transport": self.handles[h], "status":p[0], "handle":h}
                if event == 0x05 and len(p) >= 4:
                    out["reason"] = p[3]
                    if p[0] == 0:
                        self.handles.pop(h,None)
                if event in (0x08,0x59) and len(p) >= 4:
                    out["encryption_enabled"] = p[3]
                return out
        elif opcode in (ACL_TX, ACL_RX) and len(data) >= 9:
            raw_handle, acl_len = struct.unpack_from("<HH", data)
            h = raw_handle & 0x0fff
            if h not in self.handles or (raw_handle >> 12) & 3 == 1 or len(data) != 4 + acl_len:
                return None
            l2len, cid = struct.unpack_from("<HH", data, 4)
            if l2len < 1:
                return None
            p = data[8:]
            result = {"transport": self.handles[h], "handle": h, "direction": "tx" if opcode == ACL_TX else "rx"}
            if cid in (0x0006,0x0007):
                return dict(result, event="SMP", opcode=p[0], reason=p[1] if p[0]==5 and len(p)>1 else None)
            if cid == 0x0004:
                return dict(result, event="ATT", opcode=p[0], error=p[4] if p[0]==1 and len(p)>=5 else None)
            if cid == 1 and len(p)>=6 and p[0]==2:
                psm = int.from_bytes(p[4:6],"little")
                if psm in (0x01,0x11,0x13,0x19):
                    return dict(result,event="L2CAP_connection_request",psm=psm)
        return None

def self_test():
    m = Monitor(0,"02:00:00:00:00:01")
    def packet(event,p,index=0):
        body=bytes((event,len(p)))+p
        return struct.pack("<HHH",EVENT,index,len(body))+body
    addr=m.target
    classic=bytes((0,7,0))+addr+bytes((1,0))
    le=bytes((1,0,8,0,1,0))+addr+bytes(7)
    assert m.parse(packet(3,classic))["transport"]=="BR/EDR"
    assert m.parse(packet(0x3e,le))["transport"]=="LE"
    assert m.parse(packet(0x05,bytes((0,7,0,0x13))))["reason"]==0x13
    assert m.parse(packet(0x05,bytes((0,7,0,0x13)))) is None
    assert m.parse(packet(3,classic,1)) is None
    foreign=classic[:3]+bytes(6)+classic[9:]
    assert m.parse(packet(3,foreign)) is None
    att=bytes.fromhex("08000500010004000a")
    assert m.parse(struct.pack("<HHH",ACL_RX,0,len(att))+att)["event"]=="ATT"
    assert m.parse(b"") is None
    print("Synthetic parser tests passed")

def main():
    cfg=json.loads(Path("/data/options.json").read_text())
    address=cfg.get("tv_address","").upper()
    adapter=cfg.get("adapter","hci0")
    duration=int(cfg.get("duration_seconds",180))
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}",address) or not re.fullmatch(r"hci[0-9]+",adapter) or not 30<=duration<=300:
        raise ValueError("Configure target TV, adapter and duration")
    mon=Monitor(int(adapter[3:]),address)
    count=0
    with socket.socket(socket.AF_BLUETOOTH,socket.SOCK_RAW,socket.BTPROTO_HCI) as sock:
        sock.bind((socket.HCI_DEV_NONE,socket.HCI_CHANNEL_MONITOR))
        sock.settimeout(1)
        print(f"Passive HCI monitor ready ({adapter}, {duration}s). Only selected TV event metadata is logged.",flush=True)
        end=time.monotonic()+duration
        while time.monotonic()<end:
            try:
                frame=sock.recv(65535)
            except TimeoutError:
                continue
            event=mon.parse(frame)
            if event and count<400:
                print(json.dumps(event,separators=(",",":")),flush=True)
                count+=1
    print(f"Passive HCI monitor finished: {count} selected TV events.",flush=True)

if __name__=="__main__":
    if sys.argv[1:]==["--self-test"]:
        self_test()
    else:
        try:
            main()
        except Exception as e:
            print(f"HCI monitor failed: {type(e).__name__}: {e}",flush=True)
            sys.exit(1)
