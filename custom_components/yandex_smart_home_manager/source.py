"""Inventory transport. It can only issue GET requests to the user/info path."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from time import time
from typing import Any

from aiohttp import ClientError, ClientTimeout

from .const import INFO_URL, MAX_BODY_BYTES, MAX_PAGES, MAX_ROWS


@dataclass
class SourceError(Exception):
    """Report a stable error code without a response body or credentials."""

    code: str
    retry_at: float = 0


def retry_at(header: str | None) -> float:
    """Honor Retry-After expressed as seconds or an HTTP date."""
    if header:
        try:
            if header.isdecimal():
                return time() + min(int(header), 7 * 86400)
            date = parsedate_to_datetime(header)
            return min(date.astimezone(UTC).timestamp(), time() + 7 * 86400)
        except (OverflowError, TypeError, ValueError):
            pass
    return datetime.now(UTC).timestamp() + 300


class OfficialInventory:
    """Read the fixed endpoint and collect validated continuation pages."""

    def __init__(self, http: Any, get_token: Callable[[], Awaitable[str]]) -> None:
        self.http = http
        self.get_token = get_token

    async def read(self) -> tuple[list[dict], list[str]]:
        """Return pages plus coverage limitations."""
        pages = []
        params = {}
        visited = set()
        size = 0
        count = 0
        try:
            async with asyncio.timeout(45):
                token = await self.get_token()
                for _ in range(MAX_PAGES):
                    page, received = await self._page(
                        token, params, MAX_BODY_BYTES - size
                    )
                    size += received
                    count += sum(
                        len(value)
                        for key, value in page.items()
                        if key
                        in {
                            "devices",
                            "households",
                            "rooms",
                            "groups",
                            "scenarios",
                            "providers",
                            "hubs",
                        }
                        and isinstance(value, list)
                    )
                    if count > MAX_ROWS:
                        raise SourceError("row_limit")
                    pages.append(page)
                    params = self._continuation(page)
                    if params is None:
                        return pages, ["unsupported_pagination"]
                    if not params:
                        return pages, []
                    cursor = tuple(params.items())
                    if cursor in visited:
                        return pages, ["pagination_loop"]
                    visited.add(cursor)
                    await asyncio.sleep(0.25)
        except TimeoutError:
            raise SourceError("timeout") from None
        return pages, ["page_limit"]

    async def _page(self, token: str, params: dict, remaining: int) -> tuple[dict, int]:
        try:
            async with self.http.get(
                INFO_URL,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
                timeout=ClientTimeout(total=10),
                allow_redirects=False,
            ) as response:
                if response.status in (401, 403):
                    raise SourceError(
                        "unauthorized" if response.status == 401 else "forbidden"
                    )
                if response.status == 429:
                    raise SourceError(
                        "rate_limited", retry_at(response.headers.get("Retry-After"))
                    )
                if 500 <= response.status <= 599:
                    raise SourceError("upstream_error")
                if response.status != 200:
                    raise SourceError("unexpected_http_status")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65_536):
                    body.extend(chunk)
                    if len(body) > remaining:
                        raise SourceError("body_limit")
                try:
                    page = json.loads(body)
                except (ValueError, RecursionError):
                    raise SourceError("invalid_response") from None
        except ClientError:
            raise SourceError("connection_error") from None
        if not isinstance(page, dict) or page.get("status") != "ok":
            raise SourceError("invalid_response")
        return page, len(body)

    @staticmethod
    def _continuation(page: dict) -> dict | None:
        pagination = page.get("pagination", {})
        if not isinstance(pagination, dict):
            return None
        token = page.get("next_page_token", pagination.get("next_page_token"))
        if token not in (None, ""):
            if isinstance(token, str) and re.fullmatch(
                r"[a-zA-Z0-9._~+=/-]{1,512}", token
            ):
                return {"page_token": token}
            return None
        number = page.get("next_page", pagination.get("next_page"))
        if number is not None:
            if type(number) is int and 1 <= number <= 10_000:
                return {"page": number}
            return None
        if any(
            page.get(key) or pagination.get(key)
            for key in ("next", "next_url", "has_more", "cursor")
        ):
            return None
        return {}
