import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import test from "node:test";

import {prepareRemoteUpdate} from "../lovelace/prepare-palace-remote-update.mjs";
import {prepareHardwareUpdate} from "../lovelace/prepare-palace-hardware-update.mjs";
import {preparePowerUpdate} from "../lovelace/prepare-palace-power-update.mjs";

const v19 = `  p14Poll() {
    if (!this.p14Active() || state.busy) return;
  }
  // The current camera code is opaque to the updater.
}
customElements.define('aurora-palace-universal-tv-v19',PalaceTV19);
`;
const v13 = `const screenIds=['switch.first','switch.second','switch.third'];
const remoteId=room===2?'remote.third':room===1?'remote.second':null;\n`;
const digest = source => createHash("sha256").update(source).digest("hex");

test("both exact edits can be undone byte for byte", () => {
  const {source, edits} = prepareRemoteUpdate(v19, v13);
  assert.equal(edits.length, 2);
  assert.match(source, /if \(!this\.p14Active\(\)\) return;/);
  assert.match(source, /"screen":"switch\.second","remote":"remote\.second"/);
  assert.match(source, /The current camera code is opaque to the updater/);
  const restored = edits.toReversed().reduce((content, edit) => content.replace(edit.new, () => edit.old), source);
  assert.equal(digest(restored), digest(v19));
});

test("unknown or ambiguous baselines cannot generate an update", () => {
  assert.throws(() => prepareRemoteUpdate(v19 + v19, v13), /unique match/);
  assert.throws(() => prepareRemoteUpdate(v19, "const screenIds = [];"), /Unknown v13/);
});

test("the hardware update changes only the verified registration and reverses byte for byte", () => {
  const stable = prepareRemoteUpdate(v19, v13).source;
  const {source, edits} = prepareHardwareUpdate(stable, "fixture_aurora_bt_remote");
  assert.equal(edits.length, 1);
  assert.match(source, /"fixture_aurora_bt_remote"/);
  assert.ok(source.startsWith(stable.slice(0, stable.indexOf(edits[0].old))));
  const restored = source.replace(edits[0].new, () => edits[0].old);
  assert.equal(digest(restored), digest(stable));
  assert.throws(() => prepareHardwareUpdate(`// ${edits[0].old}\n${stable}`, "fixture_aurora_bt_remote"), /unambiguous/);
  assert.throws(() => prepareHardwareUpdate(source, "fixture_aurora_bt_remote"), /one stabilized/);
  assert.throws(() => prepareHardwareUpdate(stable, "../admin"), /app slug/);
});

test("the local power update composes with the hardware release using one reversible edit", () => {
  const stable = prepareRemoteUpdate(v19, v13).source;
  const hardware = prepareHardwareUpdate(stable, "fixture_aurora_bt_remote").source;
  const {source, edits: [edit, ...extra]} = preparePowerUpdate(hardware);
  assert.equal(extra.length, 0);
  assert.equal(source.replace(edit.new, () => edit.old), hardware);
  assert.ok(source.includes("The current camera code is opaque to the updater"));
  assert.throws(() => preparePowerUpdate(stable), /hardware v19 registration/);
  assert.throws(() => preparePowerUpdate(source), /hardware v19 registration/);
  assert.throws(() => preparePowerUpdate(`// ${edit.old}\n${hardware}`), /unambiguous/);
  assert.throws(() => preparePowerUpdate(hardware.replace(edit.old, `${edit.old}\n${edit.old}`)), /hardware v19 registration/);
});
