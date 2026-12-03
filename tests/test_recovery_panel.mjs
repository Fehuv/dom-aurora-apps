import assert from "node:assert/strict";
import {readFile} from "node:fs/promises";
import test from "node:test";
import {runInNewContext} from "node:vm";

const [html, script] = await Promise.all(["html", "js"].map(extension =>
  readFile(new URL(`../aurora_bt_remote/panel.${extension}`, import.meta.url), "utf8")));

function element(attributes = "", textContent = "") {
  return {
    dataset: Object.fromEntries([...attributes.matchAll(/data-([a-z]+)="([^"]*)"/g)].map(([, name, value]) => [name, value])),
    hidden: /(?:^|\s)hidden\b/.test(attributes),
    disabled: /(?:^|\s)disabled\b/.test(attributes),
    textContent,
  };
}

const bonded = {
  ok: true, phase: "reconnecting", target_configured: true,
  tv: {known: true, paired: true, bonded: true, connected: false, encrypted_le_observed: false},
  protocol: "report", ready_keys: [], subscribed: {keyboard: false, consumer: false, boot: false},
  passive_reconnect: {mode: "continuous", remaining_seconds: null},
  bond_recovery: {state: "idle", attempts: 0, elapsed_seconds: 0, remaining_seconds: 0, reason: null},
};

async function panel(status = bonded, prompt = null) {
  const byId = new Map([...html.matchAll(/<\w+\b([^>]*\bid="([^"]+)"[^>]*)>/g)]
    .map(([, attributes, id]) => [id, element(attributes)]));
  const buttons = [...html.matchAll(/<button\b([^>]*)>([^<]*)<\/button>/g)]
    .map(([, attributes, text]) => element(attributes, text));
  const timers = new Map();
  const posts = [];
  const fixture = {
    status: structuredClone(status), prompt, posts, confirm: false,
    node: id => byId.get(id),
    action: (name, option) => buttons.find(button => button.dataset.action === name &&
      (!option || button.dataset[option] === "true")),
    key: name => buttons.find(button => button.dataset.key === name),
    refresh: () => timers.get(1500)(),
  };
  runInNewContext(script, {
    document: {
      querySelector: selector => byId.get(selector.slice(1)) || null,
      querySelectorAll: selector => buttons.filter(button => button.dataset[selector.slice(6, -1)] !== undefined),
    },
    performance: {now: () => 0},
    setInterval: (fn, delay) => timers.set(delay, fn),
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: {confirm: () => fixture.confirm},
    fetch: async (url, options) => {
      if (options?.method === "POST") {
        posts.push({url, headers: {...options.headers}, data: JSON.parse(options.body)});
        fixture.onPost?.(url);
        return {json: async () => ({ok: true})};
      }
      if (url === "api/status") {
        const data = fixture.statusRead ? await fixture.statusRead() : structuredClone(fixture.status);
        return {json: async () => data};
      }
      assert.equal(url, "api/confirmation");
      return {json: async () => ({ok: true, confirmation: fixture.prompt})};
    },
  });
  await new Promise(resolve => setImmediate(resolve));
  return fixture;
}

test("bonded recovery is available during continuous reconnect and cancels only its observation", async () => {
  const ui = await panel();
  assert.match(ui.node("bond-status").textContent, /пара.*сохранена/i);
  assert.match(ui.node("passive-reconnect").textContent, /работает постоянно/i);
  assert.equal(ui.action("recover_bond").hidden, false);
  assert.equal(ui.action("connect").hidden, true);
  assert.equal(ui.action("cancel").hidden, true);
  assert.equal(ui.action("cancel_recovery").hidden, true);
  assert.equal(ui.action("recover_bond").disabled, false);

  ui.onPost = url => {
    ui.status.bond_recovery = url === "api/recover_bond"
      ? {state: "waiting", attempts: 2, elapsed_seconds: 8, remaining_seconds: 22, reason: "waiting_for_host"}
      : {state: "cancelled", attempts: 2, elapsed_seconds: 9, remaining_seconds: 0, reason: "operator_cancelled"};
  };
  await ui.action("recover_bond").onclick();
  assert.equal(ui.action("recover_bond").hidden, true);
  assert.equal(ui.action("cancel_recovery").hidden, false);
  assert.equal(ui.action("cancel").hidden, true);
  assert.match(ui.node("bond-recovery-status").textContent, /ожидается подключение ТВ/i);
  assert.match(ui.node("bond-recovery-timing").textContent, /попыток.*2.*8\s*с.*22\s*с/i);
  await ui.action("cancel_recovery").onclick();
  assert.match(ui.node("bond-recovery-status").textContent, /наблюдение.*отменено/i);
  assert.match(ui.node("passive-reconnect").textContent, /работает постоянно/i);
  assert.equal(ui.action("recover_bond").hidden, false);
  assert.equal(ui.action("cancel_recovery").hidden, true);
  assert.deepEqual(ui.posts, ["api/recover_bond", "api/cancel_recovery"].map(url => ({
    url, data: {}, headers: {"Content-Type": "application/json", "X-Aurora-Action": "1"},
  })));
});

test("partial keys remain usable and full HID requires an encrypted Report link and both subscriptions", async () => {
  const ui = await panel({...bonded, phase: "partial_hid", ready_keys: ["up"],
    subscribed: {keyboard: true, consumer: false, boot: false},
    tv: {...bonded.tv, connected: true, encrypted_le_observed: true}});
  assert.match(ui.node("state").textContent, /частично/i);
  assert.equal(ui.key("up").disabled, false);
  assert.equal(ui.key("menu").disabled, true);
  assert.equal(ui.key("power").hidden, true);
  assert.equal(ui.action("recover_bond").hidden, false);

  ui.status.phase = "ready";
  ui.status.subscribed.consumer = true;
  ui.status.tv.encrypted_le_observed = false;
  await ui.refresh();
  assert.doesNotMatch(ui.node("state").textContent, /^HID готов$/);

  ui.status.tv.encrypted_le_observed = true;
  ui.status.protocol = "boot";
  await ui.refresh();
  assert.doesNotMatch(ui.node("state").textContent, /^HID готов$/);

  ui.status.protocol = "report";
  await ui.refresh();
  assert.equal(ui.node("state").textContent, "HID готов");
  assert.equal(ui.action("recover_bond").hidden, true);
});

test("timed out recovery shows a reason and a new safe recovery action; pairing and stopping remain separate", async () => {
  const ui = await panel({...bonded, passive_reconnect: {mode: "bounded", remaining_seconds: 40},
    bond_recovery: {state: "timed_out", attempts: 1, elapsed_seconds: 120, remaining_seconds: 0, reason: "no_notifications"}});
  assert.match(ui.node("bond-recovery-status").textContent, /время.*истекло.*подпис/i);
  assert.match(ui.node("passive-reconnect").textContent, /40\s*с/);
  assert.equal(ui.action("recover_bond").hidden, false);
  assert.equal(ui.action("cancel").hidden, true);

  ui.status.pairing_mode = "recovery";
  await ui.refresh();
  assert.equal(ui.action("recover_bond").hidden, true);
  assert.equal(ui.action("cancel").hidden, false);
  assert.equal(ui.action("cancel_recovery").hidden, true);
  await ui.action("cancel").onclick();
  await ui.action("stop").onclick();
  assert.deepEqual(ui.posts.map(({url, data}) => [url, data]), [["api/cancel", {}], ["api/stop", {}]]);
});

test("numeric confirmation and established key actions still send only their original inputs", async () => {
  const ui = await panel({...bonded, power_enabled: true, ready_keys: ["up", "menu", "power"]},
    {id: "fixture", code: "000042", remaining_ms: 1000, seconds: 1});
  assert.equal(ui.node("confirmation-code").textContent, "000042");
  await ui.node("approve").onclick();
  await ui.key("menu").onclick();
  assert.equal(ui.key("power").hidden, false);
  await ui.key("power").onclick();
  ui.confirm = true;
  await ui.key("power").onclick();
  assert.deepEqual(ui.posts.map(({url, data}) => [url, data]), [
    ["api/confirm", {id: "fixture", accept: true}], ["api/key", {key: "menu"}], ["api/key", {key: "power"}],
  ]);
});

test("an incomplete bond never offers pairing by default, and advanced actions keep explicit flags", async () => {
  const ui = await panel();
  const repeatPair = ui.action("reconnect", "visible");
  const refreshGatt = ui.action("reconnect", "refresh");
  assert.equal(repeatPair.hidden, false);
  await repeatPair.onclick();
  assert.deepEqual(ui.posts, []);
  ui.confirm = true;
  await repeatPair.onclick();
  await refreshGatt.onclick();
  assert.deepEqual(ui.posts.map(({url, data}) => [url, data]), [
    ["api/reconnect", {refresh: false, visible: true}], ["api/reconnect", {refresh: true, visible: false}],
  ]);

  ui.status.tv.le_bonded = false;
  await ui.refresh();
  assert.equal(ui.action("recover_bond").hidden, true);
  assert.equal(ui.action("connect").hidden, true);
  assert.equal(refreshGatt.disabled, true);
  assert.match(ui.node("bond-status").textContent, /LE-пар/);

  ui.status.tv.bonded = false;
  await ui.refresh();
  assert.equal(ui.action("connect").hidden, true);
  assert.equal(ui.action("recover_bond").hidden, true);
  assert.equal(repeatPair.hidden, true);
  assert.equal(refreshGatt.disabled, true);
  assert.doesNotMatch(ui.node("step").textContent, /сопряжен/i);
});

test("a delayed status poll cannot reopen a consumed recovery action after its response", async () => {
  const ui = await panel();
  let resolveOldStatus;
  ui.statusRead = () => new Promise(resolve => { resolveOldStatus = resolve; });
  const previous = ui.refresh();
  ui.statusRead = null;
  ui.onPost = () => {
    ui.status.bond_recovery = {state: "waiting", attempts: 0, elapsed_seconds: 0, remaining_seconds: 120, reason: "waiting_for_host"};
  };
  await ui.action("recover_bond").onclick();
  resolveOldStatus(bonded);
  await previous;
  assert.equal(ui.action("recover_bond").hidden, true);
  assert.equal(ui.action("cancel_recovery").hidden, false);
  assert.equal(ui.posts.length, 1);
});
