"""Keep Yandex authorization within Home Assistant's Application Credentials."""

import json
import re
from collections.abc import Mapping
from typing import Any

from aiohttp import ClientError, ClientTimeout
from homeassistant.components.application_credentials import (
    AuthImplementation,
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import oauth2
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import AUTHORIZE_URL, DOMAIN, OAUTH_SCOPE, TOKEN_URL

_TOKEN = re.compile(r"[a-zA-Z0-9._~+/-]+=*")


def valid_scope(token: Mapping[str, Any]) -> bool:
    """An omitted scope means that the requested scope was granted."""
    scope = token.get("scope", OAUTH_SCOPE)
    return isinstance(scope, str) and set(scope.split()) == {OAUTH_SCOPE}


class YandexImplementation(AuthImplementation):
    """Use Core's flow and storage, while projecting the vendor's token response."""

    async def _token_request(self, data: dict) -> dict:
        body, headers = oauth2.client_auth(
            data,
            self.client_id,
            self.client_secret,
            self.token_auth_method,
        )
        try:
            async with async_get_clientsession(self.hass).post(
                TOKEN_URL,
                data=body,
                headers=headers,
                allow_redirects=False,
                timeout=ClientTimeout(total=10),
            ) as response:
                if response.status in (400, 401, 403):
                    raise OAuth2TokenRequestReauthError(
                        domain=DOMAIN,
                        request_info=response.request_info,
                        status=response.status,
                    )
                if response.status != 200:
                    raise OAuth2TokenRequestTransientError(
                        domain=DOMAIN,
                        request_info=response.request_info,
                        status=response.status,
                        headers={
                            "Retry-After": response.headers.get("Retry-After", "")
                        },
                    )
                payload = bytearray()
                async for chunk in response.content.iter_chunked(4_096):
                    payload.extend(chunk)
                    if len(payload) > 32_768:
                        raise ValueError
                token = json.loads(payload)
                if not isinstance(token, dict):
                    raise TypeError
                if not valid_scope(token):
                    raise OAuth2TokenRequestReauthError(
                        domain=DOMAIN,
                        request_info=response.request_info,
                        status=403,
                        message="Yandex OAuth must grant only iot:view",
                    )
                access = token["access_token"]
                refresh = token.get("refresh_token")
                expiry = int(token["expires_in"])
                if (
                    not isinstance(access, str)
                    or not _TOKEN.fullmatch(access)
                    or not 0 < expiry <= 10**9
                ):
                    raise ValueError
                if refresh is not None and (
                    not isinstance(refresh, str) or not _TOKEN.fullmatch(refresh)
                ):
                    raise ValueError
                if token.get("token_type", "bearer").lower() != "bearer":
                    raise ValueError
                projected = {
                    "access_token": access,
                    "expires_in": expiry,
                    "scope": OAUTH_SCOPE,
                }
                if refresh:
                    projected["refresh_token"] = refresh
                return projected
        except (OAuth2TokenRequestReauthError, OAuth2TokenRequestTransientError):
            raise
        except (
            ClientError,
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
            RecursionError,
            OverflowError,
        ):
            raise OAuth2TokenRequestConnectionError(domain=DOMAIN) from None


async def async_get_auth_implementation(
    hass: HomeAssistant,
    auth_domain: str,
    credential: ClientCredential,
) -> AuthImplementation:
    """Configure HA-managed client credentials for the fixed provider."""
    return YandexImplementation(
        hass,
        auth_domain,
        credential,
        AuthorizationServer(AUTHORIZE_URL, TOKEN_URL),
    )
