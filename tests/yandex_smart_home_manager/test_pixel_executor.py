"""Exercise the Pixel executor with synthetic Android accessibility trees."""

import subprocess
from hashlib import sha256
from unittest.mock import MagicMock
from xml.etree import ElementTree

import pytest

from tools import yshm_pixel as pixel


def ui(labels, *, url="yandex.ru/iot/", extra=(), package=pixel.PACKAGE):
    """Create a small Chrome-like hierarchy without account data."""
    root = ElementTree.Element("hierarchy")
    top = ElementTree.SubElement(
        root, "node", {"package": package, "class": "android.widget.FrameLayout"}
    )
    ElementTree.SubElement(
        top,
        "node",
        {
            "package": package,
            "resource-id": f"{package}:id/url_bar",
            "class": "android.widget.EditText",
            "text": url,
            "focused": "false",
        },
    )
    for index, name in enumerate(labels):
        y = 100 + 50 * index
        ElementTree.SubElement(
            top,
            "node",
            {
                "package": package,
                "class": "android.widget.Button",
                "text": name,
                "bounds": f"[20,{y}][220,{y + 40}]",
                "enabled": "true",
                "clickable": "true",
            },
        )
    for node in extra:
        ElementTree.SubElement(top, "node", {"package": package, **node})
    return ElementTree.tostring(root, encoding="unicode")


HOME = ("Устройства", "Сценарии")
SCENARIOS = ("Устройства", "Сценарии", "Создать сценарий")


def test_scenario_transition_is_semantic_and_requires_its_own_screen():
    assert pixel.parse_ui(ui(HOME)).name == "home"
    assert pixel.parse_ui(ui(HOME)).target(("Сценарии",)) == (120, 170)
    assert pixel.parse_ui(ui(SCENARIOS)).name == "scenarios"
    assert (
        pixel.parse_ui(
            ui(("Сценарии", "Редактирование сценария", "Условия", "Действия"))
        ).name
        == "scenario_editor"
    )


@pytest.mark.parametrize(
    "labels,target,expected",
    [
        (("Настройки устройства", "Об устройстве"), "Настройки устройства", "device"),
        (("Переименовать", "Дома и комнаты"), "Дома и комнаты", "device_settings"),
        (("Дома и комнаты", "Выбрать дом", "Сохранить"), None, "device_location"),
        (
            ("Запустить сценарий", "Редактировать сценарий"),
            "Редактировать сценарий",
            "scenario",
        ),
    ],
)
def test_verified_read_only_forms(labels, target, expected):
    screen = pixel.parse_ui(ui(labels))
    assert screen.name == expected
    if target:
        assert screen.target((target,))[0] == 120


@pytest.mark.parametrize(
    "url",
    [
        "https://yandex.ru.evil/iot/",
        "https://yandex.ru@evil.invalid/iot/",
        "https://yandex.ru/mail",
        "http://yandex.ru/iot/",
        "https://yandex.ru/iot-bad",
        "https://yandex.ru/iot/../mail",
        "https://yandex.ru:444/iot/",
        "https://yandex.ru/iot/%2e%2e/",
        "https://yandex.ru\n/iot/",
    ],
)
def test_untrusted_or_noncanonical_urls_are_rejected(url):
    with pytest.raises(pixel.Failure, match="unsafe_page"):
        pixel.parse_ui(ui(HOME, url=url))


@pytest.mark.parametrize(
    "payload,error",
    [
        (ui(HOME, package="other.app"), "chrome_unavailable"),
        (ui((*HOME, "Войти")), "unexpected_screen"),
        (ui((*HOME, "Я не робот")), "unexpected_screen"),
        (ui(HOME, extra=[{"class": "android.app.Dialog"}]), "unexpected_screen"),
        (ui(HOME, extra=[{"package": "com.android.systemui"}]), "chrome_unavailable"),
        (
            ui(HOME, extra=[{"resource-id": "com.android.chrome:id/url_bar"}]),
            "unsafe_page",
        ),
        (ui(("Сценарии",)), "unexpected_screen"),
        ('<!DOCTYPE hierarchy [<!ENTITY x "no">]><hierarchy/>', "unsafe_page"),
    ],
)
def test_incomplete_screen_overlays_and_unknown_apps_fail_closed(payload, error):
    with pytest.raises(pixel.Failure, match=error):
        pixel.parse_ui(payload)


def test_duplicate_named_controls_do_not_produce_coordinates():
    with pytest.raises(pixel.Failure, match="ambiguous_control"):
        pixel.parse_ui(ui((*HOME, "Сценарии"))).target(("Сценарии",))


def test_root_launch_has_detached_io_and_only_local_integer_tap(monkeypatch):
    commands = []

    def run(args, **kwargs):
        commands.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(pixel.subprocess, "run", run)
    monkeypatch.setattr(pixel, "now_boot", lambda: 10.0)
    phone = pixel.Phone()
    phone.open()
    phone.tap((120, 170), 12.0)
    assert commands[0][0] == ["termux-open-url", pixel.URL]
    assert commands[1][0][0:2] == ["su", "-c"]
    assert commands[1][0][2].endswith("/system/bin/input tap 120 170")
    assert "/proc/uptime" in commands[1][0][2]
    assert "mCurrentFocus" in commands[1][0][2]
    assert commands[1][1]["stdin"] == subprocess.DEVNULL
    assert commands[1][1]["capture_output"]
    assert "shell" not in commands[1][1]
    with pytest.raises(pixel.Failure, match="ambiguous_control"):
        phone.tap(("5; bad", 170), 12.0)
    assert len(commands) == 2


def test_bad_tls_pin_sends_no_bearer_or_payload(monkeypatch):
    context = MagicMock()
    encrypted = context.wrap_socket.return_value.__enter__.return_value
    encrypted.getpeercert.return_value = b"wrong peer certificate"
    monkeypatch.setattr(pixel.ssl, "SSLContext", lambda _protocol: context)
    monkeypatch.setattr(pixel.socket, "create_connection", MagicMock())
    secret = "A" * 43
    pin = sha256(b"expected certificate").hexdigest()
    channel = pixel.PinnedChannel("192.168.254.1", 8914, pin, secret)
    with pytest.raises(pixel.Failure, match="wrong_tls_peer") as error:
        channel.request("pair")
    assert secret not in repr(error.value)
    encrypted.sendall.assert_not_called()


def synthetic_job(operation="open_scenarios"):
    return {"job": "1" * 32, "operation": operation, "before": "home", "ttl": 21}


def test_only_allowlisted_remote_actions_reach_the_phone():
    phone = MagicMock()
    channel = MagicMock()
    with pytest.raises(pixel.Failure, match="protocol_error"):
        pixel.navigate(
            phone,
            channel,
            "fixture",
            synthetic_job("su -c false"),
            pixel.now_boot(),
            pixel.parse_ui(ui(HOME)),
        )
    phone.screen.assert_not_called()
    phone.tap.assert_not_called()
    channel.request.assert_not_called()


def test_stale_screen_with_valid_job_never_taps():
    phone = MagicMock()
    phone.screen.return_value = pixel.parse_ui(ui(SCENARIOS))
    channel = MagicMock()
    with pytest.raises(pixel.Failure, match="stale_screen"):
        pixel.navigate(
            phone,
            channel,
            "fixture",
            synthetic_job(),
            pixel.now_boot(),
            pixel.parse_ui(ui(HOME)),
        )
    phone.tap.assert_not_called()
    channel.request.assert_called_once_with(
        "stop", session="fixture", reason="stale_screen"
    )


def test_tap_success_alone_does_not_confirm_a_transition():
    phone = MagicMock()
    phone.screen.side_effect = [
        pixel.parse_ui(ui(HOME)),
        pixel.parse_ui(ui(("Настройки устройства", "Об устройстве"))),
    ]
    channel = MagicMock()
    channel.request.return_value = {"ok": True, "ttl": 2}
    with pytest.raises(pixel.Failure, match="unexpected_screen"):
        pixel.navigate(
            phone,
            channel,
            "fixture",
            synthetic_job(),
            pixel.now_boot(),
            pixel.parse_ui(ui(HOME)),
        )
    assert phone.tap.call_count == 1
    assert [call.args[0] for call in channel.request.call_args_list] == [
        "claim",
        "stop",
    ]


def test_expired_claim_is_not_executed():
    phone = MagicMock()
    phone.screen.return_value = pixel.parse_ui(ui(HOME))
    channel = MagicMock()
    channel.request.return_value = {"ok": True, "ttl": 0}
    with pytest.raises(pixel.Failure, match="protocol_error"):
        pixel.navigate(
            phone,
            channel,
            "fixture",
            synthetic_job(),
            pixel.now_boot(),
            pixel.parse_ui(ui(HOME)),
        )
    phone.tap.assert_not_called()


def test_remote_coordinates_are_ignored_by_rejecting_the_whole_frame():
    phone = MagicMock()
    with pytest.raises(pixel.Failure, match="protocol_error"):
        pixel.navigate(
            phone,
            MagicMock(),
            "fixture",
            {**synthetic_job(), "x": 200, "y": 350},
            pixel.now_boot(),
            pixel.parse_ui(ui(HOME)),
        )
    phone.tap.assert_not_called()


def test_changed_card_in_same_screen_category_is_rejected():
    phone = MagicMock()
    phone.screen.return_value = pixel.parse_ui(ui((*HOME, "Synthetic different home")))
    channel = MagicMock()
    with pytest.raises(pixel.Failure, match="stale_screen"):
        pixel.navigate(
            phone,
            channel,
            "fixture",
            synthetic_job(),
            pixel.now_boot(),
            pixel.parse_ui(ui((*HOME, "Synthetic original home"))),
        )
    phone.tap.assert_not_called()
