import contextlib
import http.client
import io
import json
import queue
import socket
import struct
import threading
import time
import unittest
from ipaddress import IPv4Address
from unittest.mock import patch

from aurora_diagnostic_bridge import diagnostics, web


class ConfigurationTests(unittest.TestCase):
    def test_default_and_private_literal(self):
        self.assertIsNone(diagnostics.load_target(io.BytesIO(b'{}')))
        self.assertEqual(
            diagnostics.load_target(io.BytesIO(b'{"kitchen_tv_ipv4":"192.168.1.20"}')),
            IPv4Address('192.168.1.20'),
        )

    def test_rejects_bad_targets_and_options(self):
        for value in (
            'tv.local', '192.168.1.20:5555', '127.0.0.1', '0.0.0.0',
            '169.254.1.1', '172.30.32.2', '8.8.8.8', '::ffff:192.168.1.20',
            '192.168.001.20', '192.168.1.20 ', 42, None, {},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                diagnostics.load_target(io.BytesIO(json.dumps({'kitchen_tv_ipv4': value}).encode()))
        for raw in (b'null', b'{"port":22}', b'{' + b' ' * 4096 + b'}', b'{broken'):
            with self.subTest(raw=raw[:40]), self.assertRaises(ValueError):
                diagnostics.load_target(io.BytesIO(raw))


@contextlib.contextmanager
def peer(respond):
    errors = queue.SimpleQueue()
    with socket.socket(socket.AF_INET) as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        listener.settimeout(2)

        def serve_once():
            try:
                with listener.accept()[0] as conn:
                    conn.settimeout(1)
                    respond(conn)
            except Exception as exc:
                errors.put(exc)

        thread = threading.Thread(target=serve_once, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()
        finally:
            thread.join(2)
            if not errors.empty():
                raise errors.get()
            if thread.is_alive():
                raise AssertionError('test peer did not stop')


def adb_packet(command, arg0=0, arg1=0, payload=b''):
    number = int.from_bytes(command, 'little')
    return struct.pack('<6I', number, arg0, arg1, len(payload), sum(payload), number ^ 0xffffffff) + payload


class ProbeTests(unittest.TestCase):
    target = IPv4Address('192.168.1.20')

    def respond_to_adb(self, send, *, clean_close=True):
        def respond(conn):
            with conn.makefile('rb') as stream:
                header = stream.read(24)
                self.assertEqual(header[:4], b'CNXN')
                length = struct.unpack('<6I', header)[3]
                self.assertEqual(stream.read(length), b'host::\x00')
                send(conn)
                if clean_close:
                    conn.shutdown(socket.SHUT_WR)
                    self.assertEqual(stream.read(1), b'')
        return respond

    def probe(self, respond):
        with peer(respond) as local:
            original_connect = diagnostics.connect
            with patch.object(diagnostics, 'connect', side_effect=lambda _, deadline: original_connect(local, deadline)) as connect:
                status = diagnostics.adb_probe(self.target)
                self.assertEqual(connect.call_args.args[0], (str(self.target), 5555))
                return status

    def test_adb_first_response_and_no_followup(self):
        for packet, status in (
            (adb_packet(b'AUTH', 1, payload=b'private-auth-token!!'), 'auth_required'),
            (adb_packet(b'STLS', 0x01000000), 'tls_requested'),
            (adb_packet(b'CNXN', 0x01000001, 4096, b'device::secret=never-return\x00'), 'adb_cnxn'),
        ):
            with self.subTest(status=status):
                self.assertEqual(self.probe(self.respond_to_adb(lambda c: c.sendall(packet))), status)

    def test_adb_rejects_bad_payloads_and_framing(self):
        packets = (
            b'HTTP/1.1 200 OK\r\n\r\nanything',
            b'AUTH',
            adb_packet(b'AUTH', 2, payload=b'private-auth-token!!'),
            adb_packet(b'AUTH', 1, payload=b'a' * 21),
            adb_packet(b'CNXN', 0x01000000, 4096, b'other::\x00'),
            adb_packet(b'CNXN', 0x01000000, 4096, b'device:non-banner'),
            adb_packet(b'CNXN', 0x01000000, 4096, b'device::\x00')[:-2] + b'xx',
            adb_packet(b'STLS', 0x01000000)[:20] + b'\x00' * 4,
            adb_packet(b'CNXN', 0x01000000, 4096, b'x' * 4097)[:24],
        )
        for packet in packets:
            with self.subTest(first_bytes=packet[:24]):
                self.assertEqual(self.probe(self.respond_to_adb(lambda c: c.sendall(packet), clean_close=False)), 'invalid_reply')

    def test_absolute_deadline_even_when_bytes_arrive(self):
        def drip(conn):
            with contextlib.suppress(OSError):
                for byte in adb_packet(b'AUTH', 1, payload=b'a' * 20):
                    conn.sendall(bytes([byte]))
                    time.sleep(0.025)

        with patch.object(diagnostics, 'PROBE_TIMEOUT', 0.12):
            start = time.monotonic()
            self.assertEqual(self.probe(self.respond_to_adb(drip, clean_close=False)), 'timeout')
            self.assertLess(time.monotonic() - start, 0.7)

    def test_adb_closed_socket_is_observed(self):
        self.assertEqual(self.probe(self.respond_to_adb(lambda _: None)), 'no_reply')

    def test_tcp_with_no_dns_and_fixed_destination(self):
        with peer(lambda _: None) as local:
            original_connect = diagnostics.connect
            with patch.object(diagnostics, 'connect', side_effect=lambda _, deadline: original_connect(local, deadline)) as connect:
                with patch.object(socket, 'getaddrinfo', side_effect=AssertionError('DNS lookup')):
                    self.assertEqual(diagnostics.tcp_status(self.target), 'open')
                self.assertEqual(connect.call_args.args[0], (str(self.target), 5555))
        with patch.object(diagnostics, 'connect', side_effect=ConnectionRefusedError):
            self.assertEqual(diagnostics.tcp_status(self.target), 'refused')

    def test_local_adb_state_matches_only_configured_serial(self):
        for field, expected in (('device', 'device'), ('offline', 'offline'), ('unauthorized', 'unauthorized'),
                                ('unexpected', 'other'), (None, 'not_listed')):
            with self.subTest(field=field):
                output = b'192.168.1.201:5555\tdevice\nother-transport\tdevice\n'
                if field:
                    output += f'{self.target}:5555\t{field}\n'.encode()
                with patch.object(diagnostics, 'host_query', side_effect=[b'0029', output]) as query:
                    self.assertEqual(diagnostics.adb_state(self.target), {
                        'status': 'observed', 'server_protocol': 41, 'transport': expected,
                    })
                self.assertEqual([c.args[0] for c in query.call_args_list], [b'host:version', b'host:devices'])

    def test_local_adb_unavailable_or_unexpected(self):
        for error, status in ((ConnectionRefusedError, 'server_unavailable'), (TimeoutError, 'timeout'),
                              (diagnostics.InvalidReply, 'invalid_reply')):
            with self.subTest(status=status), patch.object(diagnostics, 'host_query', side_effect=error):
                self.assertEqual(diagnostics.adb_state(self.target)['status'], status)

    def test_local_host_protocol_bounded_and_read_only(self):
        for reply, expected in ((b'OKAY00040029', b'0029'), (b'OKAYffff', diagnostics.InvalidReply),
                                (b'FAIL0004oops', diagnostics.InvalidReply)):
            def respond(conn):
                with conn.makefile('rb') as stream:
                    self.assertEqual(stream.read(16), b'000chost:version')
                    conn.sendall(reply)

            with peer(respond) as local, patch.object(diagnostics, 'ADB_SERVER', local):
                if isinstance(expected, bytes):
                    self.assertEqual(diagnostics.host_query(b'host:version', time.monotonic() + 1), expected)
                else:
                    with self.assertRaises(expected):
                        diagnostics.host_query(b'host:version', time.monotonic() + 1)
        self.assertEqual(diagnostics.ADB_SERVER, ('127.0.0.1', 5037))


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.server = web.BridgeServer(('127.0.0.1', 0), IPv4Address('192.168.1.20'), '1.0.41')
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def call(self, path, method='GET', authorized=True, **args):
        trusted_ip = '127.0.0.1' if authorized else '172.30.32.2'
        with patch.object(web, 'SUPERVISOR_INGRESS', trusted_ip):
            with contextlib.closing(http.client.HTTPConnection(*self.server.server_address, timeout=2)) as conn:
                conn.request(method, path, **args)
                reply = conn.getresponse()
                self.assertEqual(reply.headers['Cache-Control'], 'no-store')
                return reply.status, json.load(reply)

    def test_health_then_probes(self):
        with patch.object(diagnostics, 'tcp_status', return_value='open') as tcp, \
             patch.object(diagnostics, 'adb_probe', return_value='auth_required'), \
             patch.object(diagnostics, 'adb_state', return_value={'status': 'observed', 'transport': 'offline'}):
            self.assertEqual(self.call('/health'), (200, {'status': 'ok', 'api_version': 1, 'exit_status': 0}))
            status, capabilities = self.call('/v1/capabilities')
            self.assertEqual(status, 200)
            self.assertEqual(capabilities['adb_client_protocol'], '1.0.41')
            self.assertEqual(capabilities['targets'], {'kitchen_tv': {'configured': True, 'port': 5555}})
            self.assertEqual(self.call('/v1/targets/kitchen_tv/tcp')[1]['status'], 'open')
            self.assertEqual(self.call('/v1/targets/kitchen_tv/adb-probe')[1]['status'], 'auth_required')
            self.assertEqual(self.call('/v1/targets/kitchen_tv/adb-state')[1]['transport'], 'offline')
            tcp.assert_called_once_with(IPv4Address('192.168.1.20'))

    def test_disallowed_requests_cannot_probe_or_leak(self):
        with patch.object(diagnostics, 'tcp_status') as tcp, self.assertLogs('aurora_diagnostic_bridge', level='INFO') as logs:
            self.assertEqual(self.call('/health', authorized=False, headers={
                'X-Forwarded-For': '172.30.32.2', 'Authorization': 'Bearer never-print-me',
            })[0], 403)
            self.assertEqual(self.call('/v1/targets/kitchen_tv/tcp?ip=never-print-me')[0], 400)
            self.assertEqual(self.call('/v1/targets/never-print-me/tcp')[0], 404)
            self.assertEqual(self.call('/v1/targets/kitchen_tv/tcp', 'POST', body=b'never-print-me')[0], 405)
            self.assertEqual(self.call('/v1/targets/kitchen_tv/tcp', body=b'never-print-me')[0], 400)
            self.assertEqual(self.call('/v1/targets/kitchen_tv/tcp', headers={'Transfer-Encoding': 'chunked'})[0], 400)
            tcp.assert_not_called()
        self.assertTrue(all('exit_status=2' in row for row in logs.output))
        self.assertNotIn('never-print-me', '\n'.join(logs.output))
        self.assertNotIn('192.168.1.20', '\n'.join(logs.output))

    def test_busy_or_unconfigured_has_no_side_effect(self):
        path = '/v1/targets/kitchen_tv/tcp'
        with patch.object(diagnostics, 'tcp_status') as tcp:
            with self.server.probe_lock:
                self.assertEqual(self.call(path), (503, {'status': 'busy', 'exit_status': 1}))
            self.server.target = None
            self.assertEqual(self.call(path), (409, {'status': 'target_not_configured', 'exit_status': 2}))
            tcp.assert_not_called()

    def test_untrusted_peer_is_rejected_before_worker_admission(self):
        for _ in range(web.MAX_WORKERS):
            self.assertTrue(self.server.worker_slots.acquire(blocking=False))
        try:
            self.assertEqual(self.call('/health', authorized=False)[0], 403)
        finally:
            for _ in range(web.MAX_WORKERS):
                self.server.worker_slots.release()

    def test_timeout_is_a_sanitized_diagnostic_result(self):
        with patch.object(diagnostics, 'tcp_status', return_value='timeout'):
            self.assertEqual(self.call('/v1/targets/kitchen_tv/tcp'), (200, {'status': 'timeout', 'exit_status': 1}))
