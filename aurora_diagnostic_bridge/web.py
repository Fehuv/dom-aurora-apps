"""HTTP API for Home Assistant Supervisor's authenticated ingress."""

import json
import logging
import os
import re
import signal
import socket
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock, Timer

from . import diagnostics

LOG = logging.getLogger('aurora_diagnostic_bridge')
SUPERVISOR_INGRESS = '172.30.32.2'
INGRESS_PORT = 8099
APP_UID = 10001
API_VERSION = 1
MAX_WORKERS = 4
REQUEST_TIMEOUT = 5.0
TARGET = 'kitchen_tv'
PROBE_PREFIX = f'/v1/targets/{TARGET}/'
PROBES = {'tcp': 'tcp_status', 'adb-probe': 'adb_probe', 'adb-state': 'adb_state'}
OBSERVED = {'open', 'auth_required', 'tls_requested', 'adb_cnxn', 'observed'}
FORBIDDEN_BODY = b'{"status":"forbidden","exit_status":2}'
FORBIDDEN_REPLY = (
    b'HTTP/1.0 403 Forbidden\r\nContent-Type: application/json\r\nCache-Control: no-store\r\n'
    b'X-Content-Type-Options: nosniff\r\nConnection: close\r\nContent-Length: '
    + str(len(FORBIDDEN_BODY)).encode('ascii') + b'\r\n\r\n' + FORBIDDEN_BODY
)


class BridgeServer(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, address, target, adb_client_protocol, adb_client_build=None):
        super().__init__(address, Handler)
        self.target = target
        self.adb_client_protocol = adb_client_protocol
        self.adb_client_build = adb_client_build
        self.probe_lock = Lock()
        self.worker_slots = BoundedSemaphore(MAX_WORKERS)

    def verify_request(self, request, client_address):
        if client_address[0] == SUPERVISOR_INGRESS:
            return True
        LOG.info('operation=request status=forbidden exit_status=2')
        with suppress(OSError):
            request.setblocking(False)
            request.sendall(FORBIDDEN_REPLY)
        return False

    def process_request(self, request, client_address):
        if not self.worker_slots.acquire(blocking=False):
            self.shutdown_request(request)
            LOG.info('operation=request status=busy exit_status=1')
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.worker_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        def expire():
            with suppress(OSError):
                request.shutdown(socket.SHUT_RDWR)

        timer = Timer(REQUEST_TIMEOUT, expire)
        timer.daemon = True
        try:
            timer.start()
            super().process_request_thread(request, client_address)
        finally:
            timer.cancel()
            self.worker_slots.release()

    def handle_error(self, request, client_address):
        LOG.error('operation=request status=internal_error exit_status=1')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Parsed requests still contain untrusted data. Only log reply() fields.
        pass

    def reply(self, code, operation, status, exit_status, **details):
        LOG.info('operation=%s status=%s exit_status=%s', operation, status, exit_status)
        data = json.dumps({'status': status, 'exit_status': exit_status, **details}).encode()
        self.close_connection = True
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Connection', 'close')
        if code == 405:
            self.send_header('Allow', 'GET')
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        self.reply(code, 'request', 'invalid_request', 2)

    def parse_request(self):
        if not super().parse_request():
            return False
        if self.command != 'GET':
            self.reply(405, 'request', 'method_not_allowed', 2)
            return False
        content_lengths = self.headers.get_all('Content-Length', [])
        request_target = self.requestline.split()[1]
        if ('Transfer-Encoding' in self.headers or content_lengths not in ([], ['0'])
                or '?' in self.path or not request_target.startswith('/') or request_target.startswith('//')):
            self.reply(400, 'request', 'invalid_arguments', 2)
            return False
        return True

    def do_GET(self):
        if self.path in ('/', '/health'):
            self.reply(200, 'health', 'ok', 0, api_version=API_VERSION)
            return
        if self.path == '/v1/capabilities':
            self.reply(200, 'capabilities', 'ok', 0, api_version=API_VERSION,
                       adb_client_protocol=self.server.adb_client_protocol,
                       adb_client_build=self.server.adb_client_build,
                       targets={TARGET: {'configured': self.server.target is not None, 'port': diagnostics.TV_PORT}},
                       routes=[PROBE_PREFIX + name for name in PROBES])
            return
        operation = self.path.removeprefix(PROBE_PREFIX)
        if not self.path.startswith(PROBE_PREFIX) or operation not in PROBES:
            self.reply(404, 'request', 'unknown_route', 2)
            return
        if self.server.target is None:
            self.reply(409, operation, 'target_not_configured', 2)
            return
        if not self.server.probe_lock.acquire(blocking=False):
            self.reply(503, operation, 'busy', 1)
            return
        try:
            result = getattr(diagnostics, PROBES[operation])(self.server.target)
        except Exception:
            self.reply(500, operation, 'internal_error', 1)
            return
        finally:
            self.server.probe_lock.release()
        if isinstance(result, str):
            result = {'status': result}
        status = result.pop('status')
        self.reply(200, operation, status, 0 if status in OBSERVED else 1, **result)


def drop_privileges():
    if os.geteuid() == 0:
        os.setgroups([])
        os.setresgid(APP_UID, APP_UID, APP_UID)
        os.setresuid(APP_UID, APP_UID, APP_UID)


def stop_on_signal(_signum, _frame):
    raise SystemExit(0)


def main():
    signal.signal(signal.SIGTERM, stop_on_signal)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    try:
        # Supervisor writes options.json mode 0600. Read it once, before listening.
        with Path('/data/options.json').open('rb') as options:
            target = diagnostics.load_target(options)
        drop_privileges()
        with Path('/app/adb-version').open('rb') as version_file:
            version_log = version_file.read(512)
        protocol = re.search(rb'^Android Debug Bridge version ([0-9.]+)$', version_log, re.M)
        build = re.search(rb'^Version ([0-9A-Za-z.+~-]+)$', version_log, re.M)
        if protocol is None or build is None:
            raise ValueError('invalid bundled version')
        with BridgeServer(('0.0.0.0', INGRESS_PORT), target,
                          protocol[1].decode('ascii'), build[1].decode('ascii')) as server:
            LOG.info('operation=start status=ready exit_status=0')
            server.serve_forever()
    except (OSError, ValueError):
        LOG.error('operation=start status=startup_failed exit_status=1')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
