import {readFile} from "node:fs/promises";
import {pathToFileURL} from "node:url";

import {stabilizePalaceRemote} from "./aurora-palace-remote-stability.mjs";

function roomBindings(source) {
  // Bind to the exact screen and remote entities used by the installed v13.
  // They are read from the local snapshot and never committed with the patch.
  const screenList = source.match(/^const screenIds\s*=\s*\[([^\n]+)\];/m)?.[1] || "";
  const screens = [...screenList.matchAll(/'(switch\.[a-z0-9_]+)'/g)].map(match => match[1]);
  const remoteSelection = source.match(/^const remoteId\s*=([^\n]+)/m)?.[1] || "";
  const remotes = new Map([...remoteSelection.matchAll(/room===(\d)\?'(remote\.[a-z0-9_]+)'/g)]
    .map(([, room, entity]) => [Number(room), entity]));
  if (screens.length !== 3 || !remotes.has(1) || !remotes.has(2)) {
    throw new Error("Unknown v13 screen or remote bindings");
  }
  return screens.map((screen, room) => ({screen, remote: remotes.get(room)}));
}

export function prepareRemoteUpdate(source, v13) {
  const definition = "customElements.define('aurora-palace-universal-tv-v19',PalaceTV19);";
  const edits = [
    {
      old: "    if (!this.p14Active() || state.busy) return;",
      new: "    if (!this.p14Active()) return;",
    },
    {
      old: definition,
      new: stabilizePalaceRemote.toString() + "\n" +
        "customElements.define('aurora-palace-universal-tv-v19',stabilizePalaceRemote(PalaceTV19," +
        JSON.stringify(roomBindings(v13)) + "));",
    },
  ];
  let result = source;
  for (const {old, new: replacement} of edits) {
    if (result.split(old).length !== 2) {
      throw new Error("Expected a unique match in the installed v19: " + old);
    }
    result = result.replace(old, () => replacement);
  }
  return {source: result, edits};
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const [, , v19Path, v13Path] = process.argv;
  if (!v19Path || !v13Path) throw new Error("Pass the local v19 and v13 resource files");
  const [v19, v13] = await Promise.all([readFile(v19Path, "utf8"), readFile(v13Path, "utf8")]);
  process.stdout.write(JSON.stringify(prepareRemoteUpdate(v19, v13)));
}
