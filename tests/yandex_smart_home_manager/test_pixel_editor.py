"""Regression cases for Android 17 and the constrained editor contract."""

import os
import shlex
import subprocess
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
from test_pixel_executor import ui

from tools import yshm_pixel as pixel

DEVICE = "1" * 8 + "-1111-1111-1111-" + "1" * 12
HOUSE = "2" * 8 + "-2222-2222-2222-" + "2" * 12
ROOM = "3" * 8 + "-3333-3333-3333-" + "3" * 12
NEXT_HOUSE = "4" * 8 + "-4444-4444-4444-" + "4" * 12
NEXT_ROOM = "5" * 8 + "-5555-5555-5555-" + "5" * 12
DESTINATION = {
    "house_id": NEXT_HOUSE,
    "house": "Test House",
    "room_id": NEXT_ROOM,
    "room": "Test Room",
}
IDENTITY = {"id": DEVICE, "house_id": HOUSE}
CURRENT = {"house_id": HOUSE, "house": "House", "room_id": ROOM, "room": "Room"}
HOME17 = ("Мой дом", "Избранное", "Сценарии", "Каталог", "Обзор")


@pytest.mark.parametrize(
    ("power", "policy", "focus", "failure", "code"),
    [
        ("1", "showing=false", "chrome", "", 0),
        ("Awake", "mShowingLockscreen=false\ninputRestricted=false", "chrome", "", 0),
        ("0", "showing=false", "chrome", "", 20),
        ("10", "showing=false", "chrome", "", 20),
        ("Awake\nmWakefulness=1", "showing=false", "chrome", "", 20),
        ("Awake\nmWakefulness=0", "showing=false", "chrome", "", 20),
        ("1", "showing=false\ninputRestricted=true", "chrome", "", 20),
        ("1", "showing=false\nmShowingLockscreen=true", "chrome", "", 20),
        ("1", "showing=false\nshowing=unknown", "chrome", "", 20),
        ("1", "inputRestricted=false", "chrome", "", 20),
        ("1", "showing=false", "chrome", "power", 20),
        ("1", "showing=false", "chrome", "policy", 20),
        ("1", "showing=false", "chrome", "focus", 21),
        ("1", "showing=false", "chrome/duplicate", "", 21),
        ("1", "showing=false", "other", "", 21),
    ],
)
def test_android_window_checks_filter_large_dumps(
    tmp_path, power, policy, focus, failure, code
):
    dump = tmp_path / "fake-dumpsys"
    dump.write_text(
        """#!/bin/bash
case "$*" in
  power) seq 140000; printf 'mWakefulness=%s\n' "$POWER"; kind=power ;;
  'window policy') seq 140000; printf '%s\n' "$POLICY"; kind=policy ;;
  window)
    case "$FOCUS" in
      chrome*) printf 'mCurrentFocus=Window{f u0 com.android.chrome/.Main}\n' ;;
      other) printf 'mCurrentFocus=Window{f u0 dev.example/.Main}\n' ;;
    esac
    if [[ "$FOCUS" == */duplicate ]]; then printf 'mCurrentFocus=null\n'; fi
    kind=focus ;;
esac
[[ "$kind" != "$FAILURE" ]]
"""
    )
    dump.chmod(0o700)
    fragment = (
        pixel.WINDOW_CHECK.replace("/system/bin/dumpsys", shlex.quote(str(dump)))
        .replace("/system/bin/grep", "/usr/bin/grep")
        .replace("printf ", "/usr/bin/printf ")
    )
    result = subprocess.run(
        ["bash", "-c", fragment],
        check=False,
        capture_output=True,
        env={
            **os.environ,
            "POWER": power,
            "POLICY": policy,
            "FOCUS": focus,
            "FAILURE": failure,
        },
    )
    assert result.returncode == code, result.stderr


def test_android17_home_requires_exact_markers_and_still_prefers_scenarios():
    assert pixel.parse_ui(ui(HOME17)).name == "home"
    assert pixel.parse_ui(ui((*HOME17, "Создать сценарий"))).name == "scenarios"
    for names in (HOME17[:-1], (*HOME17, "Подтвердите вход")):
        with pytest.raises(pixel.Failure, match="unexpected_screen"):
            pixel.parse_ui(ui(names))


def node(parent, role, **attrs):
    return ElementTree.SubElement(
        parent,
        "node",
        {
            "package": pixel.PACKAGE,
            "class": role,
            "clickable": "false",
            **attrs,
        },
    )


def group(parent, name):
    return node(parent, "android.view.View", **{"content-desc": name})


def field(parent, name, value):
    return node(parent, "android.widget.TextView", text=f"{name}: {value}")


def button(parent, text, y, role="android.widget.Button", **attributes):
    return node(
        parent,
        role,
        text=text,
        enabled="true",
        clickable="true",
        bounds=f"[20,{y}][220,{y + 40}]",
        **attributes,
    )


def web(markers):
    root = ElementTree.fromstring(ui(markers))
    return root, node(root[0], "android.webkit.WebView")


def parse(root):
    return pixel.parse_ui(ElementTree.tostring(root, encoding="unicode"))


def location(parent, values):
    for key, label in (
        ("house_id", "ID дома"),
        ("house", "Дом"),
        ("room_id", "ID комнаты"),
        ("room", "Комната"),
    ):
        field(parent, label, values[key])


def device_screen(*, applied=False, selected=False, identity=DEVICE):
    root, page = web(
        ("Настройки устройства", "Об устройстве")
        if applied
        else ("Дома и комнаты", "Выбрать дом")
    )
    form = group(page, "Об устройстве" if applied else "Дома и комнаты")
    field(form, "ID устройства", identity)
    field(form, "Название", "Test Device")
    location(form, DESTINATION if applied else CURRENT)
    if not applied:
        target = group(form, "Доступное размещение")
        location(target, DESTINATION)
        button(target, "Выбрать размещение", 300)
        location(
            group(form, "Выбранное размещение"), DESTINATION if selected else CURRENT
        )
        button(form, "Сохранить", 500)
    # This field must never appear in the wire response.
    field(page, "Данные аккаунта", "fixture-account-private")
    return parse(root)


def scenario_screen(
    *,
    applied=False,
    enabled=True,
    draft_enabled=True,
    name="Test Scenario",
    draft_name="Test Scenario",
    focused=False,
):
    markers = (
        ("Редактировать сценарий", "Действия")
        if applied
        else ("Редактирование сценария", "Условия", "Действия")
    )
    root, page = web(markers)
    form = group(page, "Сценарий" if applied else "Редактирование сценария")
    field(form, "ID сценария", DEVICE)
    field(form, "Название", name)
    field(form, "ID дома", HOUSE)
    field(form, "Дом", "House")
    field(form, "Состояние", "Включён" if enabled else "Выключен")
    if applied:
        button(form, "Редактировать сценарий", 350)
    else:
        button(
            form,
            draft_name,
            300,
            "android.widget.EditText",
            **{"content-desc": "Название сценария", "focused": str(focused).lower()},
        )
        button(
            form,
            "Сценарий включён",
            400,
            "android.widget.Switch",
            checked=str(draft_enabled).lower(),
        )
        button(form, "Сохранить", 500)
    return parse(root)


def scenarios_page():
    root, page = web(("Сценарии", "Создать сценарий"))
    current = group(page, "Текущий дом")
    field(current, "Дом", "House")
    field(current, "ID дома", HOUSE)
    card = group(page, "Сценарий")
    field(card, "ID сценария", DEVICE)
    field(card, "Название", "Test Scenario")
    field(card, "ID дома", HOUSE)
    field(card, "Дом", "House")
    button(card, "Запустить сценарий", 300)
    button(card, "Открыть сценарий", 400)
    return root, page, card


def test_card_opening_proves_same_name_house_and_id_and_ignores_run():
    root, page, card = scenarios_page()
    arguments = {**IDENTITY, "name": "Test Scenario"}
    screen = parse(root)
    target = pixel.navigation_target(screen, "open_scenario", arguments)
    assert screen.click_point(target) == (120, 420)
    pixel.verify_navigation(scenario_screen(applied=True), "open_scenario", arguments)
    with pytest.raises(pixel.Failure, match="identity_mismatch"):
        pixel.navigation_target(screen, "open_scenario", {**arguments, "id": NEXT_ROOM})
    card[4].set("bounds", "[20,400][220,440]")
    overlapping = parse(root)
    with pytest.raises(pixel.Failure, match="ambiguous_control"):
        overlapping.click_point(
            pixel.navigation_target(overlapping, "open_scenario", arguments)
        )
    page.append(card)
    with pytest.raises(pixel.Failure, match="unsupported_markup"):
        pixel.navigation_target(parse(root), "open_scenario", arguments)


def test_projection_has_only_expected_fields_and_requires_identity():
    observed = pixel.projection(
        device_screen(),
        {
            **IDENTITY,
            "edit": "move_device",
            "target": {
                "house_id": NEXT_HOUSE,
                "room_id": NEXT_ROOM,
            },
        },
    )
    assert observed["object"] == {**CURRENT, "id": DEVICE, "name": "Test Device"}
    assert observed["destination"] == DESTINATION
    assert observed["write_ready"] is False
    assert "fixture-account-private" not in repr(observed)
    with pytest.raises(pixel.Failure, match="identity_mismatch"):
        pixel.projection(device_screen(), {**IDENTITY, "id": NEXT_HOUSE})
    with pytest.raises(pixel.Failure, match="unsupported_markup"):
        pixel.projection(
            pixel.parse_ui(ui(("Дома и комнаты", "Выбрать дом"))), IDENTITY
        )


def invoke(operation, source, changes, screens, *, revision=None):
    phone = Mock()
    phone.screen.side_effect = [source, *screens]
    channel = Mock()
    channel.request.return_value = {"ok": True, "ttl": 2}
    state = (
        pixel.device_state(source)
        if operation == "move_device"
        else pixel.scenario_state(source)
    )
    job = {
        "operation": operation,
        "job": "0" * 32,
        "before": source.name,
        "ttl": 25,
        "arguments": {
            "before": state,
            "changes": changes,
            "revision": revision or source.fingerprint.hex(),
        },
    }
    return (
        phone,
        channel,
        lambda: pixel.editor_job(
            phone, channel, "session", job, pixel.now_boot(), source
        ),
    )


@pytest.mark.parametrize(
    ("op", "source", "changes", "screens", "steps", "tap_count"),
    [
        (
            "move_device",
            device_screen(),
            DESTINATION,
            [device_screen(selected=True), device_screen(applied=True)],
            ["destination", "save"],
            2,
        ),
        (
            "set_scenario_enabled",
            scenario_screen(),
            {"enabled": False},
            [
                scenario_screen(draft_enabled=False),
                scenario_screen(applied=True, enabled=False),
            ],
            ["enabled", "save"],
            2,
        ),
        (
            "rename_scenario",
            scenario_screen(),
            {"name": "New Scenario"},
            [
                scenario_screen(focused=True),
                scenario_screen(draft_name="New Scenario", focused=True),
                scenario_screen(applied=True, name="New Scenario"),
            ],
            ["focus", "name", "save"],
            2,
        ),
    ],
)
def test_verified_profile_uses_ordered_claims_and_checks_committed_state(
    monkeypatch,
    op,
    source,
    changes,
    screens,
    steps,
    tap_count,
):
    monkeypatch.setattr(pixel, "VERIFIED_WRITE_FORMS", {op})
    phone, channel, run = invoke(op, source, changes, screens)
    run()
    assert phone.tap.call_count == tap_count
    assert phone.replace_focused_name.call_count == (op == "rename_scenario")
    calls = channel.request.call_args_list
    assert [call.kwargs["step"] for call in calls if call.args == ("claim",)] == steps
    assert calls[-1].args == ("result",)
    assert calls[-1].kwargs["result"] == "verified"


def test_unverified_or_stale_editor_does_not_claim_a_tap(monkeypatch):
    phone, channel, run = invoke("move_device", device_screen(), DESTINATION, [])
    with pytest.raises(pixel.Failure, match="write_form_unverified"):
        run()
    channel.request.assert_not_called()
    phone.tap.assert_not_called()
    monkeypatch.setattr(pixel, "VERIFIED_WRITE_FORMS", {"move_device"})
    phone, channel, run = invoke(
        "move_device", device_screen(), DESTINATION, [], revision="0" * 64
    )
    with pytest.raises(pixel.Failure, match="stale_screen"):
        run()
    channel.request.assert_not_called()
    phone.tap.assert_not_called()


def test_editor_refuses_to_save_unexpected_draft_or_verify_wrong_object(monkeypatch):
    monkeypatch.setattr(pixel, "VERIFIED_WRITE_FORMS", {"move_device"})
    phone, _, run = invoke(
        "move_device", device_screen(), DESTINATION, [device_screen()]
    )
    with pytest.raises(pixel.Failure, match="stale_screen"):
        run()
    assert phone.tap.call_count == 1
    phone, channel, run = invoke(
        "move_device",
        device_screen(),
        DESTINATION,
        [
            device_screen(selected=True),
            device_screen(applied=True, identity=NEXT_ROOM),
        ],
    )
    with pytest.raises(pixel.Failure, match="target_unverified"):
        run()
    assert phone.tap.call_count == 2
    assert all(call.args != ("result",) for call in channel.request.call_args_list)
