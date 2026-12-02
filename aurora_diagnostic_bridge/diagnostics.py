"""Bounded diagnostics for the single target configured in this app."""

import ipaddress
import json
import re
import socket
import struct
import time

TV_PORT = 5555
ADB_SERVER = ('127.0.0.1', 5037)
PROBE_TIMEOUT = 2.0

PRIVATE_LAN = tuple(ipaddress.IPv4Network(prefix) for prefix in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
))
SUPERVISOR_NETWORK = ipaddress.IPv4Network('172.30.32.0/23')
HEADER = struct.Struct('<6I')
MAX_ADB_REPLY = 4096
ADB_VERSION = 0x01000001
ADB_MIN_VERSION = 0x01000000
CNXN = int.from_bytes(b'CNXN', 'little')
AUTH = int.from_bytes(b'AUTH', 'little')
STLS = int.from_bytes(b'STLS', 'little')
IDENTITY = b'host::\0'
HELLO = HEADER.pack(CNXN, ADB_VERSION, MAX_ADB_REPLY, len(IDENTITY),
                    sum(IDENTITY), CNXN ^ 0xffffffff) + IDENTITY


class InvalidReply(ValueError):
    pass


def load_target(stream):
    content = stream.read(4097)
    if len(content) > 4096:
        raise ValueError('invalid options')
    options = json.loads(content)
    if not isinstance(options, dict) or options.keys() - {'kitchen_tv_ipv4'}:
        raise ValueError('invalid options')
    value = options.get('kitchen_tv_ipv4', '')
    if value == '':
        return None
    if not isinstance(value, str):
        raise ValueError('invalid target')
    address = ipaddress.IPv4Address(value)
    if address in SUPERVISOR_NETWORK or not any(address in network for network in PRIVATE_LAN):
        raise ValueError('invalid target')
    return address


def remaining(deadline):
    budget = deadline - time.monotonic()
    if budget <= 0:
        raise TimeoutError
    return budget


def connect(address, deadline):
    conn = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        conn.settimeout(remaining(deadline))
        conn.connect(address)
    except (OSError, ValueError):
        conn.close()
        raise
    return conn


def send(conn, payload, deadline):
    conn.settimeout(remaining(deadline))
    conn.sendall(payload)


def read_exact(conn, size, deadline, *, allow_empty_eof=False):
    data = bytearray()
    while len(data) < size:
        conn.settimeout(remaining(deadline))
        chunk = conn.recv(size - len(data))
        if not chunk:
            if allow_empty_eof and not data:
                raise EOFError
            raise InvalidReply
        data.extend(chunk)
    return bytes(data)


def tcp_status(target):
    try:
        with connect((str(target), TV_PORT), time.monotonic() + PROBE_TIMEOUT):
            return 'open'
    except ConnectionRefusedError:
        return 'refused'
    except TimeoutError:
        return 'timeout'
    except OSError:
        return 'network_error'


def adb_probe(target):
    deadline = time.monotonic() + PROBE_TIMEOUT
    try:
        with connect((str(target), TV_PORT), deadline) as conn:
            send(conn, HELLO, deadline)
            header = read_exact(conn, HEADER.size, deadline, allow_empty_eof=True)
            command, arg0, arg1, size, checksum, magic = HEADER.unpack(header)
            if magic != command ^ 0xffffffff or size > MAX_ADB_REPLY:
                return 'invalid_reply'
            if command == AUTH and (arg0, arg1, size) == (1, 0, 20):
                status = 'auth_required'
            elif command == STLS and (arg0, arg1, size) == (ADB_MIN_VERSION, 0, 0):
                status = 'tls_requested'
            elif command == CNXN and arg0 in (ADB_MIN_VERSION, ADB_VERSION) and arg1 > 0 and size > 0:
                status = 'adb_cnxn'
            else:
                return 'invalid_reply'

            payload = read_exact(conn, size, deadline)
            legacy_cnxn = command == CNXN and arg0 == ADB_MIN_VERSION
            if (checksum or legacy_cnxn) and checksum != sum(payload):
                return 'invalid_reply'
            if command == CNXN:
                banner = payload.split(b':', 2)
                if len(banner) != 3 or banner[0] not in (b'device', b'recovery', b'sideload', b'rescue', b'bootloader'):
                    return 'invalid_reply'
            return status
    except EOFError:
        return 'no_reply'
    except InvalidReply:
        return 'invalid_reply'
    except ConnectionRefusedError:
        return 'refused'
    except TimeoutError:
        return 'timeout'
    except OSError:
        return 'network_error'


def host_query(service, deadline):
    """Use ADB's client/server protocol in read-only mode, without autostart."""
    with connect(ADB_SERVER, deadline) as conn:
        send(conn, f'{len(service):04x}'.encode('ascii') + service, deadline)
        if read_exact(conn, 4, deadline) != b'OKAY':
            raise InvalidReply
        size_hex = read_exact(conn, 4, deadline)
        if re.fullmatch(rb'[0-9A-Fa-f]{4}', size_hex) is None:
            raise InvalidReply
        size = int(size_hex, 16)
        if size > MAX_ADB_REPLY:
            raise InvalidReply
        return read_exact(conn, size, deadline)


def adb_state(target):
    result = {'server_protocol': None, 'transport': 'unknown'}
    deadline = time.monotonic() + PROBE_TIMEOUT
    try:
        version = host_query(b'host:version', deadline)
        if re.fullmatch(rb'[0-9A-Fa-f]{4}', version) is None:
            raise InvalidReply
        devices = host_query(b'host:devices', deadline)
        target_serial = f'{target}:{TV_PORT}'.encode('ascii')
        transport = 'not_listed'
        for entry in devices.splitlines():
            serial, separator, state = entry.partition(b'\t')
            if separator and serial == target_serial:
                transport = state.decode('ascii', errors='replace')
                if transport not in {'device', 'offline', 'unauthorized'}:
                    transport = 'other'
                break
        return {'status': 'observed', 'server_protocol': int(version, 16), 'transport': transport}
    except ConnectionRefusedError:
        return {'status': 'server_unavailable', **result}
    except TimeoutError:
        return {'status': 'timeout', **result}
    except InvalidReply:
        return {'status': 'invalid_reply', **result}
    except OSError:
        return {'status': 'network_error', **result}
