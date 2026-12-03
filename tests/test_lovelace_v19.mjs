import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const file = await readFile(new URL("../lovelace/aurora-palace-universal-tv-v19.js", import.meta.url), "utf8");
const tag = "aurora-palace-universal-tv-v19";
const commands = ["up", "down", "left", "right", "ok", "home", "back", "menu",
  "mute", "previous", "play_pause", "next", "volume_up", "volume_down"];

async function card(admin, step = true, transportAvailable = true) {
  const calls = [];
  const button = () => ({style: {setProperty() {}, removeProperty() {}}, disabled: false, hidden: false});
  const setup = button();
  setup.onclick = () => calls.push(["ingress"]);
  const diagnostic = button();
  diagnostic.onclick = setup.onclick;
  const keys = commands.map(key => ({button: button(), key, fallback: () => calls.push(["legacy", key])}));
  const view = {wrap: {isConnected: true, querySelector: () => ({children: [{}, {}, diagnostic]})},
    keys, setup, hid: {dataset: {}}, feedback: {}};
  const state = {view, status: null, error: "", busy: false};
  class Base {
    setConfig() {}
    p14State() {return state;}
    p14Active() {return true;}
    p14Paint() {
      for (const item of keys) {
        const ready = state.status?.ready_keys?.includes(item.key);
        item.button.disabled = !ready && !item.fallback;
        item.button.onclick = ready ? () => this.p14Key(item.key) : item.fallback;
      }
      setup.hidden = Boolean(state.status?.ready_keys?.length);
    }
    renderVideo() {this.p14Paint();}
  }
  const elements = new Map([["aurora-palace-universal-tv-v18", Base]]);
  vm.runInNewContext(file, {customElements: {
    whenDefined: async () => {}, get: name => elements.get(name),
    define: (name, klass) => elements.set(name, klass),
  }});
  await Promise.resolve();
  const instance = new (elements.get(tag))();
  instance.setConfig({allow_commands: true});
  instance.allow = admin;
  instance._h = {
    user: {is_admin: admin},
    states: {"remote.aurora_kitchen_tv": {state: transportAvailable ? "on" : "unavailable",
      attributes: {ready_keys: commands, volume_step_available: step}}},
    services: {aurora_bt_remote: {send_key: {}}},
    callService: async (...args) => {calls.push(args);},
    callWS: () => {assert.fail("The operational controls opened Supervisor Ingress");},
  };
  return {instance, state, calls, keys, setup, diagnostic};
}

test("normal HA user routes all 14 controls through Core and cannot open diagnostics", async () => {
  const {instance, calls, keys, setup, diagnostic} = await card(false);
  instance.renderVideo();
  await instance.p14Poll();
  for (const {button} of keys) {
    assert.equal(button.disabled, false);
    await button.onclick();
  }
  const actual = JSON.parse(JSON.stringify(calls));
  const expected = commands.map(command => ["aurora_bt_remote", "send_key", {
    command: command.replace(/^volume_(up|down)$/, "volume_step_$1"),
  }]);
  assert.deepEqual(actual, expected);
  for (const button of [setup, diagnostic]) {
    assert.equal(button.hidden, true);
    assert.equal(button.disabled, true);
    assert.equal(button.onclick, null);
  }
});

test("admin can open pairing while keys still use the Core service", async () => {
  const {instance, calls, setup, diagnostic} = await card(true);
  instance.renderVideo();
  await instance.p14Poll();
  assert.equal(diagnostic.disabled, false);
  diagnostic.onclick();
  await instance.p14Fetch("key", {key: "up"});
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),
    [["ingress"], ["aurora_bt_remote", "send_key", {command: "up"}]]);
  assert.equal(setup.hidden, true);
});

test("1% volume controls stay disabled when the exact step is unavailable", async () => {
  const {instance, calls, keys} = await card(false, false);
  instance.renderVideo();
  await instance.p14Poll();
  for (const key of ["volume_up", "volume_down"]) {
    const {button} = keys.find(item => item.key === key);
    assert.equal(button.disabled, true);
    assert.equal(button.onclick, null);
  }
  assert.deepEqual(calls, []);
});

test("an unavailable service never sends a fallback to another transport", async () => {
  const {instance, calls, keys, state} = await card(false, true, false);
  instance.renderVideo();
  await instance.p14Poll();
  assert.ok(keys.every(({button}) => button.disabled && button.onclick === null));
  assert.doesNotMatch(state.error, /настройки/);
  assert.deepEqual(calls, []);
});
