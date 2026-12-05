"""Expose authorized read-only operations through native HA transports."""

import asyncio

import probatio as vol
from aiohttp import web
from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.const import KEY_HASS, KEY_HASS_USER
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers.service import async_register_admin_service

from .const import DOMAIN
from .queries import OPERATIONS, QueryError, parse, read

_ROUTE = f"/api/{DOMAIN}/{{operation}}"
_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


async def dispatch(hass: HomeAssistant, operation: str, data: dict) -> dict:
    """Dispatch an authorized call using the same validation for every client."""
    args = parse(operation, data)
    runtimes = [
        entry.runtime_data
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if hasattr(entry, "runtime_data") and not entry.runtime_data.closed
    ]
    if not runtimes:
        raise QueryError("integration_unloaded")
    if operation != "refresh_inventory":
        return read(operation, args, runtimes)
    selected = [
        rt for rt in runtimes if not args.get("source") or rt.source == args["source"]
    ]
    if not selected:
        raise QueryError("source_not_configured")
    results = await asyncio.gather(*(runtime.refresh() for runtime in selected))
    return {
        **read("inventory_summary", {}, runtimes),
        "refresh": [
            {"source_id": rt.status()["id"], "result": value}
            for rt, value in zip(selected, results, strict=True)
        ],
    }


class InventoryView(HomeAssistantView):
    """GET-only endpoint using HA authentication and explicit administrator checks."""

    url = _ROUTE
    name = f"api:{DOMAIN}:read"

    async def get(self, request: web.Request, operation: str) -> web.Response:
        """Read a snapshot without initiating a refresh."""
        if not request[KEY_HASS_USER].is_admin:
            return self.json({"error": "admin_required"}, 403, headers=_HEADERS)
        if operation not in OPERATIONS or operation == "refresh_inventory":
            return self.json({"error": "unknown_operation"}, 404, headers=_HEADERS)
        params = dict(request.query)
        if len(params) != len(request.query):
            return self.json({"error": "invalid_parameters"}, 400, headers=_HEADERS)
        try:
            result = await dispatch(request.app[KEY_HASS], operation, params)
        except QueryError as error:
            status = {
                "record_not_found": 404,
                "snapshot_changed": 409,
                "integration_unloaded": 503,
            }
            return self.json(
                {"error": str(error)}, status.get(str(error), 400), headers=_HEADERS
            )
        return self.json(result, headers=_HEADERS)


@websocket_api.websocket_command(
    {
        "type": f"{DOMAIN}/read",
        vol.Required("operation"): vol.In(tuple(OPERATIONS)),
        vol.Optional("data", default=dict): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_read(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Serve the custom admin panel over its authenticated HA socket."""
    try:
        result = await dispatch(hass, msg["operation"], msg["data"])
    except QueryError as error:
        connection.send_error(
            msg["id"], str(error), "Запрос менеджера инвентаризации отклонён"
        )
    else:
        connection.send_result(msg["id"], result)


def register_services(hass: HomeAssistant) -> None:
    """Register response-only services requiring an explicit HA user context."""

    def make_handler(operation: str):
        async def handler(call: ServiceCall) -> dict:
            if not call.context.user_id:
                raise Unauthorized(context=call.context)
            try:
                return await dispatch(hass, operation, dict(call.data))
            except QueryError as error:
                raise ServiceValidationError(str(error)) from None

        return handler

    for operation, allowed in OPERATIONS.items():
        fields = {}
        for key in allowed:
            marker = vol.Required if key == "id" else vol.Optional
            fields[marker(key)] = (
                vol.All(
                    int,
                    vol.Range(
                        min=1 if key == "limit" else 0,
                        max=200 if key == "limit" else 100_000,
                    ),
                )
                if key
                in {
                    "offset",
                    "limit",
                }
                else str
            )
        async_register_admin_service(
            hass,
            DOMAIN,
            operation,
            make_handler(operation),
            schema=vol.Schema(fields),
            supports_response=SupportsResponse.ONLY,
        )
