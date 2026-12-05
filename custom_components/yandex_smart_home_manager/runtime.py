"""Bound the lifetime, concurrency and persistence of inventory snapshots."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import time

import orjson
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ImplementationUnavailableError,
    OAuth2TokenRequestConnectionError,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session,
    async_get_config_entry_implementation,
)
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .application_credentials import valid_scope
from .audit import audit
from .const import (
    AUTO_REFRESH_SECONDS,
    CACHE_SECONDS,
    DOMAIN,
    FRESH_SECONDS,
    MAX_SNAPSHOT_BYTES,
    MIN_REFRESH_SECONDS,
    SOURCE_OAUTH,
)
from .ha_sources import registry_index, station_cache
from .model import InventoryBuilder
from .source import OfficialInventory, SourceError, retry_at
from .values import stable_id

_AUTH_ERRORS = {
    "unauthorized",
    "forbidden",
    "oauth_scope_invalid",
    "oauth_credentials_missing",
}


def storage(hass: HomeAssistant, entry: ConfigEntry) -> Store:
    """Allow only this entry to access its private on-disk snapshot."""
    return Store(
        hass, 1, f"{DOMAIN}.{entry.entry_id}", private=True, atomic_writes=True
    )


def iso(timestamp: float) -> str | None:
    """Represent timestamps in UTC."""
    return datetime.fromtimestamp(timestamp, UTC).isoformat() if timestamp else None


class InventoryRuntime:
    """Run one source per config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.source = entry.data["source"]
        self.namespace = entry.data.get("namespace", entry.entry_id)
        self.store = storage(hass, entry)
        self.snapshot = []
        self.read_at = 0.0
        self.last_attempt = 0.0
        self.next_attempt = 0.0
        self.error = None
        self.storage_error = False
        self.authorization_blocked = False
        self.lock = asyncio.Lock()
        self.closed = False
        self._unsubscribe: Callable | None = None
        self._initial: asyncio.Task | None = None
        self._oauth: OAuth2Session | None = None

    async def start(self) -> None:
        """Load the last successful read and register refresh scheduling."""
        try:
            saved = await self.store.async_load() or {}
            if saved and saved.get("namespace") != self.namespace:
                await self.store.async_remove()
            elif saved:
                self.read_at = saved.get("read_at", 0)
                self.last_attempt = saved.get("last_attempt", 0)
                self.next_attempt = saved.get("next_attempt", 0)
                self.error = saved.get("error")
                self.authorization_blocked = self.error in _AUTH_ERRORS
                if self.read_at and time() - self.read_at <= CACHE_SECONDS:
                    self.snapshot = saved.get("snapshot", [])
                elif self.read_at:
                    self.read_at = 0
                    await self._save()
        except (OSError, ValueError, TypeError, AttributeError):
            self.storage_error = True
        self._unsubscribe = async_track_time_interval(
            self.hass,
            self._scheduled_refresh,
            timedelta(seconds=AUTO_REFRESH_SECONDS),
        )
        self._initial = self.hass.async_create_background_task(
            self._scheduled_refresh(),
            f"{DOMAIN} initial inventory",
            eager_start=False,
        )

    async def stop(self) -> None:
        """Unregister refreshes and wait for pending writes before unloading."""
        self.closed = True
        if self._unsubscribe:
            self._unsubscribe()
        async with self.lock:
            pass
        if self._initial:
            await asyncio.gather(self._initial, return_exceptions=True)

    @property
    def current(self) -> list:
        """Apply the cache age limit at query time as well as at refresh time."""
        return (
            self.snapshot
            if self.read_at and time() - self.read_at <= CACHE_SECONDS
            else []
        )

    def status(self) -> dict:
        """Describe freshness, bounded errors and source capability."""
        if not self.current:
            freshness = "no_data"
        elif self.source != SOURCE_OAUTH:
            freshness = "unverified"
        elif self.error or time() - self.read_at > FRESH_SECONDS:
            freshness = "stale"
        else:
            freshness = "fresh"
        return {
            "id": stable_id("source", self.source, self.namespace),
            "source": self.source,
            "account_ids": [item["account"]["id"] for item in self.current],
            "read_at": iso(self.read_at) if self.current else None,
            "last_attempt": iso(self.last_attempt),
            "next_attempt": iso(self.next_attempt)
            if self.next_attempt > time() and not self.authorization_blocked
            else None,
            "freshness": freshness,
            "authorization_blocked": self.authorization_blocked,
            "error": self.error,
            "storage_error": self.storage_error,
            "partial": bool(self.error)
            or not self.current
            or any(any(item["warnings"]) for item in self.current),
        }

    async def _scheduled_refresh(self, now: datetime | None = None) -> None:
        await self.refresh()

    async def _token(self) -> str:
        if self._oauth is None:
            try:
                implementation = await async_get_config_entry_implementation(
                    self.hass, self.entry
                )
            except ImplementationUnavailableError:
                raise SourceError("oauth_credentials_missing") from None
            self._oauth = OAuth2Session(self.hass, self.entry, implementation)
        if not valid_scope(self._oauth.token):
            raise SourceError("oauth_scope_invalid")
        if not (self._oauth.valid_token or self._oauth.token.get("refresh_token")):
            raise SourceError("unauthorized")
        try:
            await self._oauth.async_ensure_token_valid()
        except OAuth2TokenRequestReauthError:
            raise SourceError("unauthorized") from None
        except OAuth2TokenRequestTransientError as error:
            if error.status == 429:
                raise SourceError(
                    "rate_limited", retry_at((error.headers or {}).get("Retry-After"))
                ) from None
            raise SourceError("oauth_unavailable") from None
        except OAuth2TokenRequestConnectionError:
            raise SourceError("oauth_unavailable") from None
        if not valid_scope(self._oauth.token):
            raise SourceError("oauth_scope_invalid")
        return self._oauth.token["access_token"]

    async def _build(self) -> list[dict]:
        if self.source == SOURCE_OAUTH:
            cloud = OfficialInventory(async_get_clientsession(self.hass), self._token)
            pages, warnings = await cloud.read()
            if "devices" not in {
                key
                for page in pages
                for key, value in page.items()
                if isinstance(value, list)
            }:
                raise SourceError("devices_missing")
            batches = [(stable_id("account", self.namespace), pages)]
        else:
            batches = await station_cache(self.hass)
            warnings = []
        registry = registry_index(self.hass)
        snapshots = []
        for account, pages in batches:
            result = InventoryBuilder(account, self.source, registry).build(
                pages, warnings
            )
            if "devices_missing" in result["warnings"]:
                raise SourceError("devices_missing")
            result["findings"], limited = audit(result)
            if limited:
                result["warnings"].append("finding_limit")
            snapshots.append(result)
            if len(orjson.dumps(snapshots)) > MAX_SNAPSHOT_BYTES:
                raise SourceError("snapshot_limit")
        if not snapshots:
            raise SourceError("station_cache_unavailable")
        return snapshots

    async def _save(self) -> None:
        try:
            await self.store.async_save(
                {
                    "namespace": self.namespace,
                    "read_at": self.read_at,
                    "last_attempt": self.last_attempt,
                    "next_attempt": self.next_attempt,
                    "error": self.error,
                    "snapshot": self.snapshot,
                }
            )
            self.storage_error = False
        except (OSError, ValueError):
            self.storage_error = True

    async def refresh(self) -> str:
        """Coalesce concurrent refreshes; never retry inside a failed refresh."""
        if self.lock.locked():
            return "in_progress"
        async with self.lock:
            if self.closed:
                return "unloaded"
            expired = self.read_at and not self.current
            if expired:
                self.snapshot = []
                self.read_at = 0
                await self._save()
            if self.authorization_blocked:
                return "authorization_blocked"
            if time() < self.next_attempt:
                return "cooldown"
            self.last_attempt = time()
            self.next_attempt = self.last_attempt + MIN_REFRESH_SECONDS
            try:
                new_snapshot = await self._build()
            except SourceError as error:
                self.error = error.code
                self.next_attempt = max(self.next_attempt, error.retry_at)
                self.authorization_blocked = error.code in _AUTH_ERRORS
                if self.authorization_blocked and self.source == SOURCE_OAUTH:
                    self.entry.async_start_reauth_if_available(self.hass)
            except (ValueError, RecursionError, TypeError, OverflowError) as error:
                self.error = (
                    "row_limit"
                    if isinstance(error, ValueError) and error.args == ("row_limit",)
                    else "invalid_response"
                )
            else:
                self.snapshot = new_snapshot
                self.read_at = time()
                self.error = None
            await self._save()
            return "failed" if self.error else "refreshed"
