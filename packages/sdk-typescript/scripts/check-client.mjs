// The client gate: paths, declarations, and behaviour — without a TypeScript toolchain.
//
// Three checks, each catching a drift that really happens:
//  1. Every path template in `src/client.js` exists in `openapi.json`. A client that calls a
//     path the server does not serve is a 404 the user reads as "my data is gone".
//  2. Every export of `src/client.js` has a declaration in `src/client.d.ts`. A method that
//     exists only in the runtime is invisible to a TypeScript consumer; one that exists only in
//     the declaration is a crash at the first call.
//  3. Behaviour, with a stubbed fetch: the token travels in a header, paging follows
//     `next_after` and stops on `has_more: false`, a stalled cursor throws instead of looping,
//     SSE parses across chunk boundaries, and an error answer becomes a `ConnectError` with the
//     server's code.
//
// Exit 0 = agree, exit 1 = drift, with the item that drifted.

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  ConnectError,
  PATHS,
  createClient,
  fill,
  isAcceptableBase,
  parseEventBlock,
} from "../src/client.js";

const here = dirname(fileURLToPath(import.meta.url));
const packageRoot = join(here, "..");
const repoRoot = join(packageRoot, "..", "..");

let failures = 0;
let checks = 0;

function check(name, fn) {
  checks += 1;
  try {
    fn();
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures += 1;
    console.log(`  FAIL ${name}: ${error.message}`);
  }
}

async function checkAsync(name, fn) {
  checks += 1;
  try {
    await fn();
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures += 1;
    console.log(`  FAIL ${name}: ${error.message}`);
  }
}

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function assertThrows(fn, needle) {
  try {
    fn();
  } catch (error) {
    assert(String(error.message).includes(needle), `message '${error.message}' lacks '${needle}'`);
    return;
  }
  throw new Error(`expected a throw containing '${needle}'`);
}

// -- 1. paths against the OpenAPI document -------------------------------------------------

const openapi = JSON.parse(
  readFileSync(join(repoRoot, "packages", "sdk-python", "src", "qril_connect", "openapi.json"), "utf8"),
);
const servedPaths = new Set(Object.keys(openapi.paths ?? {}));

check("every client path is served by the API", () => {
  const missing = Object.values(PATHS).filter((path) => !servedPaths.has(path));
  assert(missing.length === 0, `not in openapi.json: ${missing.join(", ")}`);
});

check("the path templates are the documented ones", () => {
  assert(PATHS.ticks.endsWith("/ticks"), "ticks path changed shape");
  assert(PATHS.events === "/v1/events", "events path changed");
});

// -- 2. declarations against the runtime ---------------------------------------------------

const clientSource = readFileSync(join(packageRoot, "src", "client.js"), "utf8");
const declarations = readFileSync(join(packageRoot, "src", "client.d.ts"), "utf8");

check("every runtime export is declared", () => {
  const exported = [...clientSource.matchAll(/^export (?:async )?(?:function|class|const) (\w+)/gm)].map(
    (match) => match[1],
  );
  assert(exported.length >= 4, `only found ${exported.join(", ")}`);
  const missing = exported.filter((name) => !new RegExp(`\\b${name}\\b`).test(declarations));
  assert(missing.length === 0, `declared nowhere: ${missing.join(", ")}`);
});

check("every declared client method exists in the runtime", () => {
  const block = /export interface ConnectClient \{([\s\S]*?)\n\}/.exec(declarations);
  assert(block, "no ConnectClient interface in client.d.ts");
  const methods = [...block[1].matchAll(/^\s{2}(\w+)\(/gm)].map((match) => match[1]);
  assert(methods.length >= 8, `only found ${methods.join(", ")}`);
  const missing = methods.filter((name) => !clientSource.includes(`${name}(`));
  assert(missing.length === 0, `declared but not implemented: ${missing.join(", ")}`);
});

// -- 3. behaviour with a stubbed fetch -----------------------------------------------------

function jsonResponse(payload, status = 200) {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

await checkAsync("the token travels in the header, never in the URL", async () => {
  const calls = [];
  const client = createClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "  secret-token  ",
    fetch: async (url, init) => {
      calls.push({ url, init });
      return jsonResponse({ status: "ok", tool: "qril-connect", version: "0.1.0" });
    },
  });
  await client.health();
  assert(calls.length === 1, "no request was made");
  assert(!calls[0].url.includes("secret-token"), "the token appears in the URL");
  assert(!calls[0].url.includes("token"), "a token parameter appears in the URL");
  assert(calls[0].init.headers.Authorization === "Bearer secret-token", "header is not the bearer");
});

await checkAsync("paging follows next_after and stops on has_more: false", async () => {
  const seen = [];
  const pages = [
    { ticks: [{ utc_us: 1 }, { utc_us: 2 }], has_more: true, next_after: 2 },
    { ticks: [{ utc_us: 3 }], has_more: false, next_after: 3 },
  ];
  const client = createClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "t",
    fetch: async (url) => {
      seen.push(new URL(url).search);
      return jsonResponse(pages.shift());
    },
  });
  const rows = [];
  for await (const row of client.iterateTicks("dataset", { limit: 2 })) rows.push(row.utc_us);
  assert(JSON.stringify(rows) === "[1,2,3]", `rows were ${JSON.stringify(rows)}`);
  assert(seen.length === 2, `made ${seen.length} requests`);
  assert(seen[1].includes("after=2"), `the second page did not carry the cursor: ${seen[1]}`);
});

await checkAsync("a stalled cursor throws instead of looping", async () => {
  const client = createClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "t",
    fetch: async () => jsonResponse({ ticks: [], has_more: true, next_after: null }),
  });
  let code = null;
  try {
    for await (const _row of client.iterateTicks("dataset")) {
      // never reached
    }
  } catch (error) {
    code = error.code;
  }
  assert(code === "CURSOR_STALLED", `expected CURSOR_STALLED, got ${code}`);
});

await checkAsync("SSE is parsed across chunk boundaries", async () => {
  const chunks = [
    'event: hello\ndata: {"status":"ok"}\n\nevent: jo',
    'b\ndata: {"job_id":"j1","state":"RUNNING"}\n\n',
    ": keepalive\n\n",
  ];
  const stream = new ReadableStream({
    start(controller) {
      const encoder = new TextEncoder();
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  const client = createClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "t",
    fetch: async () => new Response(stream, { headers: { "Content-Type": "text/event-stream" } }),
  });
  const events = [];
  for await (const event of client.events()) events.push(event);
  assert(events.length === 2, `parsed ${events.length} events: ${JSON.stringify(events)}`);
  assert(events[0].event === "hello", `first event is ${events[0].event}`);
  assert(events[1].data.job_id === "j1", `second event data is ${JSON.stringify(events[1].data)}`);
});

check("a comment-only block is not an event", () => {
  assert(parseEventBlock(": keepalive") === null, "a keepalive became an event");
});

await checkAsync("an error answer keeps the server's code", async () => {
  const client = createClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "t",
    fetch: async () => jsonResponse({ error: "unauthorized" }, 401),
  });
  try {
    await client.datasets();
  } catch (error) {
    assert(error instanceof ConnectError, "not a ConnectError");
    assert(error.status === 401, `status ${error.status}`);
    assert(error.code === "unauthorized", `code ${error.code}`);
    return;
  }
  throw new Error("a 401 did not throw");
});

check("only loopback over http, or https", () => {
  assert(isAcceptableBase("https://connect.example.com"), "https refused");
  assert(isAcceptableBase("http://127.0.0.1:8765"), "loopback http refused");
  assert(isAcceptableBase("http://localhost:8765"), "localhost refused");
  assert(!isAcceptableBase("http://0.0.0.0:8765"), "0.0.0.0 accepted");
  assert(!isAcceptableBase("http://example.com"), "plain http to a remote host accepted");
  assertThrows(
    () => createClient({ baseUrl: "http://example.com", token: "t", fetch: async () => null }),
    "refusing base URL",
  );
});

await checkAsync("a token is required, a missing parameter is refused, a name is encoded", async () => {
  assertThrows(
    () => createClient({ baseUrl: "http://127.0.0.1:8765", token: "  ", fetch: async () => null }),
    "bearer token is required",
  );
  assertThrows(() => fill(PATHS.ticks, { name: undefined }), "missing path parameter");
  assert(fill(PATHS.ticks, { name: "MNQ 12-26" }) === "/v1/datasets/MNQ%2012-26/ticks", "name not encoded");
  // A separator in a dataset name is refused before a URL is built at all; encoding alone would
  // turn it into a valid-looking request the server has to reject.
  let refused = null;
  try {
    await createClientBase().manifest("../../etc");
  } catch (error) {
    refused = error.message;
  }
  assert(refused !== null && refused.includes("invalid dataset name"), `got ${refused}`);
});

function createClientBase() {
  return createClient({
    baseUrl: "http://127.0.0.1:8765",
    token: "t",
    fetch: async () => {
      throw new Error("a request was made for an invalid name");
    },
  });
}

console.log(`\n${checks - failures}/${checks} checks passed`);
if (failures > 0) process.exit(1);
