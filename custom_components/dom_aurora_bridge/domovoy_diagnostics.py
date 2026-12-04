"""Opt-in, read-only station diagnostics for DOM Aurora Bridge."""

import asyncio
from datetime import datetime, timezone
import ipaddress
import json
import logging
import math
from pathlib import Path
import re
import time
from typing import NamedTuple

from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError, Unauthorized

_AUDIT = logging.getLogger(f"{__name__}.audit")
_DOMAIN = "dom_aurora_bridge"
_SERVICES = ("domovoy_status", "domovoy_diagnostic")
_PROFILES = frozenset(
    {"health", "wakeword_config", "activation_summary", "playback_correlation"}
)
_LIMIT = 4096
_TIMEOUT = 8
_INTERVAL = 5
_SCHEMA = 1
_FAILURES = {
    "unavailable": {"station_not_configured", "ssh_unavailable", "timeout",
                    "process_unavailable", "file_unavailable", "state_unavailable",
                    "settings_state_mismatch"},
    "unsupported": {"unverified_release", "no_correlation_source", "unexpected_channel"},
    "error": {"invalid_target", "invalid_response", "invalid_station_config",
              "ambiguous_process", "invalid_file", "invalid_station_state", "rate_limited"},
}
_ENVELOPE = {"schema_version", "profile", "status", "checked_at"}
_CHANNELS = {"vqe_0", "vqe_1", "raw"}


class Target(NamedTuple):
    host: str
    port: int
    user: str
    directory: Path


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _json(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_pairs)


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _number(value, low, high):
    return type(value) in (float, int) and low <= value <= high


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value
    ):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _validate_data(profile, data):
    """Validate all fields before allowing any content into HA."""
    if not isinstance(data, dict):
        return False
    if profile == "health":
        return (
            data.keys() == {"wakeword_version", "quasar_bridge_version",
                            "wakeword_processes", "quasar_bridge_processes",
                            "station_utc_offset_seconds"}
            and data["wakeword_version"] == "0.4.1"
            and data["quasar_bridge_version"] == "0.8.2"
            and _integer(data["wakeword_processes"], 0, 65535)
            and _integer(data["quasar_bridge_processes"], 0, 65535)
            and _integer(data["station_utc_offset_seconds"], -86400, 86400)
        )
    if profile == "wakeword_config":
        return (
            data.keys() == {"source", "wakeword_version", "enabled", "configured_dry_run",
                            "channel", "configured_gain", "sensitivity", "model_threshold",
                            "effective_threshold", "current_score"}
            and data["source"] == "wakeword_state_and_settings"
            and data["wakeword_version"] == "0.4.1"
            and type(data["enabled"]) is bool
            and type(data["configured_dry_run"]) is bool
            and isinstance(data["channel"], str)
            and data["channel"] in _CHANNELS
            and _number(data["configured_gain"], 0, 65536)
            and _number(data["sensitivity"], -0.3, 0.3)
            and _number(data["model_threshold"], 0, 1)
            and _number(data["current_score"], 0, 1)
            and _number(data["effective_threshold"], 0.05, 0.99)
            and math.isclose(
                data["effective_threshold"],
                min(0.99, max(0.05, data["model_threshold"] - data["sensitivity"])),
                abs_tol=0.000001,
            )
        )
    if profile == "activation_summary":
        if (
            data.keys() != {"source", "wakeword_version", "recent_local_detections",
                            "domovoy_detections", "alice_action_planned", "buffer_full",
                            "first_at", "last_at"}
            or data["source"] != "wakeword_recent_buffer"
            or data["wakeword_version"] != "0.4.1"
            or not _integer(data["recent_local_detections"], 0, 20)
            or not _integer(data["domovoy_detections"], 0, data["recent_local_detections"])
            or not _integer(data["alice_action_planned"], 0, data["recent_local_detections"])
            or data["buffer_full"] is not (data["recent_local_detections"] == 20)
        ):
            return False
        if data["recent_local_detections"] == 0:
            return data["first_at"] is None and data["last_at"] is None
        return (
            _timestamp(data["first_at"]) and _timestamp(data["last_at"])
            and data["first_at"] <= data["last_at"]
        )
    return False


def _station_response(raw, profile):
    reply = _json(raw)
    if (
        not isinstance(reply, dict)
        or type(reply.get("schema_version")) is not int
        or reply["schema_version"] != _SCHEMA
        or reply.get("profile") != profile
        or not _timestamp(reply.get("checked_at"))
    ):
        raise ValueError("Invalid station response")
    status = reply.get("status")
    if status == "ok" and reply.keys() == _ENVELOPE | {"data"}:
        if _validate_data(profile, reply["data"]):
            return reply
    if isinstance(status, str) and reply.keys() == _ENVELOPE | {"reason"}:
        reason = reply["reason"]
        if isinstance(reason, str) and reason in _FAILURES.get(status, ()):
            return reply
    raise ValueError("Invalid station response")


def _load_target(directory):
    try:
        with (directory / "target.json").open("rb") as config:
            raw = config.read(_LIMIT + 1)
    except FileNotFoundError:
        return None, "station_not_configured"
    except OSError:
        return None, "invalid_target"
    try:
        if len(raw) > _LIMIT:
            raise ValueError("Oversized target")
        target = _json(raw)
        if not isinstance(target, dict) or target.keys() != {"host", "port", "user"}:
            raise ValueError("Invalid target schema")
        host, port, user = target["host"], target["port"], target["user"]
        if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:-]{0,252}", host):
            raise ValueError("Invalid station hostname")
        if ":" in host:
            ipaddress.IPv6Address(host)
        if not _integer(port, 1, 65535):
            raise ValueError("Invalid station port")
        if not isinstance(user, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
            raise ValueError("Invalid station account")
        return Target(host, port, user, directory), None
    except (ValueError, RecursionError):
        return None, "invalid_target"


def _ssh_args(target, profile):
    if profile not in _PROFILES:
        raise ValueError("Invalid diagnostics profile")
    return (
        "/usr/bin/ssh", "-F", "/dev/null", "-T",
        "-o", "BatchMode=yes", "-o", "PreferredAuthentications=publickey",
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
        "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", f'UserKnownHostsFile="{target.directory / "known_hosts"}"',
        "-o", "ClearAllForwardings=yes", "-o", "ConnectionAttempts=1",
        "-o", "ConnectTimeout=4", "-i", str(target.directory / "id_ed25519"),
        "-p", str(target.port), "-l", target.user, "--",
        target.host, f"domovoy-{profile}",
    )


async def _query(target, profile):
    process = None
    try:
        async with asyncio.timeout(_TIMEOUT):
            process = await asyncio.create_subprocess_exec(
                *_ssh_args(target, profile),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await process.stdout.readexactly(_LIMIT + 1)
            except asyncio.IncompleteReadError as end:
                if await process.wait():
                    return {"status": "unavailable", "reason": "ssh_unavailable"}
                reply = _station_response(end.partial, profile)
                reply["station_checked_at"] = reply.pop("checked_at")
                return reply
            return {"status": "error", "reason": "invalid_response"}
    except TimeoutError:
        return {"status": "unavailable", "reason": "timeout"}
    except OSError:
        return {"status": "unavailable", "reason": "ssh_unavailable"}
    except (ValueError, RecursionError):
        return {"status": "error", "reason": "invalid_response"}
    finally:
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        if process is not None:
            # Discard any pending data after cancellation or an oversized reply.
            while await process.stdout.read(_LIMIT):
                pass
            await process.wait()


async def async_register_domovoy_diagnostics(hass):
    """Register once during Bridge setup. Return a callback for unloading."""
    target, target_problem = await hass.async_add_executor_job(
        _load_target, Path(hass.config.path(".domovoy_diagnostics"))
    )
    if any(hass.services.has_service(_DOMAIN, name) for name in _SERVICES):
        raise RuntimeError("Domovoy diagnostics services already registered")
    previous_level = _AUDIT.level
    _AUDIT.setLevel(logging.INFO)
    next_request = 0.0
    next_rejection_log = 0.0
    in_flight = False

    def audit_rejection(reason):
        nonlocal next_rejection_log
        now = time.monotonic()
        if now >= next_rejection_log:
            next_rejection_log = now + _INTERVAL
            _AUDIT.info("Domovoy diagnostics rejected %s", reason)

    async def handle(call):
        nonlocal next_request, in_flight
        user_id = call.context.user_id
        user = await hass.auth.async_get_user(user_id) if user_id else None
        if user is None or not user.is_active or not user.is_admin:
            audit_rejection("unauthorized")
            raise Unauthorized

        if call.service == "domovoy_status" and not call.data:
            profile = "health"
        elif call.service == "domovoy_diagnostic" and call.data.keys() == {"profile"}:
            profile = call.data["profile"]
        else:
            profile = None
        if not isinstance(profile, str) or profile not in _PROFILES:
            audit_rejection("invalid_parameters")
            raise ServiceValidationError("Invalid Domovoy diagnostics parameters")

        now = time.monotonic()
        if in_flight or now < next_request:
            audit_rejection("rate_limited")
            result = {"status": "error", "reason": "rate_limited"}
        elif target is None:
            next_request = now + _INTERVAL
            status = "unavailable" if target_problem == "station_not_configured" else "error"
            result = {"status": status, "reason": target_problem}
        else:
            next_request = now + _INTERVAL
            in_flight = True
            try:
                result = await _query(target, profile)
            finally:
                in_flight = False

        if result.get("reason") != "rate_limited":
            _AUDIT.info("Domovoy diagnostics %s %s %s", profile, result["status"],
                        result.get("reason", "completed"))
        return {
            "schema_version": _SCHEMA,
            "profile": profile,
            "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **result,
        }

    for name in _SERVICES:
        hass.services.async_register(_DOMAIN, name, handle, supports_response=SupportsResponse.ONLY)

    def unregister():
        for name in _SERVICES:
            hass.services.async_remove(_DOMAIN, name)
        _AUDIT.setLevel(previous_level)

    return unregister
