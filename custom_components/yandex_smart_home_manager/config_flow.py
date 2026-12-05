"""Set up a local Station cache reader or a separate Yandex OAuth entry."""

import logging
from collections.abc import Mapping
from uuid import uuid4

from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers.config_entry_oauth2_flow import AbstractOAuth2FlowHandler

from .const import DOMAIN, OAUTH_SCOPE, SOURCE_OAUTH, SOURCE_STATION
from .pixel_flow import PixelOptionsFlow

_LOGGER = logging.getLogger(__name__)


class ManagerConfigFlow(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Offer the two independent inventory sources."""

    DOMAIN = DOMAIN

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PixelOptionsFlow:
        """Open the native Pixel pairing form."""
        return PixelOptionsFlow()

    @property
    def logger(self) -> logging.Logger:
        """Return the flow logger."""
        return _LOGGER

    @property
    def extra_authorize_data(self) -> dict:
        """Ask only for inventory read access."""
        return {"scope": OAUTH_SCOPE, "force_confirm": "yes"}

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        """Choose a source."""
        return self.async_show_menu(
            step_id="user", menu_options=["station", "official"]
        )

    async def async_step_station(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Add a single Station reader for all loaded accounts."""
        if user_input is None:
            return self.async_show_form(step_id="station")
        await self.async_set_unique_id(SOURCE_STATION)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Yandex Station — кеш", data={"source": SOURCE_STATION}
        )

    async def async_step_official(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Start the standard HA OAuth flow."""
        return await self.async_step_pick_implementation()

    async def async_step_reauth(self, entry_data: Mapping) -> ConfigFlowResult:
        """Ask for explicit authorization of a blocked OAuth entry."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict | None = None
    ) -> ConfigFlowResult:
        """Explain that reauthorization starts a new cache namespace."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        entry = self._get_reauth_entry()
        return await self.async_step_pick_implementation(
            {"implementation": entry.data["auth_implementation"]}
        )

    async def async_step_authorize_rejected(
        self, data: None = None
    ) -> ConfigFlowResult:
        """Avoid reflecting arbitrary strings returned to the OAuth callback."""
        return self.async_abort(reason="authorization_rejected")

    async def async_oauth_create_entry(self, data: dict) -> ConfigFlowResult:
        """Store only HA-managed OAuth fields and an unrelated account pseudonym."""
        namespace = uuid4().hex
        safe_data = {**data, "source": SOURCE_OAUTH, "namespace": namespace}
        if self.source == SOURCE_REAUTH:
            # user/info has no stable account ID. Never reuse another login's cached inventory.
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(),
                data=safe_data,
                title=f"Yandex OAuth · {namespace[-6:]}",
            )
        return self.async_create_entry(
            title=f"Yandex OAuth · {namespace[-6:]}", data=safe_data
        )
