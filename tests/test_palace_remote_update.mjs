import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import test from "node:test";

import {prepareRemoteUpdate} from "../lovelace/prepare-palace-remote-update.mjs";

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
