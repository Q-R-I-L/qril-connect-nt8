#!/usr/bin/env node
// Read ticks of a dataset through the API client — the TypeScript SDK's JavaScript half.
//
//   qrconnect serve demo --port 8765
//   node examples/typescript/read_ticks.mjs --dataset with_calendar
//
// The client refuses a base URL that is not https or loopback-http, keeps the token in the
// Authorization header, and pages by `next_after`. Every one of those is a test in
// `packages/sdk-typescript/scripts/check-client.mjs`; this file is the usage, not the contract.

import { createClient } from "../../packages/sdk-typescript/src/client.js";
import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

function argument(name, fallback) {
  const index = process.argv.indexOf(`--${name}`);
  return index === -1 ? fallback : process.argv[index + 1];
}

const baseUrl = argument("base", "http://127.0.0.1:8765");
const dataset = argument("dataset", null);
const tokenFile = argument(
  "token-file",
  join(homedir(), ".local", "state", "qril-connect", "api-token"),
);

let token;
try {
  token = readFileSync(tokenFile, "utf8").trim();
} catch {
  console.error(`no token at ${tokenFile}: start \`qrconnect serve\` once, or pass --token-file`);
  process.exit(1);
}

const client = createClient({ baseUrl, token });

const health = await client.health();
console.log(`server       ${health.tool} ${health.version}`);

const datasets = await client.datasets();
console.log(`datasets     ${datasets.length}`);
for (const entry of datasets) {
  const rows = entry.exported_rows ?? "—";
  console.log(`  ${entry.name.padEnd(24)} ${String(rows).padStart(10)} rows`);
}

if (!dataset) {
  console.log("\npass --dataset NAME to read its ticks");
  process.exit(0);
}

const manifest = await client.manifest(dataset);
console.log(`\n${dataset}: schema ${manifest.schema_version}, ${manifest.counts?.exported_rows} rows`);

let shown = 0;
try {
  for await (const tick of client.iterateTicks(dataset, { limit: 500 })) {
    if (shown < 5) console.log(`  tick ${tick.utc_us}  last=${tick.last}`);
    shown += 1;
    if (shown >= 5000) break; // an example, not a migration
  }
  console.log(`ticks read   ${shown}`);
} catch (error) {
  if (error.code === "this dataset holds no ticks") {
    // An answer, not a failure: a bar export has no ticks/, and the API says exactly that.
    console.log(`\n${dataset} holds no ticks — ${error.code}`);
    console.log("export with `--kind tick`, or read bars/ instead");
  } else {
    throw error;
  }
}
