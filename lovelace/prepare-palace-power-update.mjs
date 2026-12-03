import {readFile} from "node:fs/promises";
import {pathToFileURL} from "node:url";

import {addPalacePower} from "./aurora-palace-remote-power.mjs";

export function preparePowerUpdate(source) {
  const registration = /^customElements\.define\('aurora-palace-universal-tv-v19',(improvePalaceRemote\(stabilizePalaceRemote\(PalaceTV19,(\[.*\])\),\2,"[a-z0-9_]+"\))\);$/gm;
  const matches = [...source.matchAll(registration)];
  if (matches.length !== 1) throw new Error("Expected one hardware v19 registration");
  const {index, 0: original, 1: inherited} = matches[0];
  if (source.indexOf(original) !== index || source.lastIndexOf(original) !== index) {
    throw new Error("Expected unambiguous v19 registration text");
  }
  const replacement = addPalacePower.toString() + "\n" +
    `customElements.define('aurora-palace-universal-tv-v19',addPalacePower(${inherited}));`;
  return {edits: [{old: original, new: replacement}],
    source: source.slice(0, index) + replacement + source.slice(index + original.length)};
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const [, , sourcePath] = process.argv;
  if (!sourcePath) throw new Error("Pass the local hardware v19 resource file");
  process.stdout.write(JSON.stringify(preparePowerUpdate(await readFile(sourcePath, "utf8"))));
}
