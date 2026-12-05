#!/usr/bin/env python3
"""Local Termux executor for the Yandex IoT pages in Chrome."""

import argparse
import fcntl
import json
import math
import os
import re
import secrets
import socket
import ssl
import stat
import subprocess
import time
from dataclasses import dataclass
from hashlib import sha256
from hmac import compare_digest
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from xml.etree import ElementTree

URL = "https://yandex.ru/iot/"
PACKAGE = "com.android.chrome"
MAX_FRAME = 2048
UI_LIMIT = 524288
LAN = tuple(
    IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
ACTIONS = {
    "open_scenarios": ("home", ("Сценарии",), "scenarios"),
    "open_device_settings": (
        "device",
        ("Настройки устройства", "Настройки"),
        "device_settings",
    ),
    "open_device_location": ("device_settings", ("Дома и комнаты",), "device_location"),
    "open_scenario_editor": (
        "scenario",
        ("Редактировать сценарий", "Редактировать"),
        "scenario_editor",
    ),
}
REJECT_LABELS = {
    "Войти",
    "Войти в Яндекс",
    "Подтвердите вход",
    "Введите пароль",
    "Я не робот",
    "Проверка безопасности",
    "Ваше подключение не защищено",
    "Небезопасно",
    "Открыть в приложении",
    "Разрешить",
    "Удалить устройство",
    "Удалить сценарий",
    "Отвязать устройство",
    "Выйти из аккаунта",
}
MODAL_CLASSES = {
    "android.app.Dialog",
    "android.app.AlertDialog",
    "android.widget.PopupWindow",
}
KEY = re.compile(r"[a-zA-Z0-9_-]{43}")
DIGEST = re.compile(r"[a-f0-9]{64}")
JOB_ID = re.compile(r"[a-f0-9]{32}")
BOUNDS = re.compile(r"\[(\d{1,5}),(\d{1,5})\]\[(\d{1,5}),(\d{1,5})\]")

# Only fixed shell fragments run under su. A visible, unlocked Chrome window
# is required both when dumping the UI and immediately before the input event.
WINDOW_CHECK = r"""
power=$(/system/bin/dumpsys power) || exit 20
printf '%s\n' "$power" | /system/bin/grep -Eq '^[[:space:]]*mWakefulness=Awake[[:space:]]*$' || exit 20
policy=$(/system/bin/dumpsys window policy) || exit 20
printf '%s\n' "$policy" | /system/bin/grep -Eq '^[[:space:]]*(showing|mShowingLockscreen)=false[[:space:]]*$' || exit 20
if printf '%s\n' "$policy" | /system/bin/grep -Eq '^[[:space:]]*(showing|mShowingLockscreen|inputRestricted)=true[[:space:]]*$'; then
    exit 20
fi
focus=$(/system/bin/dumpsys window | /system/bin/grep -E 'mCurrentFocus=Window\{') || exit 21
if printf '%s\n' "$focus" | /system/bin/grep -Evq 'mCurrentFocus=Window\{[^}]* u[0-9]+ com\.android\.chrome/'; then
    exit 21
fi
"""
DUMP_UI = (
    WINDOW_CHECK
    + r"""
umask 077
p=$(/system/bin/mktemp /data/local/tmp/yshm.XXXXXX) || exit 22
trap '/system/bin/rm -f -- "$p"' EXIT
/system/bin/uiautomator dump "$p" >/dev/null || exit 22
n=$(/system/bin/wc -c < "$p") || exit 22
[ "$n" -gt 0 ] && [ "$n" -le 524288 ] || exit 22
/system/bin/cat "$p"
"""
)
# Check the claim deadline inside su as well, even if its startup was delayed.
FRESH_CLAIM = r"""
IFS='. ' read -r sec frac unused < /proc/uptime || exit 23
[ "${#frac}" -eq 2 ] || exit 23
case "$sec$frac" in *[!0-9]*) exit 23 ;; esac
now=$((sec * 100 + 1$frac - 100))
"""


class Failure(Exception):
    """Report a fixed code only. UI output, auth data and raw errors stay local."""


def now_boot() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def lan_address(value: str) -> str:
    try:
        addr = IPv4Address(value)
    except (ValueError, TypeError):
        raise Failure("invalid_endpoint") from None
    if not any(addr in subnet for subnet in LAN):
        raise Failure("invalid_endpoint")
    return str(addr)


def safe_url(value: str) -> bool:
    """Accept only the native Chrome address display for the Yandex IoT origin."""
    if any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return False
    try:
        uri = urlsplit(value if "://" in value else "https://" + value)
        return (
            uri.scheme == "https"
            and uri.netloc in {"yandex.ru", "yandex.ru:443"}
            and (uri.path == "/iot" or uri.path.startswith("/iot/"))
            and not any(part in {".", ".."} for part in uri.path.split("/"))
            and "%" not in uri.path
            and "\\" not in value
        )
    except ValueError:
        return False


def labels(node: ElementTree.Element) -> set[str]:
    return {
        " ".join(node.get(field, "").split()) for field in ("text", "content-desc")
    } - {""}


@dataclass
class Screen:
    """Local ephemeral semantic snapshot."""

    name: str
    nodes: list[ElementTree.Element]
    parents: dict[ElementTree.Element, ElementTree.Element]
    fingerprint: bytes

    def target(self, expected: tuple[str, ...]) -> tuple[int, int]:
        matches = [node for node in self.nodes if labels(node) & set(expected)]
        if len(matches) != 1:
            raise Failure("ambiguous_control")
        label = matches[0]
        action = label
        if label.get("clickable") != "true":
            action = self.parents.get(label)
        if (
            action is None
            or action.get("clickable") != "true"
            or action.get("enabled") != "true"
            or action.get("focused") == "true"
            or action.get("class")
            not in {
                "android.widget.Button",
                "android.view.View",
                "android.widget.TextView",
            }
            or labels(action) - set(expected)
        ):
            raise Failure("ambiguous_control")
        match = BOUNDS.fullmatch(action.get("bounds", ""))
        marker = BOUNDS.fullmatch(label.get("bounds", ""))
        if not match or not marker:
            raise Failure("ambiguous_control")
        x1, y1, x2, y2 = map(int, match.groups())
        a, b, c, d = map(int, marker.groups())
        if not (
            0 <= x1 <= a < c <= x2 <= 10000
            and 0 <= y1 <= b < d <= y2 <= 10000
            and 1 <= x2 - x1 <= 3000
            and 1 <= y2 - y1 <= 400
        ):
            raise Failure("ambiguous_control")
        return (a + c) // 2, (b + d) // 2


def parse_ui(payload: str) -> Screen:
    """Project the current page locally and refuse unknown or ambiguous screens."""
    if len(payload) > UI_LIMIT or "<!DOCTYPE" in payload or "<!ENTITY" in payload:
        raise Failure("unsafe_page")
    try:
        tree = ElementTree.fromstring(payload)
    except (ElementTree.ParseError, RecursionError):
        raise Failure("unsafe_page") from None
    if tree.tag != "hierarchy":
        raise Failure("unsafe_page")
    nodes = list(tree.iter("node"))
    if (
        not nodes
        or len(nodes) > 4000
        or any(node.get("package") != PACKAGE for node in nodes)
    ):
        raise Failure("chrome_unavailable")
    address = [n for n in nodes if n.get("resource-id") == f"{PACKAGE}:id/url_bar"]
    if (
        len(address) != 1
        or address[0].get("class") != "android.widget.EditText"
        or address[0].get("focused") == "true"
        or not safe_url(address[0].get("text", ""))
    ):
        raise Failure("unsafe_page")
    if any(
        n.get("class") in MODAL_CLASSES or n.get("password") == "true" for n in nodes
    ):
        raise Failure("unexpected_screen")
    found = {value for node in nodes for value in labels(node)}
    if found & REJECT_LABELS:
        raise Failure("unexpected_screen")

    if "Дома и комнаты" in found and (
        {"Выбрать дом", "Выбрать комнату", "Создать комнату"} & found
    ):
        name = "device_location"
    elif "Дома и комнаты" in found and (
        {"Переименовать", "Имя устройства", "Название устройства"} & found
    ):
        name = "device_settings"
    elif "Редактирование сценария" in found and {"Условия", "Действия"} <= found:
        name = "scenario_editor"
    elif "Редактировать сценарий" in found and (
        {"Запустить сценарий", "Условия", "Действия"} & found
    ):
        name = "scenario"
    elif "Настройки устройства" in found and (
        {"Об устройстве", "Характеристики", "Созданные сценарии", "Дома и комнаты"}
        & found
    ):
        name = "device"
    elif "Сценарии" in found and (
        bool({"Создать сценарий", "Добавить сценарий"} & found)
        or any(
            "Сценарии" in labels(node) and node.get("selected") == "true"
            for node in nodes
        )
    ):
        name = "scenarios"
    elif {"Устройства", "Сценарии"} <= found:
        name = "home"
    else:
        raise Failure("unexpected_screen")
    return Screen(
        name,
        nodes,
        {child: parent for parent in nodes for child in parent if child.tag == "node"},
        sha256(payload.encode()).digest(),
    )


class Phone:
    """Run only the documented local Android operations."""

    @staticmethod
    def _root(command: str, timeout: float) -> str:
        if timeout <= 0:
            raise Failure("claim_expired")
        try:
            result = subprocess.run(
                ["su", "-c", command],
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=min(timeout, 30),
            )
        except subprocess.TimeoutExpired:
            raise Failure("target_unverified") from None
        except (OSError, UnicodeError):
            raise Failure("chrome_unavailable") from None
        errors = {
            20: "screen_locked",
            21: "chrome_unavailable",
            22: "unsafe_page",
            23: "claim_expired",
        }
        if result.returncode or result.stderr.strip():
            raise Failure(errors.get(result.returncode, "tap_failed"))
        return result.stdout

    def open(self) -> None:
        """Open only the fixed Yandex page after the local script has started."""
        try:
            subprocess.run(
                ["termux-open-url", URL],
                check=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=10,
            )
        except (subprocess.SubprocessError, OSError):
            raise Failure("chrome_unavailable") from None

    def screen(self, timeout: float = 12) -> Screen:
        return parse_ui(self._root(DUMP_UI, timeout))

    def tap(self, target: tuple[int, int], expires: float) -> None:
        x, y = target
        if (
            type(x) is not int
            or type(y) is not int
            or not (0 <= x < 10000 and 0 <= y < 10000)
        ):
            raise Failure("ambiguous_control")
        remaining = expires - now_boot()
        max_tick = int(expires * 100)
        self._root(
            WINDOW_CHECK
            + FRESH_CLAIM
            + f'[ "$now" -lt {max_tick:d} ] || exit 23\n/system/bin/input tap {x:d} {y:d}',
            remaining,
        )


class PinnedChannel:
    """Send framed RPC only after checking HA's TLS certificate fingerprint."""

    def __init__(self, address: str, port: int, pin: str, key: str) -> None:
        self.address = lan_address(address)
        if type(port) is not int or not 1024 <= port <= 65535:
            raise Failure("invalid_endpoint")
        if not isinstance(pin, str) or not DIGEST.fullmatch(pin):
            raise Failure("invalid_endpoint")
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise Failure("local_error")
        self.port = port
        self.pin = pin
        self._key = key
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._context.minimum_version = ssl.TLSVersion.TLSv1_3
        # The certificate itself is pinned out of band. No bytes of the frame,
        # including the authentication key, are sent until the pin matches.
        self._context.check_hostname = False
        self._context.verify_mode = ssl.CERT_NONE

    def request(self, action: str, **fields: object) -> dict:
        if action not in {"pair", "start", "poll", "claim", "result", "stop"}:
            raise Failure("local_error")
        raw = (
            json.dumps(
                {"action": action, "key": self._key, **fields}, separators=(",", ":")
            ).encode()
            + b"\n"
        )
        if len(raw) > MAX_FRAME:
            raise Failure("protocol_error")
        try:
            with (
                socket.create_connection((self.address, self.port), timeout=3) as sock,
                self._context.wrap_socket(sock, server_hostname=self.address) as tls,
            ):
                cert = tls.getpeercert(binary_form=True)
                if not cert or not compare_digest(sha256(cert).hexdigest(), self.pin):
                    raise Failure("wrong_tls_peer")
                tls.sendall(raw)
                with tls.makefile("rb") as stream:
                    frame = stream.readline(MAX_FRAME + 1)
        except OSError:
            raise Failure("ha_unavailable") from None
        if len(frame) > MAX_FRAME or not frame.endswith(b"\n"):
            raise Failure("protocol_error")
        try:
            result = json.loads(frame)
        except (ValueError, RecursionError):
            raise Failure("protocol_error") from None
        if not isinstance(result, dict):
            raise Failure("protocol_error")
        if "error" in result:
            allowed = {
                "authorization_failed",
                "pairing_rejected",
                "pairing_storage_failed",
                "session_exists",
                "session_inactive",
                "unexpected_screen",
                "stale_screen",
                "claim_rejected",
                "result_rejected",
                "target_unverified",
            }
            error = result["error"]
            raise Failure(
                error
                if isinstance(error, str) and error in allowed
                else "protocol_error"
            )
        return result


def expiry(response: dict, sent_at: float, maximum: float) -> float:
    ttl = response.get("ttl")
    if (
        type(ttl) not in {int, float}
        or not math.isfinite(ttl)
        or not 0 < ttl <= maximum
    ):
        raise Failure("protocol_error")
    # Start of request is conservative with respect to the server's reply time.
    ends = sent_at + ttl
    if now_boot() >= ends:
        raise Failure("claim_expired")
    return ends


def navigate(
    phone: Phone,
    channel: PinnedChannel,
    session: str,
    job: dict,
    sent_at: float,
    anchor: Screen,
) -> None:
    """Use a fresh screen, single-use claim, and separately verified postcondition."""
    operation = job.get("operation")
    job_id = job.get("job")
    if (
        set(job) != {"job", "operation", "before", "ttl"}
        or not isinstance(operation, str)
        or operation not in ACTIONS
        or not isinstance(job_id, str)
        or not JOB_ID.fullmatch(job_id)
    ):
        raise Failure("protocol_error")
    end = expiry(job, sent_at, 25)
    source, target_labels, target_screen = ACTIONS[operation]
    try:
        screen = phone.screen(timeout=min(12, end - now_boot()))
        if (
            job.get("before") != source
            or screen.name != source
            or not compare_digest(screen.fingerprint, anchor.fingerprint)
        ):
            raise Failure("stale_screen")
        coordinates = screen.target(target_labels)
        claim_sent = now_boot()
        claim = channel.request(
            "claim", session=session, job=job_id, screen=screen.name
        )
        if claim.get("ok") is not True:
            raise Failure("protocol_error")
        phone.tap(coordinates, min(end, expiry(claim, claim_sent, 3)))
        while now_boot() < end:
            observed = phone.screen(timeout=min(10, end - now_boot()))
            if observed.name == target_screen:
                reply = channel.request(
                    "result",
                    session=session,
                    job=job_id,
                    screen=target_screen,
                    result="verified",
                )
                if reply.get("ok") is not True:
                    raise Failure("protocol_error")
                return
            if observed.name != source:
                raise Failure("unexpected_screen")
            time.sleep(0.25)
        raise Failure("target_unverified")
    except Failure as error:
        # The authenticated stop path cancels the job and records its safe code.
        with_best_effort_stop(channel, session, str(error))
        raise


def with_best_effort_stop(channel: PinnedChannel, session: str, reason: str) -> None:
    try:
        channel.request("stop", session=session, reason=reason)
    except Failure:
        pass


def run_session(phone: Phone, channel: PinnedChannel) -> None:
    """Open and verify Chrome before admitting any HA command."""
    phone.open()
    ready_by = now_boot() + 15
    while True:
        try:
            screen = phone.screen(timeout=min(8, ready_by - now_boot()))
            if screen.name != "home":
                raise Failure("unexpected_screen")
            break
        except Failure as error:
            if (
                str(error) not in {"chrome_unavailable", "unsafe_page"}
                or now_boot() >= ready_by
            ):
                raise
            time.sleep(0.4)
    start_sent = now_boot()
    start = channel.request("start", screen=screen.name)
    session = start.get("session")
    if not isinstance(session, str) or not JOB_ID.fullmatch(session):
        raise Failure("protocol_error")
    deadline = expiry(start, start_sent, 300)
    reason = "pixel_stopped"
    try:
        while now_boot() < deadline:
            screen = phone.screen(timeout=min(12, deadline - now_boot()))
            sent_at = now_boot()
            if sent_at >= deadline:
                return
            reply = channel.request("poll", session=session, screen=screen.name)
            if "job" in reply:
                navigate(phone, channel, session, reply, sent_at, screen)
            elif reply.get("ok") is not True:
                raise Failure("protocol_error")
            time.sleep(1.0)
    except Failure as error:
        reason = str(error)
        raise
    finally:
        with_best_effort_stop(channel, session, reason)


def write_state(folder: Path, state: dict) -> None:
    """Write the Pixel's bearer only inside its private Termux directory."""
    temporary = None
    try:
        with NamedTemporaryFile(
            mode="w", dir=folder, encoding="utf-8", delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(state, file, separators=(",", ":"))
        temporary.replace(folder / "peer.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_state(folder: Path) -> dict:
    with os.fdopen(
        os.open(folder / "peer.json", os.O_RDONLY | os.O_NOFOLLOW), encoding="utf-8"
    ) as file:
        metadata = os.fstat(file.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
            raise Failure("unsafe_state_file")
        state = json.loads(file.read(2048))
    if not isinstance(state, dict) or set(state) != {"address", "port", "pin", "key"}:
        raise Failure("invalid_state_file")
    return state


def pair(folder: Path) -> None:
    key = secrets.token_urlsafe(32)
    print("Откройте настройки Yandex Smart Home Manager → Сопрячь Pixel.")
    print("Отпечаток Pixel:", sha256(key.encode("ascii")).hexdigest(), flush=True)
    ticket = (
        input("Вставьте строку с адресом и отпечатком из HA: ").strip().lower().split()
    )
    if len(ticket) != 2:
        raise Failure("invalid_endpoint")
    endpoint, pin = ticket
    address, separator, port = endpoint.rpartition(":")
    if separator != ":" or not port.isascii() or not port.isdecimal() or len(port) > 5:
        raise Failure("invalid_endpoint")
    state = {"address": address, "port": int(port), "pin": pin, "key": key}
    channel = PinnedChannel(**state)
    response = channel.request("pair")
    if response.get("ok") is not True:
        raise Failure("pairing_rejected")
    write_state(folder, state)
    print("Сопряжение завершено.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pair", "run"))
    args = parser.parse_args()
    folder = Path.home() / ".config" / "yshm-pixel"
    try:
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        if folder.is_symlink() or folder.stat().st_mode & 0o077:
            raise Failure("unsafe_state_directory")
        descriptor = os.open(
            folder / "session.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Failure("local_session_exists") from None
            if args.action == "pair":
                pair(folder)
            else:
                print(
                    "Локальный сеанс до пяти минут. Для остановки переключитесь в Termux или нажмите Ctrl+C.",
                    flush=True,
                )
                run_session(Phone(), PinnedChannel(**read_state(folder)))
    except KeyboardInterrupt:
        return 0
    except Failure as error:
        print("Канал остановлен.", str(error))
        return 1
    except (OSError, ValueError, RecursionError, EOFError):
        print("Канал остановлен. local_error")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
