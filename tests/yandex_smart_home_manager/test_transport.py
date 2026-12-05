"""Assert the transport boundary and errors without ever contacting Yandex."""

import json
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.application_credentials import (
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.exceptions import OAuth2TokenRequestReauthError

from custom_components.yandex_smart_home_manager.application_credentials import (
    YandexImplementation,
    valid_scope,
)
from custom_components.yandex_smart_home_manager.const import INFO_URL, TOKEN_URL
from custom_components.yandex_smart_home_manager.source import (
    OfficialInventory,
    SourceError,
)


class Body:
    def __init__(self, chunks):
        self.chunks = chunks

    async def iter_chunked(self, size):
        assert size <= 65_536
        for chunk in self.chunks:
            yield chunk


class Response:
    def __init__(self, payload, status=200, headers=None, raw=None):
        self.status = status
        self.headers = headers or {}
        self.content = Body([json.dumps(payload).encode() if raw is None else raw])
        self.request_info = SimpleNamespace(real_url=TOKEN_URL)

    async def __aenter__(self):
        if self.status is None:
            raise TimeoutError("secret-in-exception")
        return self

    async def __aexit__(self, *exc):
        return False


class InventorySession:
    """Only the fixed GET endpoint is allowed, including for continuation."""

    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, url, *, params, headers, timeout, allow_redirects):
        assert url == INFO_URL
        assert headers == {"Authorization": "Bearer synthetic"}
        assert not allow_redirects
        assert timeout.total == 10
        self.calls.append(params)
        return next(self.responses)

    def __getattr__(self, method):
        raise AssertionError(f"Unexpected transport method {method}")


@pytest.mark.asyncio
async def test_fixed_get_and_cursor_pagination():
    session = InventorySession(
        [
            Response(
                {
                    "status": "ok",
                    "devices": [],
                    "pagination": {"next_page_token": "fixture/1"},
                }
            ),
            Response({"status": "ok", "devices": []}),
        ]
    )
    pages, warnings = await OfficialInventory(
        session, AsyncMock(return_value="synthetic")
    ).read()
    assert len(pages) == 2 and not warnings
    assert session.calls == [{}, {"page_token": "fixture/1"}]


@pytest.mark.asyncio
async def test_untrusted_next_links_are_never_requested():
    session = InventorySession(
        [
            Response(
                {"status": "ok", "devices": [], "next": "https://example.invalid/users"}
            ),
        ]
    )
    pages, warnings = await OfficialInventory(
        session, AsyncMock(return_value="synthetic")
    ).read()
    assert len(pages) == 1
    assert warnings == ["unsupported_pagination"]
    assert session.calls == [{}]


@pytest.mark.asyncio
async def test_cursor_loop_stops_as_partial():
    repeated = {"status": "ok", "devices": [], "next_page": 2}
    session = InventorySession([Response(repeated), Response(repeated)])
    pages, warnings = await OfficialInventory(
        session, AsyncMock(return_value="synthetic")
    ).read()
    assert len(pages) == 2 and warnings == ["pagination_loop"]
    assert session.calls == [{}, {"page": 2}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response,code",
    [
        (Response({}, 401), "unauthorized"),
        (Response({}, 403), "forbidden"),
        (Response({}, 429, {"Retry-After": "720"}), "rate_limited"),
        (Response({"secret": "secret-in-error"}, 503), "upstream_error"),
        (Response({}, None), "timeout"),
        (
            Response({}, 302, {"Location": "https://example.invalid"}),
            "unexpected_http_status",
        ),
        (Response({}, raw=b"not-json"), "invalid_response"),
        (
            Response({"status": "error", "message": "secret-in-error"}),
            "invalid_response",
        ),
    ],
)
async def test_failures_have_safe_codes_and_do_not_retry(response, code):
    session = InventorySession([response])
    with pytest.raises(SourceError) as error:
        await OfficialInventory(session, AsyncMock(return_value="synthetic")).read()
    assert error.value.code == code
    assert "secret" not in repr(error.value)
    assert session.calls == [{}]
    if code == "rate_limited":
        assert error.value.retry_at > time() + 700


@pytest.mark.asyncio
async def test_body_and_row_budgets_are_enforced(monkeypatch):
    path = "custom_components.yandex_smart_home_manager.source."
    monkeypatch.setattr(path + "MAX_BODY_BYTES", 40)
    token = AsyncMock(return_value="synthetic")
    session = InventorySession([Response({"status": "ok", "devices": [{}] * 100})])
    with pytest.raises(SourceError, match="body_limit"):
        await OfficialInventory(session, token).read()
    monkeypatch.setattr(path + "MAX_BODY_BYTES", 1000)
    monkeypatch.setattr(path + "MAX_ROWS", 2)
    session = InventorySession([Response({"status": "ok", "devices": [{}, {}, {}]})])
    with pytest.raises(SourceError, match="row_limit"):
        await OfficialInventory(session, token).read()


@pytest.mark.asyncio
async def test_oauth_only_posts_to_oauth_host_and_projects_token(monkeypatch):
    responses = iter(
        [
            Response(
                {
                    "scope": "iot:view",
                    "expires_in": "3600",
                    "access_token": "synthetic",
                    "refresh_token": "synthetic-refresh",
                    "ignored": "extra-private-value",
                }
            ),
            Response(
                {
                    "scope": "iot:view iot:control",
                    "expires_in": 3600,
                    "access_token": "synthetic",
                }
            ),
        ]
    )

    class AuthSession:
        def post(self, url, *, data, headers, allow_redirects, timeout):
            assert url == TOKEN_URL
            assert not allow_redirects
            assert "grant_type" in data
            return next(responses)

    monkeypatch.setattr(
        "custom_components.yandex_smart_home_manager.application_credentials.async_get_clientsession",
        lambda hass: AuthSession(),
    )
    implementation = YandexImplementation(
        None,
        "test-impl",
        ClientCredential("fixture-client", "fixture-secret", "test"),
        AuthorizationServer("https://oauth.yandex.ru/authorize", TOKEN_URL),
    )
    data = {
        "code": "fixture-code",
        "state": {"redirect_uri": "https://example.invalid/callback"},
    }
    token = await implementation.async_resolve_external_data(data)
    assert set(token) == {"access_token", "scope", "expires_in", "refresh_token"}
    assert valid_scope(token)
    with pytest.raises(OAuth2TokenRequestReauthError):
        await implementation.async_resolve_external_data(data)
