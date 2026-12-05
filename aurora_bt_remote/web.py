"""Ingress UI and optional, authenticated Home Assistant Core command API."""

import asyncio
import hmac
import json
import threading
from concurrent.futures import TimeoutError
from functools import partial
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .hid import public_error


SUPERVISOR_INGRESS = "172.30.32.2"
ASSETS = {
    "/": ("text/html; charset=utf-8", Path(__file__).with_name("panel.html")),
    "/panel.js": ("text/javascript; charset=utf-8", Path(__file__).with_name("panel.js")),
}
INGRESS_ACTIONS = {"register", "connect", "pair", "pair_selected", "reconnect", "recover_bond", "cancel_recovery",
                   "confirm", "cancel", "stop", "key", "bluetooth"}
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'self'; form-action 'none'"
)


class HTTP(BaseHTTPRequestHandler):
    def __init__(self, controller, loop, *args):
        self.controller = controller
        self.loop = loop
        super().__init__(*args)

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, format, *args):
        # The add-on log contains controller events, never URLs or HTTP headers.
        pass

    def reply(self, status, data, content_type="application/json"):
        if content_type == "application/json":
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        self.end_headers()
        self.wfile.write(data)

    def reject(self, status, message):
        self.reply(status, {"ok": False, "error": message})

    def authorized(self, remote):
        if remote:
            token = self.controller.settings.remote_token
            authorization = self.headers.get("Authorization", "")
            return bool(token) and hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode())
        return self.client_address[0] == SUPERVISOR_INGRESS

    async def read_status(self, remote):
        async with self.controller.lock:
            if remote:
                return await self.controller.remote_status()
            try:
                return await self.controller.status()
            except Exception as exc:
                return {"ok": False, "error": public_error(exc), "runtime": self.controller.runtime,
                        **self.controller.reconnect_status()}

    async def read_confirmation(self):
        return {"ok": True, "confirmation": self.controller.confirmation_status()}

    async def run_action(self, action, data, remote):
        try:
            return await self.controller.action(action, data)
        except Exception as exc:
            if not remote and action != "confirm":
                self.controller.error = public_error(exc)
                self.controller.log(self.controller.error)
            raise

    def run_on_loop(self, coroutine, timeout=12):
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            future.cancel()
            raise

    def do_GET(self):
        path = self.path.partition("?")[0]
        remote = path == "/remote/status"
        if not self.authorized(remote):
            self.reject(HTTPStatus.FORBIDDEN, "Доступ запрещён")
            return
        if path in ASSETS:
            content_type, asset = ASSETS[path]
            self.reply(HTTPStatus.OK, asset.read_bytes(), content_type)
        elif path == "/api/confirmation":
            try:
                result = self.run_on_loop(self.read_confirmation(), timeout=3)
            except Exception as exc:
                self.reject(HTTPStatus.SERVICE_UNAVAILABLE, public_error(exc))
            else:
                self.reply(HTTPStatus.OK, result)
        elif path in {"/api/status", "/remote/status"}:
            try:
                result = self.run_on_loop(self.read_status(remote))
            except Exception as exc:
                if remote:
                    self.reject(HTTPStatus.SERVICE_UNAVAILABLE, public_error(exc))
                else:
                    self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {
                        "ok": False, "error": public_error(exc), "runtime": self.controller.runtime,
                    })
            else:
                self.reply(HTTPStatus.OK if remote or result["ok"] else HTTPStatus.SERVICE_UNAVAILABLE, result)
        else:
            self.reject(HTTPStatus.NOT_FOUND, "Страница не найдена")

    def do_POST(self):
        path = self.path.partition("?")[0]
        remote = path == "/remote/key"
        if not self.authorized(remote):
            self.reject(HTTPStatus.FORBIDDEN, "Доступ запрещён")
            return
        action = "key" if remote else path.removeprefix("/api/")
        if not remote and (not path.startswith("/api/") or action not in INGRESS_ACTIONS):
            self.reject(HTTPStatus.NOT_FOUND, "Действие не найдено")
            return
        if self.headers.get_content_type() != "application/json" or (
            not remote and self.headers.get("X-Aurora-Action") != "1"
        ):
            self.reject(HTTPStatus.FORBIDDEN, "Нужен запрос приложения")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
        except (ValueError, TimeoutError):
            self.reject(HTTPStatus.BAD_REQUEST, "Некорректное тело JSON")
            return
        if action == "key" and set(data) != {"key"}:
            self.reject(HTTPStatus.BAD_REQUEST, "Для команды HID нужно только поле key")
            return
        if action == "bluetooth" and (set(data) != {"enabled"} or type(data["enabled"]) is not bool):
            self.reject(HTTPStatus.BAD_REQUEST, "Нужно только логическое поле enabled")
            return
        if action in {"recover_bond", "cancel_recovery"} and data:
            self.reject(HTTPStatus.BAD_REQUEST, "Восстановление использует только выбранный в приложении ТВ")
            return
        try:
            result = self.run_on_loop(self.run_action(action, data, remote), timeout=5 if remote else 55)
        except ValueError as exc:
            self.reject(HTTPStatus.BAD_REQUEST, public_error(exc))
        except Exception as exc:
            self.reject(HTTPStatus.CONFLICT, public_error(exc))
        else:
            self.reply(HTTPStatus.OK, result)


def serve(controller, loop, address=("0.0.0.0", 8099)):
    server = ThreadingHTTPServer(address, partial(HTTP, controller, loop))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
