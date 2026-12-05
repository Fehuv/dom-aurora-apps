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
from unicodedata import category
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
OBJECT_ID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
RENAME = re.compile(r"[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*")
BOUNDS = re.compile(r"\[(\d{1,5}),(\d{1,5})\]\[(\d{1,5}),(\d{1,5})\]")
DETAILS = {
    "device": "Об устройстве",
    "device_settings": "Настройки устройства",
    "device_location": "Дома и комнаты",
    "scenario": "Сценарий",
    "scenario_editor": "Редактирование сценария",
}
SELECTIONS = {
    "select_house": ("houses", "Дом", "Выбрать дом", "home"),
    "open_device": ("home", "Устройство", "Открыть устройство", "device"),
    "open_scenario": ("scenarios", "Сценарий", "Открыть сценарий", "scenario"),
}
EDITS = {
    "move_device": ("device_location", "device", ("destination", "save")),
    "set_scenario_enabled": ("scenario_editor", "scenario", ("enabled", "save")),
    "rename_scenario": ("scenario_editor", "scenario", ("focus", "name", "save")),
}
EDITOR_LINKS = {
    "open_device_settings": ("device", "Настройки устройства", "device_settings"),
    "open_device_location": ("device_settings", "Дома и комнаты", "device_location"),
    "open_scenario_editor": ("scenario", "Редактировать сценарий", "scenario_editor"),
}
# Only profiles verified on the live Yandex forms belong here. The candidate
# contract below is covered by fixtures and cannot authorize a production write.
VERIFIED_WRITE_FORMS: frozenset[str] = frozenset()

# Only fixed shell fragments run under su. A visible, unlocked Chrome window
# is required both when dumping the UI and immediately before the input event.
WINDOW_CHECK = r"""
set -o pipefail || exit 20
nl='
'
power=$(/system/bin/dumpsys power | /system/bin/grep -E '^[[:space:]]*mWakefulness=') || exit 20
case "$power" in *"$nl"*) exit 20 ;; esac
printf '%s\n' "$power" | /system/bin/grep -Ex '[[:blank:]]*mWakefulness=(Awake|1)[[:blank:]]*' >/dev/null || exit 20
policy=$(/system/bin/dumpsys window policy | /system/bin/grep -E '^[[:space:]]*(showing|mShowingLockscreen|inputRestricted)=') || exit 20
printf '%s\n' "$policy" | /system/bin/grep -Ex '[[:blank:]]*(showing|mShowingLockscreen)=false[[:blank:]]*' >/dev/null || exit 20
if printf '%s\n' "$policy" | /system/bin/grep -Evx '[[:blank:]]*(showing|mShowingLockscreen|inputRestricted)=false[[:blank:]]*' >/dev/null; then
    exit 20
elif [ "$?" -ne 1 ]; then
    exit 20
fi
focus=$(/system/bin/dumpsys window | /system/bin/grep -E 'mCurrentFocus=') || exit 21
case "$focus" in *"$nl"*) exit 21 ;; esac
printf '%s\n' "$focus" | /system/bin/grep -E 'mCurrentFocus=Window\{[^}]* u[0-9]+ com\.android\.chrome/' >/dev/null || exit 21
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


def visible_value(value: str) -> str:
    if (
        not value
        or len(value.encode()) > 96
        or any(category(c)[0] == "C" for c in value)
    ):
        raise Failure("unsupported_markup")
    return value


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
        return self.point(action, label)

    @staticmethod
    def point(
        action: ElementTree.Element, label: ElementTree.Element
    ) -> tuple[int, int]:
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

    def web(self) -> ElementTree.Element:
        return only(n for n in self.nodes if n.get("class") == "android.webkit.WebView")

    def section(self, name: str) -> ElementTree.Element:
        return only(sections(self.web(), name))

    def click_point(self, control: ElementTree.Element) -> tuple[int, int]:
        x, y = self.point(control, control)
        for node in self.nodes:
            if node is control or node.get("clickable") != "true":
                continue
            bounds = BOUNDS.fullmatch(node.get("bounds", ""))
            if bounds:
                left, top, right, bottom = map(int, bounds.groups())
                if left <= x < right and top <= y < bottom:
                    raise Failure("ambiguous_control")
        return x, y


def only(nodes):
    matches = list(nodes)
    if len(matches) != 1:
        raise Failure("unsupported_markup")
    return matches[0]


def sections(parent: ElementTree.Element, name: str):
    return (
        node
        for node in parent.iter("node")
        if node is not parent
        and node.get("class") == "android.view.View"
        and node.get("content-desc") == name
        and node.get("clickable") == "false"
    )


def field(parent: ElementTree.Element, name: str, *, identifier=False) -> str:
    prefix = f"{name}: "
    node = only(
        n
        for n in parent
        if n.get("class") == "android.widget.TextView"
        and n.get("clickable") == "false"
        and n.get("text", "").startswith(prefix)
    )
    value = visible_value(node.get("text")[len(prefix) :])
    if identifier and not OBJECT_ID.fullmatch(value):
        raise Failure("unsupported_markup")
    return value


def control(parent: ElementTree.Element, name: str, role="android.widget.Button"):
    node = only(
        n
        for n in parent
        if (
            n.get("content-desc") == name
            if role == "android.widget.EditText"
            else labels(n) == {name}
        )
    )
    if (
        node.get("class") != role
        or node.get("clickable") != "true"
        or node.get("enabled") != "true"
        or any(
            n is not node and n.get("clickable") == "true" for n in node.iter("node")
        )
    ):
        raise Failure("ambiguous_control")
    return node


def location(parent: ElementTree.Element) -> dict:
    return {
        "house_id": field(parent, "ID дома", identifier=True),
        "house": field(parent, "Дом"),
        "room_id": field(parent, "ID комнаты", identifier=True),
        "room": field(parent, "Комната"),
    }


def identity(parent: ElementTree.Element, kind: str) -> dict:
    return {
        "id": field(parent, f"ID {kind}", identifier=True),
        "name": field(parent, "Название"),
        "house_id": field(parent, "ID дома", identifier=True),
        "house": field(parent, "Дом"),
    }


def device_state(screen: Screen) -> dict:
    parent = screen.section(DETAILS[screen.name])
    return {
        **identity(parent, "устройства"),
        "room_id": field(parent, "ID комнаты", identifier=True),
        "room": field(parent, "Комната"),
    }


def scenario_state(screen: Screen) -> dict:
    parent = screen.section(DETAILS[screen.name])
    status = field(parent, "Состояние")
    if status not in {"Включён", "Выключен"}:
        raise Failure("unsupported_markup")
    return {**identity(parent, "сценария"), "enabled": status == "Включён"}


def destination(screen: Screen, house_id: str, room_id: str) -> ElementTree.Element:
    parent = screen.section(DETAILS["device_location"])
    return only(
        row
        for row in sections(parent, "Доступное размещение")
        if location(row)["house_id"] == house_id and location(row)["room_id"] == room_id
    )


def projection(screen: Screen, arguments: dict) -> dict:
    if screen.name not in DETAILS:
        raise Failure("unexpected_screen")
    device = screen.name.startswith("device")
    state = device_state(screen) if device else scenario_state(screen)
    if state["id"] != arguments["id"] or state["house_id"] != arguments["house_id"]:
        raise Failure("identity_mismatch")
    observed = {"object": state, "revision": screen.fingerprint.hex()}
    if "edit" in arguments:
        observed["write_ready"] = arguments["edit"] in VERIFIED_WRITE_FORMS
    if "target" in arguments:
        if screen.name != "device_location":
            raise Failure("unexpected_screen")
        target = arguments["target"]
        observed["destination"] = location(
            destination(screen, target["house_id"], target["room_id"])
        )
    return observed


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
    elif "Выбор дома" in found and any(
        node.get("content-desc") == "Выбор дома"
        and node.get("class") == "android.view.View"
        for node in nodes
    ):
        name = "houses"
    elif "Сценарии" in found and (
        bool({"Создать сценарий", "Добавить сценарий"} & found)
        or any(
            "Сценарии" in labels(node) and node.get("selected") == "true"
            for node in nodes
        )
    ):
        name = "scenarios"
    elif {"Устройства", "Сценарии"} <= found or {
        "Мой дом",
        "Избранное",
        "Сценарии",
        "Каталог",
        "Обзор",
    } <= found:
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
        self._input(f"tap {x:d} {y:d}", expires)

    def replace_focused_name(self, value: str, expires: float) -> None:
        # AOSP input text has limited KeyCharacterMap coverage. This grammar
        # uses only portable keys and cannot encode shell or Android escapes.
        if not RENAME.fullmatch(value) or len(value) > 48:
            raise Failure("unsupported_name_input")
        self._input(
            "keycombination 113 29 || exit 24\n"
            + WINDOW_CHECK
            + FRESH_CLAIM
            + f'[ "$now" -lt {int(expires * 100):d} ] || exit 23\n'
            + "/system/bin/input text "
            + value.replace(" ", "%s"),
            expires,
        )

    def _input(self, command: str, expires: float) -> None:
        remaining = expires - now_boot()
        max_tick = int(expires * 100)
        self._root(
            WINDOW_CHECK
            + FRESH_CLAIM
            + f'[ "$now" -lt {max_tick:d} ] || exit 23\n/system/bin/input {command}',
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
                {"action": action, "key": self._key, **fields},
                separators=(",", ":"),
                ensure_ascii=False,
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


def navigation_target(screen: Screen, operation: str, arguments: dict):
    if operation == "go_home":
        return control(screen.web(), "Мой дом")
    if operation == "open_houses":
        return control(screen.section("Текущий дом"), "Выбрать дом")
    if operation in EDITOR_LINKS:
        source, label, _ = EDITOR_LINKS[operation]
        if screen.name != source:
            raise Failure("unexpected_screen")
        verify_navigation(screen, operation, arguments)
        return control(screen.section(DETAILS[source]), label)
    source, section, label, _ = SELECTIONS[operation]
    if screen.name != source:
        raise Failure("unexpected_screen")
    rows = sections(screen.web(), section)
    if operation == "select_house":
        row = only(row for row in rows if field(row, "Дом") == arguments["name"])
        if field(row, "ID дома", identifier=True) != arguments["house_id"]:
            raise Failure("identity_mismatch")
    else:
        current = screen.section("Текущий дом")
        if field(current, "ID дома", identifier=True) != arguments["house_id"]:
            raise Failure("identity_mismatch")
        kind = "устройства" if operation == "open_device" else "сценария"
        row = only(row for row in rows if field(row, "Название") == arguments["name"])
        candidate = identity(row, kind)
        if any(
            candidate[key] != arguments[key] for key in ("id", "house_id")
        ) or candidate["house"] != field(current, "Дом"):
            raise Failure("identity_mismatch")
    return control(row, label)


def verify_navigation(screen: Screen, operation: str, arguments: dict) -> None:
    if operation == "select_house":
        house = screen.section("Текущий дом")
        if (
            field(house, "Дом") != arguments["name"]
            or field(house, "ID дома", identifier=True) != arguments["house_id"]
        ):
            raise Failure("identity_mismatch")
    elif operation in SELECTIONS or operation in EDITOR_LINKS:
        kind = "устройства" if screen.name.startswith("device") else "сценария"
        result = identity(screen.section(DETAILS[screen.name]), kind)
        if any(
            result[key] != arguments[key]
            for key in ("id", "name", "house_id")
            if key in arguments
        ):
            raise Failure("identity_mismatch")


def draft(screen: Screen, operation: str) -> dict:
    form = screen.section(DETAILS[screen.name])
    if operation == "move_device":
        return location(only(sections(form, "Выбранное размещение")))
    name = control(form, "Название сценария", "android.widget.EditText")
    enabled = control(form, "Сценарий включён", "android.widget.Switch")
    if enabled.get("checked") not in {"true", "false"}:
        raise Failure("unsupported_markup")
    return {
        "name": visible_value(name.get("text", "")),
        "enabled": enabled.get("checked") == "true",
    }


def scenario_name_control(form: ElementTree.Element) -> ElementTree.Element:
    return control(form, "Название сценария", "android.widget.EditText")


def verify_draft(screen: Screen, operation: str, before: dict, changes: dict) -> None:
    if (
        device_state(screen) if operation == "move_device" else scenario_state(screen)
    ) != before:
        raise Failure("stale_screen")
    current = draft(screen, operation)
    if current != {key: changes.get(key, before[key]) for key in current}:
        raise Failure("stale_screen")


def editor_job(
    phone: Phone,
    channel: PinnedChannel,
    session: str,
    job: dict,
    sent_at: float,
    anchor: Screen,
) -> None:
    operation = job["operation"]
    job_id = job["job"]
    arguments = job["arguments"]
    if (
        not isinstance(job_id, str)
        or not JOB_ID.fullmatch(job_id)
        or not isinstance(arguments, dict)
        or not isinstance(operation, str)
        or operation
        not in {*SELECTIONS, *EDITOR_LINKS, *EDITS, "inspect", "go_home", "open_houses"}
    ):
        raise Failure("protocol_error")
    end = expiry(job, sent_at, 25)

    def read() -> Screen:
        return phone.screen(timeout=min(10, end - now_boot()))

    def claim(step: str, screen: Screen) -> float:
        sent = now_boot()
        reply = channel.request(
            "claim", session=session, job=job_id, screen=screen.name, step=step
        )
        if reply.get("ok") is not True:
            raise Failure("protocol_error")
        return min(end, expiry(reply, sent, 3))

    def finish(screen: Screen, **fields: object) -> None:
        reply = channel.request(
            "result",
            session=session,
            job=job_id,
            screen=screen.name,
            result="verified",
            **fields,
        )
        if reply.get("ok") is not True:
            raise Failure("protocol_error")

    screen = read()
    if screen.name != job["before"] or not compare_digest(
        screen.fingerprint, anchor.fingerprint
    ):
        raise Failure("stale_screen")

    if operation == "inspect":
        finish(screen, data=projection(screen, arguments))
        return

    if operation not in EDITS:
        if operation in SELECTIONS:
            expected = SELECTIONS[operation][3]
        elif operation in EDITOR_LINKS:
            expected = EDITOR_LINKS[operation][2]
        else:
            expected = "home" if operation == "go_home" else "houses"
        button = navigation_target(screen, operation, arguments)
        phone.tap(screen.click_point(button), claim("navigate", screen))
        observed = observe_transition(read, end, screen.name, expected)
        verify_navigation(observed, operation, arguments)
        finish(observed)
        return

    source, expected, steps = EDITS[operation]
    if operation not in VERIFIED_WRITE_FORMS:
        raise Failure("write_form_unverified")
    before, changes = arguments["before"], arguments["changes"]
    if screen.name != source or not compare_digest(
        screen.fingerprint.hex(), arguments["revision"]
    ):
        raise Failure("stale_screen")
    if operation == "rename_scenario" and not RENAME.fullmatch(changes["name"]):
        raise Failure("unsupported_name_input")
    verify_draft(screen, operation, before, {})
    for step in steps:
        form = screen.section(DETAILS[source])
        if step == "destination":
            row = destination(screen, changes["house_id"], changes["room_id"])
            if location(row) != changes:
                raise Failure("stale_screen")
            button = control(row, "Выбрать размещение")
        elif step == "enabled":
            button = control(form, "Сценарий включён", "android.widget.Switch")
        elif step == "focus":
            button = scenario_name_control(form)
        elif step == "name":
            if scenario_name_control(form).get("focused") != "true":
                raise Failure("ambiguous_control")
            phone.replace_focused_name(changes["name"], claim(step, screen))
            screen = read()
            continue
        else:
            verify_draft(screen, operation, before, changes)
            button = control(form, "Сохранить")
        phone.tap(screen.click_point(button), claim(step, screen))
        if step != "save":
            screen = read()
            if screen.name != source:
                raise Failure("unexpected_screen")
            verify_draft(screen, operation, before, {} if step == "focus" else changes)

    observed = observe_transition(read, end, source, expected)
    state = (
        device_state(observed)
        if operation == "move_device"
        else scenario_state(observed)
    )
    if state != {**before, **changes}:
        raise Failure("target_unverified")
    finish(observed, data={"object": state, "revision": observed.fingerprint.hex()})


def observe_transition(read, end: float, source: str, expected: str) -> Screen:
    while now_boot() < end:
        screen = read()
        if screen.name == expected:
            return screen
        if screen.name != source:
            raise Failure("unexpected_screen")
        time.sleep(0.25)
    raise Failure("target_unverified")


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
    try:
        start = channel.request("start", screen=screen.name, editor=True)
    except Failure as error:
        if str(error) != "session_inactive":
            raise
        # HA 0.1.1 rejects the extension. The original interaction still works.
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
                if set(reply) == {"job", "operation", "before", "ttl", "arguments"}:
                    editor_job(phone, channel, session, reply, sent_at, screen)
                else:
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
