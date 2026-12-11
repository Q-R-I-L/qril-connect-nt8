// Types for `client.js`, written by hand and checked against the implementation.
//
// `scripts/check-client.mjs` asserts that every exported function of the runtime has a
// declaration here and that every path template exists in `openapi.json`. That is not a type
// check — nothing in this build compiles the TypeScript — but it does catch the two drifts that
// actually happen: a method that exists only in one file, and a path that only exists in the
// client.

import type { ExportManifest, QualityReport, Tick } from "./contracts.ts";

export type JsonObject = Record<string, unknown>;

/** One entry of `/v1/datasets`: what the directory holds, from the manifest. */
export interface DatasetSummary {
  name: string;
  path: string;
  has_manifest: boolean;
  dataset_id?: string | null;
  exported_rows?: number | null;
  status?: string | null;
  created_at?: string | null;
  quality_status?: string | null;
}

export interface Health {
  status: string;
  tool: string;
  version: string;
}

/** One page of ticks. `next_after` is the cursor; `has_more` is the stop condition. */
export interface TickPage {
  dataset: string;
  contract: string | null;
  count: number;
  has_more: boolean;
  next_after: number | null;
  ticks: Tick[];
}

export interface TickPageOptions {
  limit?: number;
  after?: number | null;
  contract?: string | null;
}

export interface IterateTicksOptions {
  limit?: number;
  contract?: string | null;
  maxPages?: number;
}

/** A job as `/v1/jobs` reports it. Kept loose on purpose: the queue's fields are its own. */
export interface JobSummary extends JsonObject {
  job_id: string;
  state: string;
  kind?: string;
}

export interface ServerEvent {
  event: string;
  data: unknown;
}

export interface ClientOptions {
  /** `https://…`, or `http://127.0.0.1:8765` — anything else is refused. */
  baseUrl: string;
  /** The bearer token from `~/.local/state/qril-connect/api-token`. Sent as a header only. */
  token: string;
  /** Inject a fetch (tests, older runtimes). */
  fetch?: typeof fetch;
}

export interface ConnectClient {
  health(): Promise<Health>;
  datasets(): Promise<DatasetSummary[]>;
  manifest(name: string): Promise<ExportManifest>;
  quality(name: string): Promise<QualityReport>;
  ticks(name: string, page?: TickPageOptions): Promise<TickPage>;
  iterateTicks(name: string, options?: IterateTicksOptions): AsyncGenerator<Tick, void, void>;
  jobs(): Promise<JobSummary[]>;
  job(id: string): Promise<JobSummary>;
  events(options?: { signal?: AbortSignal }): AsyncGenerator<ServerEvent, void, void>;
}

export declare class ConnectError extends Error {
  status: number;
  code: string | null;
  body: unknown;
  constructor(message: string, details?: { status?: number; code?: string; body?: unknown });
}

export declare const PATHS: Readonly<Record<string, string>>;

export declare function createClient(options: ClientOptions): ConnectClient;
export declare function fill(template: string, params: Record<string, string | number>): string;
export declare function isAcceptableBase(baseUrl: string): boolean;
export declare function parseEventBlock(block: string): ServerEvent | null;
