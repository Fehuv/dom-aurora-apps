"""A single, opt-in Pixel peer on a pinned TLS listener."""

import asyncio
import json
import re
import secrets
import ssl
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from hmac import compare_digest
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .pixel_editor import (
    EDITOR_SCREENS,
    EDITS,
    NAVIGATION,
    RENAME,
    dependency_evidence,
    valid_projection,
)

MAX_FRAME = 2048
DEFAULT_PORT = 8914
PAIR_WINDOW = 300
SESSION_WINDOW = 300
HEARTBEAT_WINDOW = 30
JOB_WINDOW = 25
CLAIM_WINDOW = 3
PLAN_WINDOW = 60

# Only navigation within the verified Yandex UI. No caller-supplied selectors.
TRANSITIONS = {
    "open_scenarios": ("home", "scenarios"),
    "open_device_settings": ("device", "device_settings"),
    "open_device_location": ("device_settings", "device_location"),
    "open_scenario_editor": ("scenario", "scenario_editor"),
}
SCREENS = frozenset(
    screen for transition in TRANSITIONS.values() for screen in transition
) | {"houses"}
FAILURES = frozenset(
    {
        "chrome_unavailable",
        "screen_locked",
        "unsafe_page",
        "unexpected_screen",
        "ambiguous_control",
        "stale_screen",
        "tap_failed",
        "target_unverified",
        "claim_expired",
        "local_error",
        "unsupported_markup",
        "identity_mismatch",
        "write_form_unverified",
        "unsupported_name_input",
    }
)
PRIVATE_NETWORKS = tuple(
    IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_KEY = re.compile(r"[a-zA-Z0-9_-]{43}")
_DIGEST = re.compile(r"[a-f0-9]{64}")


class BridgeFailure(Exception):
    """Fixed bridge error suitable for return to a caller."""


def lan_ipv4(value: str) -> str:
    """Require an explicit RFC1918 IPv4 interface."""
    try:
        address = IPv4Address(value)
    except (ValueError, TypeError):
        raise BridgeFailure("invalid_lan_address") from None
    if not any(address in network for network in PRIVATE_NETWORKS):
        raise BridgeFailure("invalid_lan_address")
    return str(address)


def peer_fingerprint(value: str) -> str:
    """Validate a public digest, never the Pixel bearer."""
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise BridgeFailure("invalid_fingerprint")
    return value


def new_identity() -> dict[str, str]:
    """Create the HA-side identity stored only in private HA storage."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, "YSHM Pixel bridge")]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1825))
        .sign(key, hashes.SHA256())
    )
    return {
        "cert": cert.public_bytes(serialization.Encoding.PEM).decode("ascii"),
        "key": key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("ascii"),
    }


def tls_context(identity: dict[str, str]) -> tuple[ssl.SSLContext, str]:
    """Load the certificate from a private temporary directory."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    with TemporaryDirectory(prefix="yshm-tls-") as folder:
        cert = Path(folder, "cert.pem")
        key = Path(folder, "key.pem")
        cert.write_text(identity["cert"], encoding="ascii")
        key.touch(mode=0o600)
        key.write_text(identity["key"], encoding="ascii")
        context.load_cert_chain(cert, key)
    fingerprint = sha256(ssl.PEM_cert_to_DER_cert(identity["cert"])).hexdigest()
    return context, fingerprint


@dataclass
class Session:
    """One explicit local run on Pixel."""

    id: str
    screen: str
    heartbeat: float
    ends: float
    editor: bool = False


@dataclass
class Job:
    """One navigation with an expiring, single-use claim."""

    id: str
    operation: str
    before: str
    after: str
    ends: float
    reply: asyncio.Future
    state: str = "queued"
    arguments: dict | None = None
    steps: tuple[str, ...] = ("navigate",)
    claims: int = 0


@dataclass(frozen=True)
class Plan:
    id: str
    owner: str
    session: str
    ends: float
    operation: str
    arguments: dict


class PixelBridge:
    """Pair a local peer and relay one typed operation at a time."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.store = Store(hass, 1, f"{DOMAIN}.pixel", private=True, atomic_writes=True)
        self.saved: dict = {}
        self.server: asyncio.Server | None = None
        self.pair_timer: asyncio.TimerHandle | None = None
        self.pairing: str | None = None
        self.pair_deadline = 0.0
        self.generation = 0
        self.session: Session | None = None
        self.job: Job | None = None
        self.plan: Plan | None = None
        self.last: dict | None = None
        self.error: str | None = None
        self.lock = asyncio.Lock()

    async def restore(self) -> None:
        """Restore an opted-in listener. A new local run is always required."""
        async with self.lock:
            try:
                if self.server is not None:
                    return
                self.saved = await self.store.async_load() or {}
                if peer := self.saved.get("peer"):
                    address = lan_ipv4(peer["address"])
                    peer_fingerprint(peer["fingerprint"])
                    await self._listen(address, peer["port"])
                self.error = None
            except (OSError, KeyError, TypeError, ValueError, BridgeFailure):
                self.error = "listener_unavailable"

    async def pair(self, address: str, port: int, fingerprint: str) -> str:
        """Start a one-use pairing for an explicitly chosen Pixel fingerprint."""
        address = lan_ipv4(address)
        fingerprint = peer_fingerprint(fingerprint)
        if type(port) is not int or not 1024 <= port <= 65535:
            raise BridgeFailure("invalid_port")
        async with self.lock:
            await self._close()
            self.last = None
            # Revoke any previously enrolled peer before exposing a new pairing window.
            self.saved.pop("peer", None)
            identity = self.saved.get("identity")
            try:
                if not identity:
                    self.saved["identity"] = await self.hass.async_add_executor_job(
                        new_identity
                    )
                await self.store.async_save(self.saved)
                pin = await self._listen(address, port)
            except (OSError, TypeError, KeyError, ValueError):
                self.error = "listener_unavailable"
                raise BridgeFailure(self.error) from None
            self.error = None
            self.pairing = fingerprint
            self.pair_deadline = monotonic() + PAIR_WINDOW
            self.pair_timer = self.hass.loop.call_later(PAIR_WINDOW, self._expire_pair)
            return f"{address}:{port} {pin}"

    async def _listen(self, address: str, port: int) -> str:
        context, pin = await self.hass.async_add_executor_job(
            tls_context, self.saved["identity"]
        )
        generation = self.generation

        async def receive(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            await self._receive(reader, writer, generation)

        self.server = await asyncio.start_server(
            receive,
            host=address,
            port=port,
            ssl=context,
            ssl_handshake_timeout=3,
            ssl_shutdown_timeout=1,
            limit=MAX_FRAME,
        )
        return pin

    def _expire_pair(self) -> None:
        if self.pairing is not None:
            self.pairing = None
            self.generation += 1
            self.error = "pairing_expired"
            if self.server:
                self.server.close()
                self.server = None

    async def _close(self) -> None:
        self.generation += 1
        self.stop("listener_closed")
        if self.pair_timer:
            self.pair_timer.cancel()
            self.pair_timer = None
        self.pairing = None
        if self.server:
            server, self.server = self.server, None
            server.close()
            await server.wait_closed()

    async def close(self) -> None:
        """Shut down the listener and end the active session."""
        async with self.lock:
            await self._close()

    async def disable(self) -> None:
        """Stop the channel and erase the peer authorization."""
        async with self.lock:
            await self._close()
            self.saved.pop("peer", None)
            await self.store.async_save(self.saved)
            self.error = None

    def _expire(self) -> None:
        now = monotonic()
        if self.plan and self.plan.ends <= now:
            self.plan = None
        if self.session and (
            self.session.heartbeat + HEARTBEAT_WINDOW <= now or self.session.ends <= now
        ):
            self.stop("session_expired")
        elif self.job and self.job.ends <= now:
            self.stop("operation_timeout")

    def status(self) -> dict:
        """Expose metadata only, excluding addresses, tickets and peer identifiers."""
        self._expire()
        return {
            "listening": bool(self.server and self.server.is_serving()),
            "paired": "peer" in self.saved,
            "pairing": self.pairing is not None,
            "active": self.session is not None,
            "editor": bool(self.session and self.session.editor),
            "screen": self.session.screen if self.session else None,
            "busy": self.job is not None,
            "last": self.last,
            "error": self.error,
        }

    def stop(self, reason: str) -> None:
        """Cancel pending work without retrying a possible tap."""
        self.session = None
        self.plan = None
        if job := self.job:
            self.job = None
            if job.operation in EDITS and job.claims == len(job.steps):
                reason = "save_unverified"
            self.last = {
                "operation": job.operation,
                "result": reason,
                "before": job.before,
                "after": None,
            }
            if not job.reply.done():
                job.reply.set_result(self.last)
        elif reason != "listener_closed":
            self.error = reason

    async def navigate(self, operation: str) -> dict:
        """Queue a single allowlisted action for a fresh local session."""
        if operation not in TRANSITIONS:
            raise BridgeFailure("operation_rejected")
        before, after = TRANSITIONS[operation]
        return await self._queue(operation, {before}, after)

    async def open(self, operation: str, arguments: dict) -> dict:
        before, after = NAVIGATION[operation]
        return await self._queue(operation, before, after, arguments=arguments)

    async def inspect(self, arguments: dict) -> dict:
        return await self._queue(
            "inspect", EDITOR_SCREENS, arguments=arguments, steps=()
        )

    async def preview(self, owner: str, operation: str, args: dict) -> dict:
        self._expire()
        if self.session is None:
            raise BridgeFailure("no_active_session")
        session = self.session
        source, _, _ = EDITS[operation]
        read_args = {"id": args["id"], "house_id": args["house_id"], "edit": operation}
        if operation == "move_device":
            if args["house_id"] == args["target_house_id"]:
                raise BridgeFailure("target_house_unchanged")
            read_args["target"] = {
                "house_id": args["target_house_id"],
                "room_id": args["target_room_id"],
            }
        result = await self._queue("inspect", {source}, arguments=read_args, steps=())
        if result["result"] != "verified":
            return result
        data = result["data"]
        before = data["object"]
        if operation == "move_device":
            changes = data["destination"]
            dependencies = dependency_evidence(self.hass, before)
        else:
            key = "enabled" if operation == "set_scenario_enabled" else "name"
            changes = {key: args[key]}
            dependencies = {"source": "unavailable", "complete": False}
        diff = {
            key: {"before": before[key], "after": value}
            for key, value in changes.items()
            if before[key] != value
        }
        response = {
            "operation": operation,
            "screen": source,
            "revision": data["revision"],
            "before": before,
            "after": {**before, **changes},
            "diff": diff,
            "dependencies": dependencies,
        }
        if not diff:
            return {**response, "result": "no_change"}
        if not data["write_ready"]:
            return {**response, "result": "write_form_unverified"}
        if operation == "rename_scenario" and (
            len(changes["name"]) > 48 or not RENAME.fullmatch(changes["name"])
        ):
            return {**response, "result": "unsupported_name_input"}
        self._expire()
        if self.session is not session or self.job or session.screen != source:
            raise BridgeFailure("stale_screen")
        ends = min(monotonic() + PLAN_WINDOW, session.ends)
        self.plan = Plan(
            secrets.token_hex(16),
            owner,
            session.id,
            ends,
            operation,
            deepcopy(
                {"before": before, "changes": changes, "revision": data["revision"]}
            ),
        )
        return {
            **response,
            "result": "approval_required",
            "plan_id": self.plan.id,
            "expires_in": int(ends - monotonic()),
        }

    async def execute(self, owner: str, plan_id: str, confirm: bool) -> dict:
        self._expire()
        plan = self.plan
        if confirm is not True:
            raise BridgeFailure("confirmation_required")
        if (
            not plan
            or not self.session
            or plan.owner != owner
            or plan.session != self.session.id
            or plan.id != plan_id
        ):
            raise BridgeFailure("plan_unavailable")
        self.plan = None
        before, after, steps = EDITS[plan.operation]
        return await self._queue(
            plan.operation, {before}, after, arguments=plan.arguments, steps=steps
        )

    async def _queue(
        self,
        operation: str,
        sources: set | frozenset,
        after: str | None = None,
        *,
        arguments: dict | None = None,
        steps: tuple[str, ...] = ("navigate",),
    ) -> dict:
        self._expire()
        if not self.session:
            raise BridgeFailure("no_active_session")
        if self.job:
            raise BridgeFailure("operation_in_progress")
        if arguments is not None and not self.session.editor:
            raise BridgeFailure("pixel_executor_upgrade_required")
        before = self.session.screen
        if before == after and (operation in TRANSITIONS or operation == "go_home"):
            return {
                "operation": operation,
                "result": "already_verified",
                "before": after,
                "after": after,
            }
        if before not in sources:
            raise BridgeFailure("unexpected_screen")
        self.plan = None
        future = self.hass.loop.create_future()
        job = self.job = Job(
            secrets.token_hex(16),
            operation,
            before,
            after or before,
            min(monotonic() + JOB_WINDOW, self.session.ends),
            future,
            arguments=arguments,
            steps=steps,
        )
        try:
            async with asyncio.timeout(JOB_WINDOW):
                return await asyncio.shield(future)
        except TimeoutError:
            if self.job is job:
                self.stop("operation_timeout")
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            if self.job is job:
                self.stop("caller_cancelled")
            raise

    async def _receive(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        generation: int,
    ) -> None:
        """Accept exactly one bounded JSON frame on the authenticated TLS transport."""
        try:
            async with asyncio.timeout(5):
                peer = writer.get_extra_info("peername")
                if not peer:
                    return
                lan_ipv4(peer[0])
                raw = await reader.readline()
                if not raw.endswith(b"\n") or len(raw) > MAX_FRAME:
                    return
                request = json.loads(raw)
                if not isinstance(request, dict) or generation != self.generation:
                    return
                response = await self._route(request, writer, generation)
                frame = (
                    json.dumps(
                        response, separators=(",", ":"), ensure_ascii=False
                    ).encode()
                    + b"\n"
                )
                if len(frame) > MAX_FRAME:
                    return
                writer.write(frame)
                await writer.drain()
        except (BridgeFailure, OSError, TimeoutError, ValueError, RecursionError):
            pass
        finally:
            writer.close()
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await writer.wait_closed()

    async def _route(
        self, request: dict, writer: asyncio.StreamWriter, generation: int
    ) -> dict:
        key = request.get("key")
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            return {"error": "authorization_failed"}
        fingerprint = sha256(key.encode("ascii")).hexdigest()
        action = request.get("action")
        if action == "pair" and set(request) == {"action", "key"}:
            return await self._enroll(fingerprint, writer, generation)
        peer = self.saved.get("peer", {})
        if not compare_digest(fingerprint, peer.get("fingerprint", "")):
            return {"error": "authorization_failed"}
        self._expire()
        if action == "start" and set(request) == {"action", "key", "screen"}:
            return self._start(request["screen"])
        if (
            action == "start"
            and set(request) == {"action", "key", "screen", "editor"}
            and request["editor"] is True
        ):
            return self._start(request["screen"], editor=True)
        session = self.session
        if not session or request.get("session") != session.id:
            return {"error": "session_inactive"}
        common = {"action", "key", "session"}
        if action == "poll" and set(request) == common | {"screen"}:
            return self._poll(session, request["screen"])
        if action == "claim" and set(request) == common | {"job", "screen"}:
            return self._claim(request["job"], request["screen"])
        if action == "claim" and set(request) == common | {"job", "screen", "step"}:
            return self._claim(request["job"], request["screen"], request["step"])
        result_fields = common | {"job", "screen", "result"}
        if action == "result" and set(request) in (
            result_fields,
            result_fields | {"data"},
        ):
            return self._finish(
                session,
                request["job"],
                request["screen"],
                request["result"],
                request.get("data"),
            )
        if action == "stop" and set(request) == common | {"reason"}:
            reason = request["reason"]
            self.stop(
                reason
                if isinstance(reason, str) and reason in FAILURES
                else "pixel_stopped"
            )
            return {"ok": True}
        return {"error": "invalid_request"}

    async def _enroll(
        self,
        fingerprint: str,
        writer: asyncio.StreamWriter,
        generation: int,
    ) -> dict:
        async with self.lock:
            if (
                generation != self.generation
                or self.pairing is None
                or monotonic() >= self.pair_deadline
                or not compare_digest(self.pairing, fingerprint)
            ):
                return {"error": "pairing_rejected"}
            address, port = writer.get_extra_info("sockname")[:2]
            peer = {"address": address, "port": port, "fingerprint": fingerprint}
            self.pairing = None
            if self.pair_timer:
                self.pair_timer.cancel()
                self.pair_timer = None
            updated = {**self.saved, "peer": peer}
            try:
                await self.store.async_save(updated)
            except OSError:
                await self._close()
                self.error = "pairing_storage_failed"
                return {"error": self.error}
            self.saved = updated
            return {"ok": True}

    def _start(self, screen: object, *, editor: bool = False) -> dict:
        if self.session:
            return {"error": "session_exists"}
        if screen != "home":
            return {"error": "unexpected_screen"}
        now = monotonic()
        self.session = Session(
            secrets.token_hex(16), "home", now, now + SESSION_WINDOW, editor
        )
        self.error = None
        self.last = None
        return {"session": self.session.id, "ttl": SESSION_WINDOW}

    def _poll(self, session: Session, screen: object) -> dict:
        if not isinstance(screen, str) or screen not in SCREENS:
            self.stop("unexpected_screen")
            return {"error": "unexpected_screen"}
        session.screen = screen
        session.heartbeat = monotonic()
        job = self.job
        if not job:
            return {"ok": True}
        if job.state != "queued":
            self.stop("result_missing")
            return {"error": "session_inactive"}
        if screen != job.before:
            self.stop("stale_screen")
            return {"error": "stale_screen"}
        job.state = "delivered"
        message = {
            "job": job.id,
            "operation": job.operation,
            "before": job.before,
            "ttl": job.ends - monotonic(),
        }
        if job.arguments is not None:
            message["arguments"] = job.arguments
        return message

    def _claim(self, job_id: object, screen: object, step: object = None) -> dict:
        job = self.job
        if (
            not job
            or job.id != job_id
            or job.state not in {"delivered", "claimed"}
            or screen != job.before
            or job.claims == len(job.steps)
            or (job.steps[job.claims] if job.arguments is not None else None) != step
        ):
            self.stop("claim_rejected")
            return {"error": "claim_rejected"}
        job.state = "claimed"
        job.claims += 1
        return {"ok": True, "ttl": max(0, min(CLAIM_WINDOW, job.ends - monotonic()))}

    def _finish(
        self,
        session: Session,
        job_id: object,
        screen: object,
        result: object,
        data: object = None,
    ) -> dict:
        job = self.job
        if (
            not job
            or job.id != job_id
            or job.state == "queued"
            or job.claims != len(job.steps)
        ):
            self.stop("result_rejected")
            return {"error": "result_rejected"}
        if result != "verified" or screen != job.after:
            self.stop(
                result
                if isinstance(result, str) and result in FAILURES
                else "target_unverified"
            )
            return {"error": "target_unverified"}
        if job.operation == "inspect":
            valid = valid_projection(data, job.after, job.arguments)
        elif job.operation in EDITS:
            expected = {**job.arguments["before"], **job.arguments["changes"]}
            valid = (
                valid_projection(data, job.after, expected)
                and data["object"] == expected
            )
        else:
            valid = data is None
        if not valid:
            self.stop("target_unverified")
            return {"error": "target_unverified"}
        self.job = None
        session.screen = job.after
        session.heartbeat = monotonic()
        self.last = {
            "operation": job.operation,
            "result": "verified",
            "before": job.before,
            "after": job.after,
        }
        job.reply.set_result(
            {**self.last, "data": data} if data is not None else self.last
        )
        return {"ok": True}
