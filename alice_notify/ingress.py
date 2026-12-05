"""HA ingress packaging only. All Yandex calls use the pinned upstream client."""
import contextlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit

import qrcode
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from alice_notify.api import app as upstream_api
from alice_notify.service import get_client
from scenario_plans import ScenarioPlans

os.umask(0o077)
DATA = Path("/data")
ENV = DATA / ".env"
QR = Path("/tmp/alice-notify-login.png")
SOURCE = Path("/opt/alice-notify/scripts/get_token.py")
SUPERVISOR_IP = "172.30.32.2"


def token_saved():
    return ENV.is_file() and ENV.stat().st_size > 0


def authorize_worker():
    """Run the original QR login; replace its terminal I/O, not its auth protocol."""
    spec = importlib.util.spec_from_file_location("upstream_login", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def publish_qr(link):
        url = urlsplit(link)
        host = url.hostname or ""
        if url.scheme != "https" or not (
            host in {"yandex.ru", "ya.ru", "yandex.net"}
            or host.endswith((".yandex.ru", ".ya.ru", ".yandex.net"))
        ):
            raise ValueError("Unexpected QR origin")
        temp = QR.with_suffix(".tmp.png")
        qrcode.make(link).save(temp)
        os.replace(temp, QR)

    def save_token(value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._~-]{12,4096}", value):
            raise ValueError("Unexpected token format")
        fd, path = tempfile.mkstemp(prefix=".alice-env-", dir=DATA)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write("YANDEX_X_TOKEN=" + value + "\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(path, ENV)
        finally:
            Path(path).unlink(missing_ok=True)

    module._print_qr = publish_qr
    module._maybe_save_env = save_token
    with open(os.devnull, "w") as silent:
        with contextlib.redirect_stdout(silent), contextlib.redirect_stderr(silent):
            result = module.main()
    return 0 if result == 0 and token_saved() else 1


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
worker = None
nonce = secrets.token_urlsafe(32)
plans = ScenarioPlans(get_client, DATA / "scenario-receipts")


def login_status():
    if token_saved():
        return "token_saved"
    if worker is None:
        return "not_authorized"
    if worker.poll() is None:
        return "awaiting_confirmation" if QR.is_file() else "starting_login"
    return "login_failed"


@app.middleware("http")
async def guard(request: Request, call_next):
    # HA web UI is only reachable through the Supervisor. An independently
    # configured bearer credential allows internal inventory reads and local plan staging.
    # No trust in forwarded headers or arbitrary private IP addresses.
    if not request.client or request.client.host != SUPERVISOR_IP:
        try:
            token = json.loads((DATA / "options.json").read_text(encoding="utf-8")).get("read_api_token", "")
        except (OSError, ValueError, AttributeError):
            token = ""
        path = request.url.path
        allowed = request.method == "GET" and (
            path in {"/health", "/status", "/households", "/devices", "/scenarios", "/scenario-plans"}
            or re.fullmatch(r"/scenarios/[A-Za-z0-9_-]{1,128}", path)
        )
        allowed = allowed or (request.method == "POST" and path == "/scenario-plans")
        supplied = request.headers.get("authorization", "")
        if not (allowed and isinstance(token, str) and len(token) >= 32
                and hmac.compare_digest(supplied, "Bearer " + token)):
            return JSONResponse({"error": "ingress_or_authenticated_read_only_api"}, status_code=403)
    # Only the local administrator approval route can issue an upstream mutation.
    try:
        response = await call_next(request)
    except Exception as exc:
        print("Request failed:", type(exc).__name__, flush=True)
        response = JSONResponse({"error": "upstream_request_failed"}, status_code=502)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.get("/health")
async def health():
    return {"status": "ok", "mode": "scenario_approval"}


@app.get("/status")
async def status():
    return {"status": login_status(), "mode": "scenario_approval"}


@app.get("/", response_class=HTMLResponse)
async def home():
    state = login_status()
    refresh = ""
    if state == "token_saved":
        content = '<p>Токен сохранён. Проверьте чтение данных:</p><p><a href="households">Дома и устройства</a> · <a href="scenarios">Сценарии</a></p>'
        content += plans.html(nonce)
    elif state in {"awaiting_confirmation", "starting_login"}:
        refresh = '<meta http-equiv="refresh" content="4">'
        content = '<p>Откройте приложение Яндекс на телефоне и подтвердите вход. Не отправляйте QR или токен в чат.</p>'
        if state == "awaiting_confirmation":
            content += '<img src="qr.png" width="300" height="300" alt="QR входа в Яндекс" style="max-width:100%;height:auto;background:white">'
        else:
            content += '<p>Получаем QR от Яндекса…</p>'
    else:
        content = '<p>Войдите в собственный аккаунт Яндекса. Авторизация запрашивает доступ к аккаунту через неофициальный API; пароль здесь не вводится.</p>'
        if state == "login_failed":
            content += '<p>Вход не завершён. Можно повторить.</p>'
        content += f'<form method="post" action="authorize"><input type="hidden" name="nonce" value="{nonce}"><button type="submit">Войти в Яндекс по QR</button></form>'
    return '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">' + refresh + '<title>Alice Notify</title><body style="font:18px system-ui;padding:20px;max-width:650px;margin:auto"><h1>Alice Notify</h1><p>Доступ к Яндексу через HA. Изменения сценариев — только после подтверждения плана.</p>' + content + '</body></html>'


@app.post("/authorize")
async def authorize(request: Request):
    global worker
    raw = await request.body()
    if len(raw) > 1024:
        raise HTTPException(400)
    provided = parse_qs(raw.decode("utf-8", errors="replace")).get("nonce", [""])[0]
    if not hmac.compare_digest(provided, nonce):
        raise HTTPException(403)
    if not token_saved() and (worker is None or worker.poll() is not None):
        QR.unlink(missing_ok=True)
        worker = subprocess.Popen(
            [sys.executable, __file__, "--authorize"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    return RedirectResponse(".", status_code=303)


@app.get("/qr.png")
async def qr():
    if login_status() != "awaiting_confirmation":
        raise HTTPException(404)
    return FileResponse(QR, media_type="image/png")


def require_login():
    if not token_saved():
        raise HTTPException(409, "Authorize Yandex in the HA web UI first")


@app.get("/devices")
async def devices():
    require_login()
    return await upstream_api.devices()


@app.get("/households")
async def households():
    require_login()
    data = await get_client().devices()
    return [
        {
            "id": h.get("id"), "name": h.get("name"),
            "rooms": [{"id": r.get("id"), "name": r.get("name")} for r in h.get("rooms", []) if isinstance(r, dict)],
            "devices": [
                {k: d.get(k) for k in ("id", "name", "type", "room_id", "room_name")}
                for d in h.get("all", []) if isinstance(d, dict)
            ],
        }
        for h in data.get("households", []) if isinstance(h, dict)
    ]


@app.get("/scenarios")
async def scenarios():
    require_login()
    return await upstream_api.scenarios()


@app.get("/scenarios/{scenario_id}")
async def scenario(scenario_id: str):
    require_login()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", scenario_id):
        raise HTTPException(400, "Invalid scenario id")
    return await upstream_api.get_scenario(scenario_id)


@app.get("/scenario-plans")
async def scenario_plan_status():
    require_login()
    return plans.public()


@app.post("/scenario-plans")
async def prepare_scenario_plan(request: Request):
    require_login()
    raw = await request.body()
    if len(raw) > 70000:
        raise HTTPException(413)
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "Invalid JSON")
    return await plans.prepare(body)


@app.post("/scenario-plans/resolve")
async def resolve_scenario_plan(request: Request):
    # This route is not available using the internal API bearer.
    require_login()
    if not request.client or request.client.host != SUPERVISOR_IP:
        raise HTTPException(403)
    if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
        raise HTTPException(400)
    raw = await request.body()
    if len(raw) > 1024:
        raise HTTPException(400)
    fields = parse_qs(raw.decode("utf-8", errors="replace"))
    provided = fields.get("nonce", [""])[0]
    plan_id = fields.get("plan_id", [""])[0]
    choice = fields.get("choice", [""])[0]
    if not hmac.compare_digest(provided, nonce) or choice not in {"approve", "cancel"}:
        raise HTTPException(403)
    await plans.resolve(plan_id, choice == "approve")
    return RedirectResponse("../", status_code=303)


if __name__ == "__main__":
    if "--authorize" in sys.argv:
        raise SystemExit(authorize_worker())
    QR.unlink(missing_ok=True)
    uvicorn.run(app, host="0.0.0.0", port=8099, proxy_headers=False, access_log=False)
