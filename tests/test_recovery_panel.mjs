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
    attrs: {},
    setAttribute(name, value) { this.attrs[name] = value; },
  };
}

const bonded = {
  ok: true, bluetooth_enabled: true, phase: "reconnecting", target_configured: true,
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

test("one Bluetooth switch, no technical recovery or reset controls", async () => {
  const ui = await panel();
  assert.equal((html.match(/id="bluetooth-toggle"/g) || []).length, 1);
  assert.doesNotMatch(html, /data-action="(recover_bond|cancel_recovery|reconnect|stop|connect)"/);
  assert.equal(ui.node("bluetooth-toggle").attrs["aria-pressed"], "true");
  assert.match(ui.node("state").textContent, /ожидаем телевизор/i);
  ui.onPost = url => {
    assert.equal(url, "api/bluetooth");
    const enabled = ui.posts.at(-1).data.enabled;
    ui.status = {...bonded, bluetooth_enabled: enabled,
      ...(enabled ? {pairing_mode: "recovery", advertising: "recover"} : {})};
  };
  await ui.node("bluetooth-toggle").onclick();
  assert.equal(ui.node("bluetooth-toggle").attrs["aria-pressed"], "false");
  assert.equal(ui.node("state").textContent, "Пульт выключен");
  assert.equal(ui.key("up").disabled, true);
  await ui.node("bluetooth-toggle").onclick();
  assert.equal(ui.node("bluetooth-toggle").attrs["aria-pressed"], "true");
  assert.equal(ui.node("state").textContent, "Готов к подключению");
  assert.match(ui.node("step").textContent, /Aurora TV Remote/);
  assert.deepEqual(ui.posts.map(({url,data})=>[url,data]), [
    ["api/bluetooth",{enabled:false}],["api/bluetooth",{enabled:true}]]);
});

test("current connected state takes precedence over expired recovery and old errors", async () => {
  const ui = await panel({...bonded, phase:"ready", ready_keys:["up","ok","menu"],
    last_error:"old error", window_result:"window_expired",
    bond_recovery:{state:"timed_out",reason:"no_link",attempts:6},
    tv:{...bonded.tv,connected:true,encrypted_le_observed:true},
    subscribed:{keyboard:true,consumer:true}});
  assert.equal(ui.node("state").textContent,"Подключён");
  assert.equal(ui.node("step").textContent,"");
  assert.equal(ui.node("message").textContent,"");
  assert.equal(ui.key("up").disabled,false);
  assert.equal(ui.key("left").disabled,true);
  assert.match(ui.node("diagnostics").textContent,/old error/);
  ui.status.tv.encrypted_le_observed=false;
  await ui.refresh();
  assert.notEqual(ui.node("state").textContent,"Подключён");
  ui.status.tv.encrypted_le_observed=true;
  ui.status.protocol="boot";
  await ui.refresh();
  assert.notEqual(ui.node("state").textContent,"Подключён");
});

test("numeric confirmation stays explicit and regular key commands remain scoped", async () => {
  const ui=await panel({...bonded,phase:"confirmation",pairing_mode:"incoming",advertising:"pair"},
    {id:"test-confirm",code:"000042",seconds:20,remaining_ms:20000});
  assert.equal(ui.node("confirmation-code").textContent,"000042");
  assert.equal(ui.posts.length,0);
  ui.onPost=url=>{if(url==="api/confirm"){ui.prompt=null;ui.status={...bonded,phase:"ready",
    tv:{...bonded.tv,connected:true,encrypted_le_observed:true},
    subscribed:{keyboard:true,consumer:true},ready_keys:["up","ok","power"],power_enabled:true};}};
  await ui.node("approve").onclick();
  assert.deepEqual(ui.posts[0].data,{id:"test-confirm",accept:true});
  assert.equal(ui.node("state").textContent,"Подключён");
  await ui.key("up").onclick();
  assert.deepEqual(ui.posts.at(-1).data,{key:"up"});
  const count=ui.posts.length;
  await ui.key("power").onclick();
  assert.equal(ui.posts.length,count);
  ui.confirm=true;
  await ui.key("power").onclick();
  assert.deepEqual(ui.posts.at(-1).data,{key:"power"});
});

test("stale polls cannot overwrite a completed switch operation", async () => {
  const ui=await panel();
  let resolveOld;
  ui.statusRead=()=>new Promise(resolve=>{resolveOld=resolve;});
  const old=ui.refresh();
  ui.onPost=()=>{ui.statusRead=undefined;ui.status={...bonded,bluetooth_enabled:false};};
  await ui.node("bluetooth-toggle").onclick();
  assert.equal(ui.node("bluetooth-toggle").attrs["aria-pressed"],"false");
  resolveOld({...bonded});
  await old;
  assert.equal(ui.node("bluetooth-toggle").attrs["aria-pressed"],"false");
});
