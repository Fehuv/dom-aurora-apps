// Replays installed Lovelace modules offline from a private local snapshot.
import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import path from "node:path";
import {createRequire} from "node:module";
import test from "node:test";

const sources = process.env.AURORA_LIVE_RESOURCES;
const baseline = process.env.AURORA_TEST_BASELINE === "1";
const engine = process.env.AURORA_BROWSER_ENGINE || "chromium";
const powerUi = process.env.AURORA_POWER_UI === "1";
const hardwareUi = powerUi || process.env.AURORA_HARDWARE_UI === "1";
const cardTag = process.env.AURORA_CARD_KIND === "panel"
  ? "aurora-palace-universal-tv-v19" : "aurora-palace-tv-tile-v1";
const require = createRequire(import.meta.url);

test(cardTag + " retains the active remote and never queues clicks", {skip: !sources}, async () => {
  const playwright = require(process.env.AURORA_PLAYWRIGHT || "playwright");
  const browser = await playwright[engine].launch(engine === "chromium" && process.env.AURORA_CHROMIUM
    ? {executablePath: process.env.AURORA_CHROMIUM} : {});
  try {
    const model = engine === "webkit" ? "iPhone 13" : "Pixel 7";
    const {defaultBrowserType, ...device} = playwright.devices[model];
    const page = await browser.newPage({...device, viewport: {width: 390, height: 570}});
    await page.route("**/*", route => {
      if (hardwareUi && route.request().url().startsWith("https://www.youtube.com/embed/")) {
        return route.fulfill({contentType: "text/html; charset=utf-8", body: '<meta charset="utf-8"><body style="margin:0;display:grid;place-items:center;height:100vh;background:#18364c;color:white;font:17px sans-serif"><span>Тестовый плеер YouTube &#9654; 0:30</span></body>'});
      }
      return route.abort();
    });
    await page.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><main></main>');
    if (hardwareUi) await page.evaluate(() => {
      customElements.define("ha-icon", class extends HTMLElement {
        connectedCallback() {
          if (this.getAttribute("icon") === "mdi:power") this.textContent = "⏻";
        }
      });
    });
    const load = name => readFile(path.join(sources, name), "utf8");
    const powerBase = powerUi ? await load("candidate.js") : null;
    const bluetoothSlug = process.env.AURORA_TEST_APP_SLUG ||
      powerBase?.match(/,"([a-z0-9_]+)"\)\);$/m)?.[1] || "fixture_aurora_bt_remote";
    const v13 = await load("r58.js");
    const roomCode = await load("r50.js");
    const ids = [...roomCode.matchAll(/'(media_player\.[a-z0-9_]+)'/g)].map(match => match[1]);
    const screens = [...v13.matchAll(/'(switch\.[a-z0-9_]+)'/g)].map(match => match[1]);
    const nativeRemotes = [...v13.matchAll(/'(remote\.[a-z0-9_]+)'/g)].map(match => match[1]);
    assert.ok(ids.length >= 5 && screens.length === 3 && nativeRemotes.length === 2);
    for (const index of [45, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 58, 59, 60, 61, 63, 64]) {
      let content = await load("r" + index + ".js");
      if (index === 64 && powerUi && baseline) content = powerBase;
      else if (index === 64 && !baseline) {
        if (process.env.AURORA_CANDIDATE) content = await readFile(process.env.AURORA_CANDIDATE, "utf8");
        else if (powerUi) {
          const {preparePowerUpdate} = await import("../lovelace/prepare-palace-power-update.mjs");
          content = preparePowerUpdate(powerBase).source;
        } else if (hardwareUi) {
          const {prepareHardwareUpdate} = await import("../lovelace/prepare-palace-hardware-update.mjs");
          content = prepareHardwareUpdate(content, bluetoothSlug).source;
        } else {
          const {prepareRemoteUpdate} = await import("../lovelace/prepare-palace-remote-update.mjs");
          content = prepareRemoteUpdate(content, v13).source;
        }
      }
      await page.addScriptTag({type: "module", content});
    }
    await page.addScriptTag({type: "module", content: await load("tile.js")});
    await page.evaluate(async ({tag, kitchen, bedroom, screen, bedroomRemote, hardwareUi}) => {
      await customElements.whenDefined(tag);
      const keys = ["up", "down", "left", "right", "ok", "back", "home", "menu",
        "volume_up", "volume_down", "mute", "play_pause", "next", "previous"];
      const remote = "remote.fixture_aurora";
      const media = "media_player.fixture_media";
      const entity = (entity_id, state, attributes = {}) => ({entity_id, state, attributes});
      const card = document.createElement(tag);
      card.setConfig({allow_commands: true, tv_entity: kitchen, youtube_entity: media, hid_remote_entity: remote});
      const commands = [];
      const pending = [];
      const hass = {
        user: {id: "viewer", is_admin: false},
        states: {
          [kitchen]: entity(kitchen, "on", {supported_features: 2436, volume_level: 0.23,
            source_list: Array.from({length: 36}, (_, i) => "Приложение " + (i + 1))}),
          [bedroom]: entity(bedroom, "on", {supported_features: 16437, volume_level: 0.3}),
          [screen]: entity(screen, "on"),
          [bedroomRemote]: entity(bedroomRemote, "on"),
          [media]: entity(media, "playing", {media_title: "Фильм", media_content_id: "abcdefghijk",
            media_duration: 600, media_position: 30}),
          [remote]: entity(remote, "on", {ready_keys: keys, volume_step_available: true}),
        },
        panels: {app: {component_name: "app", url_path: "app"}},
        services: {aurora_bt_remote: {send_key: {}}},
        callService: (...args) => {
          const fixture = window.fixture;
          if (fixture?.hardwareUi && args[0] === "switch") {
            fixture.screenCalls.push(args);
            if (fixture.screenError) {
              return Promise.reject({code: "home_assistant_error", message: "This device has no granted way to switch its screen off. Fixture private details."});
            }
          }
          commands.push(args);
          if (args[0] !== "aurora_bt_remote") return Promise.resolve();
          return new Promise((resolve, reject) => pending.push({resolve, reject}));
        },
        callWS: async message => {
          const f = window.fixture;
          if (!f.hardwareUi) throw new Error("Unexpected WebSocket request");
          f.ws.push(message.type);
          if (message.type === "supervisor/ingress/info" && f.ingress) {
            const info = {slug: message.slug, state: "started", ingress: true, ingress_url: "/api/hassio_ingress/fixture/", version: "0.4.0"};
            if (f.deferIngress) return new Promise((resolve, reject) => { f.finishIngress = success => success ? resolve(info) : reject(new Error("private")); });
            return info;
          }
          throw {code: "unauthorized"};
        },
      };
      card.hass = hass;
      document.querySelector("main").append(card);
      window.fixture = {
        card, commands, pending, keys, remote, media, screen, hardwareUi, screenError: false, ingress: false, ws: [], screenCalls: [],
        update(id, state, attrs) {
          const old = card._h.states[id];
          card.hass = {...card._h, states: {...card._h.states, [id]: {...old, state,
            attributes: {...old.attributes, ...attrs}}}};
        },
        button(label) {
          return [...card.shadowRoot.querySelectorAll(".tv14remote button")]
            .find(button => button.getAttribute("aria-label") === label || button.textContent.trim() === label);
        },
      };
      card.showYoutube();
    }, {tag: cardTag, kitchen: ids[0], bedroom: ids[1], screen: screens[0], bedroomRemote: nativeRemotes[1], hardwareUi});

    await page.evaluate(() => {
      const f = window.fixture, c = f.card, d = c.ytDialog;
      const up = f.button("Вверх");
      f.retained = up;
      up.focus();
      d.scrollTop = 45;
      f.scroll = d.scrollTop;
      f.position = up.getBoundingClientRect().top;
      f.update(f.media, "paused", {media_title: "Длинное название новой передачи ".repeat(10),
        media_content_id: "abcdefghijl", app_name: "Видео"});
    });
    assert.deepEqual(await page.evaluate(() => {
      const f = window.fixture, c = f.card;
      return [f.button("Вверх") === f.retained, c.shadowRoot.activeElement === f.retained,
        Math.abs(c.ytDialog.scrollTop - f.scroll) < 2,
        Math.abs(f.retained.getBoundingClientRect().top - f.position) < 2,
        c.shadowRoot.querySelector(".tv14-now strong").textContent.startsWith("Длинное название"),
        c.shadowRoot.querySelector(".tv3status span:last-child").textContent === "Видео · Пауза"];
    }), [true, true, true, true, true, true]);

    assert.equal(await page.evaluate(() => window.fixture.button("OK").disabled), false);
    assert.equal(await page.evaluate(() => window.fixture.button("Bluetooth").hidden), true);
    await page.evaluate(() => {
      const f = window.fixture;
      f.button("Вверх").addEventListener("pointerdown", () => {
        f.update(f.media, "playing", {media_title: "Метаданные во время касания"});
        f.update(f.screen, "off", {});
      }, {once: true});
    });
    await page.getByRole("button", {name: "Вверх", exact: true}).tap();
    await page.evaluate(() => window.fixture.button("OK").click());
    assert.match(await page.locator(".tv14-feedback").textContent(), /ещё выполняется/);
    assert.equal(await page.evaluate(() => window.fixture.button("Вниз").disabled), false);
    assert.deepEqual(await page.evaluate(() => window.fixture.commands), [["aurora_bt_remote", "send_key", {command: "up"}]]);

    await page.evaluate(() => {
      const f = window.fixture;
      f.update(f.screen, "on", {});
      f.update(f.remote, "off", {ready_keys: [], volume_step_available: false});
    });
    assert.match(await page.locator(".tv14-feedback").textContent(), /ещё выполняется/);
    assert.equal(await page.evaluate(() => window.fixture.button("Вверх").disabled), true);
    await page.evaluate(() => {
      const f = window.fixture;
      f.pending.shift().reject(new Error("fixture reply lost"));
    });
    assert.match(await page.locator(".tv14-feedback").textContent(), /Проверьте результат/);
    await page.evaluate(() => {
      const f = window.fixture;
      f.update(f.remote, "on", {ready_keys: ["up", "down"], volume_step_available: true});
      f.button("Звук +").click();
      f.card.selectRoom(1);
      f.pending.shift().resolve();
    });
    assert.deepEqual(await page.evaluate(() => window.fixture.commands), [
      ["aurora_bt_remote", "send_key", {command: "up"}],
      ["aurora_bt_remote", "send_key", {command: "volume_step_up"}],
    ]);
    assert.doesNotMatch(await page.locator(".tv14-feedback").textContent(), /Команда отправлена/);
    await page.evaluate(() => window.fixture.button("Вверх").click());
    assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
      ["remote", "send_command", {command: "DPAD_UP"}, {entity_id: nativeRemotes[1]}]);

    await page.evaluate(() => {
      const f = window.fixture, c = f.card;
      c.selectRoom(0);
      c.ytDialog.close();
    });
    await page.waitForFunction(() => !window.fixture.card.modal.firstElementChild);
    await page.evaluate(() => {
      const f = window.fixture, c = f.card;
      c.hass = {...c._h, user: {id: "admin", is_admin: true}};
      c.showYoutube();
      c.modal.querySelector('.modal-tabs button[data-room="0"]').focus();
      f.update(f.screen, "off", f.hardwareUi ? {can_sleep: false, sleep_method: null} : {});
      f.tabFocused = c.shadowRoot.activeElement?.dataset.room === "0";
      f.button("Экран").click();
    });
    assert.equal(await page.evaluate(() => window.fixture.button("Bluetooth").hidden), false);
    assert.equal(await page.evaluate(() => window.fixture.tabFocused), true);
    assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
      ["switch", "turn_on", {}, {entity_id: screens[0]}, ...(hardwareUi && (!baseline || powerUi) ? [false] : [])]);
    if (hardwareUi) await verifyHardwareUi(page, engine, bluetoothSlug);
    if (powerUi) await verifyLocalPowerUi(page, nativeRemotes[1]);
  } finally {
    await browser.close();
  }
});


async function verifyHardwareUi(page, engine, bluetoothSlug) {
  const artifactDir = process.env.AURORA_BROWSER_SCREENSHOTS;
  const shot = async name => {
    if (artifactDir) await page.locator("dialog.yt-preview").screenshot({
      path: path.join(artifactDir, engine + "-" + name + ".jpg"), type: "jpeg", quality: 90, scale: "css",
    });
  };

  const highlight = await page.evaluate(() => {
    const style = getComputedStyle(window.fixture.button("Вверх"));
    return [style.webkitTapHighlightColor, style.borderRadius];
  });
  assert.deepEqual(highlight, ["rgba(0, 0, 0, 0)", "50%"]);
  await page.evaluate(() => {
    const f = window.fixture;
    const up = f.button("Вверх");
    up.addEventListener("pointerdown", () => {
      f.pressed = {matches: up.matches(":active"), shadow: getComputedStyle(up).boxShadow};
    }, {once: true});
  });
  await page.getByRole("button", {name: "Вверх", exact: true}).tap();
  assert.match(await page.evaluate(() => window.fixture.pressed.shadow), /inset/);
  assert.equal(await page.evaluate(() => {
    const button = window.fixture.button("Вверх");
    const flash = button.querySelector(".tv4flash");
    return flash?.offsetParent === button && getComputedStyle(button).overflowX === "hidden";
  }), true);
  await page.evaluate(() => window.fixture.pending.shift().resolve());
  await page.keyboard.press("Tab");
  assert.ok(await page.evaluate(() => {
    const card = window.fixture.card;
    const down = window.fixture.button("Вниз");
    down.focus();
    const style = getComputedStyle(down);
    return card.shadowRoot.activeElement === down && down.matches(":focus-visible") &&
      (style.outlineStyle !== "none" || style.boxShadow !== "none");
  }));
  await page.evaluate(() => {
    const f = window.fixture;
    f.update(f.remote, "on", {ready_keys: f.keys});
  });
  if (artifactDir) {
    await page.setViewportSize({width: 390, height: 820});
    await page.evaluate(() => { window.fixture.card.ytDialog.scrollTop = 0; });
    await shot("remote");
    await page.setViewportSize({width: 390, height: 570});
  }

  await page.evaluate(() => {
    const f = window.fixture;
    const state = f.card._h.states[f.remote];
    f.update(f.remote, "on", {ready_keys: [...new Set([...state.attributes.ready_keys, "menu"])]});
    f.button("Меню (HID)").click();
  });
  assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
    ["aurora_bt_remote", "send_key", {command: "menu"}]);
  await page.evaluate(() => window.fixture.pending.shift().resolve());
  assert.match(await page.locator(".tv14-feedback").textContent(), /Проверьте реакцию на ТВ/);

  await page.evaluate(() => {
    const f = window.fixture;
    f.beforeScreenCount = f.screenCalls.length;
    f.update(f.screen, "on", {sleep_method: null});
    f.button("Экран").click();
  });
  assert.match(await page.locator(".tv14-feedback").textContent(), /PiPup.*разрешение/i);
  assert.equal(await page.evaluate(() => window.fixture.screenCalls.length - window.fixture.beforeScreenCount), 0);
  await page.evaluate(() => {
    const f = window.fixture;
    f.screenError = true;
    f.update(f.screen, "on", {can_sleep: true, sleep_method: null});
    f.button("Экран").click();
  });
  assert.match(await page.locator(".tv14-feedback").textContent(), /PiPup.*разрешение/i);
  assert.doesNotMatch(await page.locator(".tv14-feedback").textContent(), /Fixture private/);
  assert.equal(await page.evaluate(() => window.fixture.screenCalls.at(-1)[4]), false);

  await page.evaluate(() => window.fixture.button("Bluetooth").click());
  assert.match(await page.locator(".tv14-feedback").textContent(), /панель Bluetooth недоступна/i);
  assert.equal(await page.evaluate(() => window.fixture.card.ytDialog.open), true);
  assert.equal(await page.evaluate(() => window.fixture.ws.at(-1)), "supervisor/ingress/info");
  await page.evaluate(() => {
    const f = window.fixture;
    f.ingress = true;
    f.card.auroraNavigateToApp = path => { f.navigation = path; };
    f.button("Bluetooth").click();
  });
  assert.deepEqual(await page.evaluate(() => [window.fixture.navigation, window.fixture.ws]),
    ["/app/" + bluetoothSlug, ["supervisor/ingress/info", "supervisor/ingress/info"]]);
  for (const [newUser, success] of [[{id: "other-admin", is_admin: true}, true], [{id: "viewer", is_admin: false}, false]]) {
    await page.evaluate(({newUser, success}) => {
      const f = window.fixture, c = f.card;
      f.deferIngress = true;
      f.navigation = null;
      c.remoteSession.feedback = "Сохранённый статус";
      f.button("Bluetooth").click();
      c.hass = {...c._h, user: newUser};
      f.finishIngress(success);
    }, {newUser, success});
    await page.waitForFunction(() => !window.fixture.card.auroraBluetoothPending);
    assert.deepEqual(await page.evaluate(() => [window.fixture.navigation, window.fixture.card.remoteSession.feedback]),
      [null, "Сохранённый статус"]);
  }
  assert.equal(await page.evaluate(() => window.fixture.button("Bluetooth").hidden), true);

  await page.getByRole("button", {name: "Приложения", exact: true}).tap();
  const back = page.locator("dialog.yt-preview .d-head").getByRole("button", {name: "Пульт", exact: true});
  assert.equal(await back.isVisible(), true);
  assert.ok(await page.evaluate(() => {
    const d = window.fixture.card.ytDialog;
    d.style.setProperty("--safe-area-inset-bottom", "34px");
    d.scrollTop = d.scrollHeight;
    const remaining = d.scrollHeight - d.clientHeight - d.scrollTop;
    return d.scrollTop > 0 && remaining < 1 && getComputedStyle(d).paddingBlockEnd === "34px";
  }));
  assert.ok(await back.isVisible());
  await shot("apps");
  await back.tap();
  assert.equal(await page.evaluate(() => window.fixture.card.subpage), "remote");

  await page.getByRole("button", {name: "Просмотр", exact: true}).tap();
  await page.setViewportSize({width: 320, height: 700});
  assert.ok(await page.evaluate(() => {
    const c = window.fixture.card;
    c.cover.src = 'data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="800" height="450"/>';
    c.cover.hidden = false;
    c.renderVideo();
    const cover = c.ytDialog.querySelector(".tv3screen img");
    const image = cover.getBoundingClientRect();
    const panel = c.ytDialog.getBoundingClientRect();
    return image.left >= panel.left - 1 && image.right <= panel.right + 1 &&
      Math.abs(image.width / image.height - 16 / 9) < 0.06 && getComputedStyle(cover).objectFit === "contain";
  }));
  await page.getByRole("button", {name: /Смотреть ролик/}).tap();
  const geometry = [320, 375, 390, 430].map(width => ({width, height: 700}));
  geometry.push({width: 700, height: 390});
  for (const viewport of geometry) {
    await page.setViewportSize(viewport);
    await page.evaluate(landscape => {
      const d = window.fixture.card.ytDialog;
      d.style.setProperty("--safe-area-inset-left", landscape ? "170px" : "0px");
      d.style.setProperty("--safe-area-inset-right", landscape ? "40px" : "0px");
    }, viewport.width > viewport.height);
    await page.waitForFunction(() => {
      const slot = window.fixture.card.ytDialog.querySelector(".tv3screen");
      return Math.abs(slot.querySelector("iframe").getBoundingClientRect().width - slot.getBoundingClientRect().width) < 1;
    });
    const metrics = await page.evaluate(() => {
      const d = window.fixture.card.ytDialog;
      const frame = d.querySelector(".tv3screen iframe").getBoundingClientRect();
      const panel = d.getBoundingClientRect();
      return {ratio: frame.width / frame.height, left: frame.left - panel.left,
        right: panel.right - frame.right, overflow: d.scrollWidth - d.clientWidth, panelWidth: panel.width,
        panelLeft: panel.left, panelRight: innerWidth - panel.right, scrollLeft: d.scrollLeft};
    });
    assert.ok(Math.abs(metrics.ratio - 16 / 9) < 0.06, JSON.stringify({viewport, ...metrics}));
    assert.ok(metrics.left >= -1 && metrics.right >= -1 && metrics.overflow <= 1, JSON.stringify({viewport, ...metrics}));
    const minLeft = viewport.width > viewport.height ? 170 : 12;
    const minRight = viewport.width > viewport.height ? 40 : 12;
    assert.ok(metrics.panelLeft >= minLeft - 1 && metrics.panelRight >= minRight - 1, JSON.stringify({viewport, ...metrics}));
    const player = page.frames().find(frame => frame.url().startsWith("https://www.youtube.com/embed/"));
    assert.ok(player);
    assert.ok(await player.evaluate(() => innerWidth >= 200 && innerHeight >= 200));
    assert.match(await player.locator("body").textContent(), /Тестовый плеер YouTube/);
  }
  const src = await page.locator(".tv3screen iframe").getAttribute("src");
  assert.equal(new URL(src).searchParams.get("start"), "30");
  assert.ok(await page.locator(".tv3row button[aria-label='Выключить ТВ'] ha-icon").count());
  await page.setViewportSize({width: 390, height: 700});
  await page.evaluate(() => {
    const dialog = window.fixture.card.ytDialog;
    dialog.style.removeProperty("--safe-area-inset-left");
    dialog.style.removeProperty("--safe-area-inset-right");
  });
  await shot("preview");
  await back.tap();
  assert.deepEqual(await page.evaluate(() => [window.fixture.card.subpage, window.fixture.card.selectedRoom, window.fixture.card.ytDialog.open]),
    ["remote", 0, true]);
  await page.locator('.modal-tabs button[data-room="1"]').tap();
  await page.getByRole("button", {name: "Приложения", exact: true}).tap();
  await back.tap();
  assert.deepEqual(await page.evaluate(() => [window.fixture.card.subpage, window.fixture.card.selectedRoom, window.fixture.card.ytDialog.open]),
    ["remote", 1, true]);
}

async function verifyLocalPowerUi(page, bedroomRemote) {
  const names = {on: "Включить ТВ", off: "Выключить ТВ"};
  const dialog = page.locator("dialog.yt-preview");
  const on = dialog.getByRole("button", {name: names.on, exact: true});
  const off = dialog.getByRole("button", {name: names.off, exact: true});
  const status = dialog.locator(".aurora-local-power-status");
  await page.evaluate(() => window.fixture.card.selectRoom(0));
  await page.setViewportSize({width: 320, height: 700});
  assert.equal(await on.count(), 1);
  assert.equal(await off.count(), 1);
  assert.equal(await on.isEnabled(), false);
  assert.equal(await off.isEnabled(), false);
  assert.ok(await dialog.evaluate(element => element.scrollWidth - element.clientWidth <= 1));

  await page.evaluate(() => {
    const f = window.fixture, c = f.card;
    f.powerStart = f.commands.length;
    c.hass = {...c._h, services: {...c._h.services, aurora_bt_remote: {...c._h.services.aurora_bt_remote, set_power: {}}}};
    f.update(f.remote, "on", {power_state: "unknown", power_on_available: true, power_off_available: true, power_pending: false});
    f.button("Включить ТВ").click();
    f.button("Выключить ТВ").click();
  });
  assert.match(await status.textContent(), /состояние.*неизвестно/i);
  assert.equal(await page.evaluate(() => window.fixture.commands.length - window.fixture.powerStart), 0);
  assert.equal(await off.isEnabled(), false);

  await page.evaluate(() => {
    const f = window.fixture;
    f.update(f.remote, "off", {power_state: "on", power_on_available: false, power_off_available: true});
    f.button("Выключить ТВ").focus();
  });
  assert.equal(await on.isEnabled(), false);
  assert.equal(await off.isEnabled(), true);
  await off.tap();
  await page.evaluate(() => {
    const f = window.fixture;
    f.button("Выключить ТВ").click();
    f.button("Выключить ТВ").focus();
    f.update(f.screen, "off", {});
    f.update(f.remote, "off", {power_pending: true});
  });
  assert.ok(await off.evaluate(button => button.getRootNode().activeElement === button));
  assert.equal(await on.isEnabled(), false);
  assert.equal(await off.isEnabled(), false);
  assert.match(await status.textContent(), /ожидается подтверждение/i);
  assert.equal(await page.evaluate(() => window.fixture.commands.length - window.fixture.powerStart), 1);
  assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
    ["aurora_bt_remote", "set_power", {state: "off"}, undefined, false]);
  await page.evaluate(() => {
    const f = window.fixture;
    // The service result and the state subscription can be delivered separately.
    f.update(f.remote, "off", {power_pending: false});
    f.pending.shift().resolve();
  });
  assert.match(await status.textContent(), /выключение.*подтверждено/i);
  assert.doesNotMatch(await status.textContent(), /ТВ включён/i);
  assert.equal(await off.isEnabled(), false);
  await page.evaluate(() => {
    const f = window.fixture;
    f.button("Выключить ТВ").click();
    f.update(f.remote, "off", {power_state: "off", power_on_available: true, power_off_available: false});
  });
  assert.equal(await page.evaluate(() => window.fixture.commands.length - window.fixture.powerStart), 1);

  await dialog.getByRole("button", {name: "Просмотр", exact: true}).tap();
  assert.equal(await on.isEnabled(), true);
  assert.equal(await off.isEnabled(), false);
  assert.ok(await dialog.evaluate(element => element.scrollWidth - element.clientWidth <= 1));
  await on.tap();
  assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
    ["aurora_bt_remote", "set_power", {state: "on"}, undefined, false]);
  await page.evaluate(() => {
    const f = window.fixture;
    f.update(f.remote, "off", {power_pending: true});
    f.pending.shift().reject(new Error("Fixture private details"));
  });
  assert.match(await status.textContent(), /не подтверждено.*проверьте/i);
  assert.doesNotMatch(await status.textContent(), /Fixture private/);
  assert.equal(await on.isEnabled(), false);
  assert.equal(await page.evaluate(() => window.fixture.commands.length - window.fixture.powerStart), 2);

  await page.evaluate(() => {
    const f = window.fixture;
    f.update(f.remote, "off", {power_pending: false});
  });
  await on.tap();
  await page.evaluate(() => {
    const f = window.fixture;
    f.card.selectRoom(1);
    f.card.subpage = "remote";
    f.card.renderVideo();
    f.pending.shift().resolve();
  });
  assert.equal(await status.count(), 0);
  await page.evaluate(() => { window.confirm = () => true; });
  await dialog.getByRole("button", {name: "Питание", exact: true}).tap();
  assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
    ["remote", "turn_off", {}, {entity_id: bedroomRemote}]);
  const commands = await page.evaluate(() => window.fixture.commands.slice(window.fixture.powerStart));
  assert.equal(commands.filter(([domain, action]) => domain === "aurora_bt_remote" && action === "set_power").length, 3);
  assert.equal(commands.some(([domain, action]) => domain === "media_player" && /turn_(?:on|off)/.test(action)), false);
}
