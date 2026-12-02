// Replays installed Lovelace modules offline from a private local snapshot.
import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import path from "node:path";
import {createRequire} from "node:module";
import test from "node:test";

const sources = process.env.AURORA_LIVE_RESOURCES;
const baseline = process.env.AURORA_TEST_BASELINE === "1";
const engine = process.env.AURORA_BROWSER_ENGINE || "chromium";
const require = createRequire(import.meta.url);

test("installed TV tile retains the active remote and never queues clicks", {skip: !sources}, async () => {
  const playwright = require(process.env.AURORA_PLAYWRIGHT || "playwright");
  const browser = await playwright[engine].launch(engine === "chromium" && process.env.AURORA_CHROMIUM
    ? {executablePath: process.env.AURORA_CHROMIUM} : {});
  try {
    const model = engine === "webkit" ? "iPhone 13" : "Pixel 7";
    const {defaultBrowserType, ...device} = playwright.devices[model];
    const page = await browser.newPage({...device, viewport: {width: 390, height: 570}});
    await page.route("**/*", route => route.abort());
    await page.setContent('<meta name="viewport" content="width=device-width,initial-scale=1"><main></main>');
    const load = name => readFile(path.join(sources, name), "utf8");
    const v13 = await load("r58.js");
    const roomCode = await load("r50.js");
    const ids = [...roomCode.matchAll(/'(media_player\.[a-z0-9_]+)'/g)].map(match => match[1]);
    const screens = [...v13.matchAll(/'(switch\.[a-z0-9_]+)'/g)].map(match => match[1]);
    const nativeRemotes = [...v13.matchAll(/'(remote\.[a-z0-9_]+)'/g)].map(match => match[1]);
    assert.ok(ids.length >= 5 && screens.length === 3 && nativeRemotes.length === 2);
    for (const index of [45, 47, 48, 49, 50, 51, 52, 53, 54, 55, 56, 58, 59, 60, 61, 63, 64]) {
      let content = await load("r" + index + ".js");
      if (index === 64 && !baseline) {
        if (process.env.AURORA_CANDIDATE) content = await readFile(process.env.AURORA_CANDIDATE, "utf8");
        else {
          const {prepareRemoteUpdate} = await import("../lovelace/prepare-palace-remote-update.mjs");
          content = prepareRemoteUpdate(content, v13).source;
        }
      }
      await page.addScriptTag({type: "module", content});
    }
    await page.addScriptTag({type: "module", content: await load("tile.js")});
    await page.evaluate(async ({kitchen, bedroom, screen, bedroomRemote}) => {
      const tag = "aurora-palace-tv-tile-v1";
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
        user: {is_admin: false},
        states: {
          [kitchen]: entity(kitchen, "on", {supported_features: 388, volume_level: 0.23}),
          [bedroom]: entity(bedroom, "on", {supported_features: 16437, volume_level: 0.3}),
          [screen]: entity(screen, "on"),
          [bedroomRemote]: entity(bedroomRemote, "on"),
          [media]: entity(media, "playing", {media_title: "Фильм", media_content_id: "abcdefghijk",
            media_duration: 600, media_position: 30}),
          [remote]: entity(remote, "on", {ready_keys: keys, volume_step_available: true}),
        },
        services: {aurora_bt_remote: {send_key: {}}},
        callService: (...args) => {
          commands.push(args);
          if (args[0] !== "aurora_bt_remote") return Promise.resolve();
          return new Promise((resolve, reject) => pending.push({resolve, reject}));
        },
        callWS: () => { throw new Error("Unexpected Supervisor request"); },
      };
      card.hass = hass;
      document.querySelector("main").append(card);
      window.fixture = {
        card, commands, pending, remote, media, screen,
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
    }, {kitchen: ids[0], bedroom: ids[1], screen: screens[0], bedroomRemote: nativeRemotes[1]});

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
      c.hass = {...c._h, user: {is_admin: true}};
      c.showYoutube();
      c.modal.querySelector('.modal-tabs button[data-room="0"]').focus();
      f.update(f.screen, "off", {});
      f.tabFocused = c.shadowRoot.activeElement?.dataset.room === "0";
      f.button("Экран").click();
    });
    assert.equal(await page.evaluate(() => window.fixture.button("Bluetooth").hidden), false);
    assert.equal(await page.evaluate(() => window.fixture.tabFocused), true);
    assert.deepEqual(await page.evaluate(() => window.fixture.commands.at(-1)),
      ["switch", "turn_on", {}, {entity_id: screens[0]}]);
  } finally {
    await browser.close();
  }
});
