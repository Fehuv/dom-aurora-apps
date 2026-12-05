"""Local HA enrollment and administrator-only Pixel actions."""

import probatio as vol
from homeassistant.components.http import current_request
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN
from .pixel_bridge import (
    DEFAULT_PORT,
    TRANSITIONS,
    BridgeFailure,
    PixelBridge,
    lan_ipv4,
)
from .pixel_editor import (
    EDIT_FIELDS,
    IDENTITY,
    NAVIGATION_FIELDS,
    PLAN_ID,
    matches,
    validate_fields,
)

PIXEL_BRIDGE: HassKey[PixelBridge] = HassKey(f"{DOMAIN}_pixel")
PIXEL_SERVICES = (
    "pixel_status",
    "pixel_navigate",
    "pixel_stop",
    "pixel_open",
    "pixel_inspect",
    "pixel_preview",
    "pixel_execute",
)


class PixelOptionsFlow(OptionsFlow):
    """Use native HA forms to exchange only public fingerprints."""

    def _local_admin(self) -> bool:
        request = current_request.get()
        if request is None:
            return False
        user = request.get(KEY_HASS_USER)
        if user is None or not user.is_admin or not user.is_active:
            return False
        if request.remote in {"127.0.0.1", "::1"}:
            return True
        try:
            lan_ipv4(request.remote)
        except BridgeFailure:
            return False
        return True

    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Show opt-in options only to a local admin browser."""
        if not self._local_admin():
            return self.async_abort(reason="pixel_local_admin_required")
        return self.async_show_menu(
            step_id="init", menu_options=["pixel_pair", "pixel_disable"]
        )

    async def async_step_pixel_pair(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Open a short pairing window on the explicitly chosen LAN address."""
        if not self._local_admin():
            return self.async_abort(reason="pixel_local_admin_required")
        errors = {}
        if user_input is not None:
            try:
                self._ticket = await self.hass.data[PIXEL_BRIDGE].pair(
                    user_input["address"].strip(),
                    user_input["port"],
                    user_input["fingerprint"].strip().lower(),
                )
            except BridgeFailure as error:
                errors["base"] = str(error)
            else:
                return await self.async_step_pixel_ticket()
        return self.async_show_form(
            step_id="pixel_pair",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("address"): str,
                    vol.Required("port", default=DEFAULT_PORT): vol.All(
                        int, vol.Range(min=1024, max=65535)
                    ),
                    vol.Required("fingerprint"): str,
                }
            ),
        )

    async def async_step_pixel_ticket(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Display the local endpoint and its public TLS pin."""
        if not self._local_admin():
            return self.async_abort(reason="pixel_local_admin_required")
        if user_input is not None:
            return self.async_create_entry(
                title="", data=dict(self.config_entry.options)
            )
        return self.async_show_form(
            step_id="pixel_ticket",
            description_placeholders={"ticket": self._ticket},
        )

    async def async_step_pixel_disable(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Revoke this peer and close its listener."""
        if not self._local_admin():
            return self.async_abort(reason="pixel_local_admin_required")
        if user_input is None:
            return self.async_show_form(step_id="pixel_disable")
        try:
            await self.hass.data[PIXEL_BRIDGE].disable()
        except OSError:
            return self.async_abort(reason="pixel_storage_failed")
        return self.async_create_entry(title="", data=dict(self.config_entry.options))


def register_pixel_services(hass: HomeAssistant) -> None:
    """Expose typed actions without returning pairing material."""

    async def handle(call: ServiceCall) -> dict:
        if not call.context.user_id:
            raise Unauthorized(context=call.context)
        bridge = hass.data[PIXEL_BRIDGE]
        if call.service == "pixel_status":
            return bridge.status()
        if call.service == "pixel_stop":
            bridge.stop("ha_stopped")
            return bridge.status()
        try:
            data = dict(call.data)
            if call.service == "pixel_navigate":
                return await bridge.navigate(data["operation"])
            if call.service == "pixel_inspect":
                validate_fields(data, IDENTITY)
                return await bridge.inspect(data)
            if call.service == "pixel_execute":
                if not matches(PLAN_ID, data["plan_id"]):
                    raise vol.Invalid("invalid_plan_id")
                return await bridge.execute(
                    call.context.user_id, data["plan_id"], data["confirm"]
                )
            operation = data.pop("operation")
            if call.service == "pixel_open":
                validate_fields(data, NAVIGATION_FIELDS[operation])
                return await bridge.open(operation, data)
            validate_fields(data, IDENTITY | EDIT_FIELDS[operation])
            return await bridge.preview(call.context.user_id, operation, data)
        except (BridgeFailure, vol.Invalid) as error:
            raise ServiceValidationError(str(error)) from None

    fields = {vol.Required(key): str for key in IDENTITY}
    schemas = {
        "pixel_navigate": {vol.Required("operation"): vol.In(tuple(TRANSITIONS))},
        "pixel_open": {
            vol.Required("operation"): vol.In(tuple(NAVIGATION_FIELDS)),
            **{vol.Optional(key): str for key in ("id", "house_id", "name")},
        },
        "pixel_inspect": fields,
        "pixel_preview": {
            vol.Required("operation"): vol.In(tuple(EDIT_FIELDS)),
            **fields,
            **{
                vol.Optional(key): str
                for key in ("target_house_id", "target_room_id", "name")
            },
            vol.Optional("enabled"): bool,
        },
        "pixel_execute": {vol.Required("plan_id"): str, vol.Required("confirm"): bool},
    }
    for service in PIXEL_SERVICES:
        async_register_admin_service(
            hass,
            DOMAIN,
            service,
            handle,
            schema=vol.Schema(schemas.get(service, {})),
            supports_response=SupportsResponse.ONLY,
        )
