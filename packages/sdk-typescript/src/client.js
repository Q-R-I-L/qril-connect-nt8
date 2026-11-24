// The local API client, in plain JavaScript so it runs everywhere Node runs.
//
// Why JavaScript and not TypeScript source: this package must work for a consumer who has
// neither a compiler nor a build step. `client.d.ts` next to it carries the types, and
// `scripts/check-client.mjs` proves the two do not drift — a declaration file that is
// hand-written and unchecked is a second, older contract.
//
// Three rules from the product carry over, and each one is testable:
//  1. The token travels in the `Authorization` header and nowhere else. A token in a query
//     string ends up in a browser history, a proxy log and a screenshot.
//  2. Base URL must be loopback over http, or https. The server refuses anything else; a client
//     that silently allows `http://0.0.0.0:8765` teaches the wrong habit.
//  3. Paging follows `next_after` and stops on `has_more: false`. A client that pages on `count`
//     repeats rows whenever two ticks share a timestamp.

/** Every path this client can call, as a template. Statically checkable against openapi.json. */
export const PATHS = Object.freeze({
  health: "/v1/health",
  datasets: "/v1/datasets",
  manifest: "/v1/datasets/{name}/manifest",
  quality: "/v1/quality/{name}",
  ticks: "/v1/datasets/{name}/ticks",
  jobs: "/v1/jobs",
  job: "/v1/jobs/{job_id}",
  events: "/v1/events",
});

/** An answer the API refused, or a transport that never produced one. */
export class ConnectError extends Error {
  /**
   * @param {string} message
   * @param {{status?: number, code?: string, body?: unknown}} [details]
   */
  constructor(message, details = {}) {
    super(message);
    this.name = "ConnectError";
    this.status = details.status ?? 0;
    // The API answers `{"error": "..."}`; keeping the code separate from the sentence lets a
    // caller branch on it without parsing prose.
    this.code = details.code ?? null;
    this.body = details.body ?? null;
  }
}

/**
 * @param {string} template
 * @param {Record<string, string | number>} params
 * @returns {string}
 */
export function fill(template, params) {
  return template.replace(/\{(\w+)\}/g, (_match, key) => {
    const value = params[key];
    if (value === undefined || value === null) {
      throw new ConnectError(`missing path parameter '${key}' for ${template}`);
    }
    return encodeURIComponent(String(value));
  });
}

/**
 * @param {string} baseUrl
 * @returns {boolean}
 */
export function isAcceptableBase(baseUrl) {
  let url;
  try {
    url = new URL(baseUrl);
  } catch {
    return false;
  }
  const host = url.hostname.replace(/^\[|\]$/g, "");
  const loopback = host === "127.0.0.1" || host === "::1" || host === "localhost";
  if (url.protocol === "https:") return true;
  // http is only allowed where the server would listen at all. `http://0.0.0.0` is not a client
  // address, and `http://example.com` would send the token in clear text.
  return url.protocol === "http:" && loopback;
}

/**
 * @param {string} name
 * @returns {string}
 */
function checkDatasetName(name) {
  if (!name || name.includes("/") || name.includes("\\") || name.startsWith(".")) {
    throw new ConnectError(`invalid dataset name: ${JSON.stringify(name)}`);
  }
  return name;
}

/**
 * @param {{baseUrl: string, token: string, fetch?: typeof fetch}} options
 */
export function createClient(options) {
  const { baseUrl, token } = options;
  const doFetch = options.fetch ?? globalThis.fetch;
  if (typeof doFetch !== "function") {
    throw new ConnectError("no fetch available: pass options.fetch on this runtime");
  }
  if (!baseUrl) throw new ConnectError("baseUrl is required");
  if (!isAcceptableBase(baseUrl)) {
    throw new ConnectError(
      `refusing base URL ${baseUrl}: use https, or http on 127.0.0.1 / ::1 / localhost`,
    );
  }
  if (!token || !token.trim()) {
    throw new ConnectError("a bearer token is required: the API has no unauthenticated path");
  }
  const root = baseUrl.replace(/\/+$/, "");
  const headers = () => ({
    Authorization: `Bearer ${token.trim()}`,
    Accept: "application/json",
  });

  /** @param {string} path @param {RequestInit} [init] */
  async function request(path, init = {}) {
    const response = await doFetch(root + path, { ...init, headers: { ...headers(), ...(init.headers ?? {}) } });
    if (!response.ok) {
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      const code = body && typeof body === "object" ? body.error ?? null : null;
      throw new ConnectError(`${response.status} ${response.statusText} on ${path}`, {
        status: response.status,
        code,
        body,
      });
    }
    return response;
  }

  return {
    /** @returns {Promise<{status: string, tool: string, version: string}>} */
    async health() {
      return (await request(PATHS.health)).json();
    },

    /** @returns {Promise<Array<Record<string, unknown>>>} */
    async datasets() {
      const payload = await (await request(PATHS.datasets)).json();
      return payload.datasets ?? [];
    },

    /** @param {string} name */
    async manifest(name) {
      return (await request(fill(PATHS.manifest, { name: checkDatasetName(name) }))).json();
    },

    /** @param {string} name */
    async quality(name) {
      return (await request(fill(PATHS.quality, { name: checkDatasetName(name) }))).json();
    },

    /**
     * One page of ticks.
     * @param {string} name
     * @param {{limit?: number, after?: number|null, contract?: string|null}} [page]
     */
    async ticks(name, page = {}) {
      const query = new URLSearchParams();
      if (page.limit !== undefined) query.set("limit", String(page.limit));
      if (page.after !== undefined && page.after !== null) query.set("after", String(page.after));
      if (page.contract) query.set("contract", page.contract);
      const path = fill(PATHS.ticks, { name: checkDatasetName(name) });
      const suffix = query.toString() ? `?${query}` : "";
      return (await request(path + suffix)).json();
    },

    /**
     * Every tick of a dataset, page by page.
     *
     * `has_more` is the stop condition and `next_after` is the cursor. If the API ever answers a
     * page whose cursor does not advance, this throws instead of looping forever — a client that
     * spins on a server bug looks like a slow export, not like a bug.
     *
     * @param {string} name
     * @param {{limit?: number, contract?: string|null, maxPages?: number}} [options]
     */
    async *iterateTicks(name, options = {}) {
      const { limit = 1000, contract = null, maxPages = 10_000 } = options;
      let after = null;
      for (let pageIndex = 0; pageIndex < maxPages; pageIndex += 1) {
        const page = await this.ticks(name, { limit, after, contract });
        for (const row of page.ticks ?? []) yield row;
        if (!page.has_more) return;
        if (page.next_after === undefined || page.next_after === null || page.next_after === after) {
          throw new ConnectError(
            `the API said has_more but the cursor did not advance (after=${after}); refusing to loop`,
            { code: "CURSOR_STALLED" },
          );
        }
        after = page.next_after;
      }
      throw new ConnectError(`stopped after ${maxPages} pages; raise maxPages deliberately`);
    },

    /** @returns {Promise<Array<Record<string, unknown>>>} */
    async jobs() {
      const payload = await (await request(PATHS.jobs)).json();
      return payload.jobs ?? [];
    },

    /** @param {string} id */
    async job(id) {
      return (await request(fill(PATHS.job, { job_id: id }))).json();
    },

    /**
     * Server-sent events: one `job` event per state change, plus the opening `hello`.
     *
     * The parser keeps a buffer across chunks, because an event boundary arrives wherever the
     * network decides — a parser that splits per chunk loses exactly the events that arrive in
     * the same read as another one.
     *
     * @param {{signal?: AbortSignal}} [options]
     */
    async *events(options = {}) {
      const response = await request(PATHS.events, {
        headers: { Accept: "text/event-stream" },
        signal: options.signal,
      });
      const body = response.body;
      if (!body || typeof body.getReader !== "function") {
        throw new ConnectError("this runtime cannot stream: no response body reader");
      }
      const reader = body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          let boundary = buffer.indexOf("\n\n");
          while (boundary !== -1) {
            const block = buffer.slice(0, boundary);
            buffer = buffer.slice(boundary + 2);
            const parsed = parseEventBlock(block);
            if (parsed) yield parsed;
            boundary = buffer.indexOf("\n\n");
          }
        }
      } finally {
        reader.releaseLock();
      }
    },
  };
}

/**
 * One `event:`/`data:` block. Comments (`: keepalive`) and unknown fields are ignored.
 * @param {string} block
 * @returns {{event: string, data: unknown} | null}
 */
export function parseEventBlock(block) {
  let event = "message";
  const dataLines = [];
  for (const line of block.split("\n")) {
    if (!line || line.startsWith(":")) continue;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    const value = colon === -1 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") event = value;
    else if (field === "data") dataLines.push(value);
  }
  if (dataLines.length === 0) return null;
  const raw = dataLines.join("\n");
  let data = raw;
  try {
    data = JSON.parse(raw);
  } catch {
    // Not JSON: hand the text back rather than dropping the event.
  }
  return { event, data };
}
