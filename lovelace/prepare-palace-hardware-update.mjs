import {readFile} from "node:fs/promises";
import {pathToFileURL} from "node:url";

import {improvePalaceRemote} from "./aurora-palace-remote-hardware.mjs";

export function prepareHardwareUpdate(source, bluetoothApp) {
  if (!/^[a-z0-9_]+$/.test(bluetoothApp ?? "")) throw new Error("Expected the verified Supervisor app slug");
  const definitions = [...source.matchAll(
    /^customElements\.define\('aurora-palace-universal-tv-v19',stabilizePalaceRemote\(PalaceTV19,(\[.*\])\)\);$/gm,
  )];
  if (definitions.length !== 1) throw new Error("Expected one stabilized v19 registration");
  const [old, bindings] = definitions[0];
  if (source.indexOf(old) !== definitions[0].index || source.lastIndexOf(old) !== definitions[0].index) {
    throw new Error("Expected unambiguous v19 registration text");
  }
  const rooms = JSON.parse(bindings);
  if (rooms.length !== 3 || rooms.some(room => !/^switch\.[a-z0-9_]+$/.test(room.screen))) {
    throw new Error("Unexpected screen bindings in v19");
  }
  const replacement = improvePalaceRemote.toString() + "\n" +
    "customElements.define('aurora-palace-universal-tv-v19',improvePalaceRemote(" +
    `stabilizePalaceRemote(PalaceTV19,${bindings}),${bindings},${JSON.stringify(bluetoothApp)}));`;
  const edits = [{old, new: replacement}];
  return {edits, source: source.replace(old, () => replacement)};
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const [, , v19Path, app] = process.argv;
  if (!v19Path || !app) throw new Error("Pass the local v19 resource file and verified app slug");
  process.stdout.write(JSON.stringify(prepareHardwareUpdate(await readFile(v19Path, "utf8"), app)));
}
