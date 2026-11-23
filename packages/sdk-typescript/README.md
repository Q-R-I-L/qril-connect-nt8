# @qril/connect-contracts

TypeScript types for the records QRIL Connect writes: bars, ticks, executions, positions, account
snapshots, manifests and quality reports. They are **generated from the JSON Schemas** in
`packages/data-contracts/schema` — this package contains no hand-written contract.

```bash
npm run check        # prove contracts.ts still agrees with the schemas
```

`src/contracts.ts` is owned by the generator:

```bash
qrconnect types              # regenerate the Python and TypeScript bindings
qrconnect types --check      # exit 1 when either binding is stale (CI gate)
```

What the types say, and why:

- **Required means required.** A field is optional (`?`) only when the schema does not list it in
  `required`. It is not a judgement about importance.
- **`null` survives.** A field declared `["string", "null"]` becomes `string | null`; `null` means
  "reported as absent", which is not the same as `undefined` ("not sent") or `""`.
- **Enums are closed unions**, so a value the schema does not know cannot compile.
- **Numbers are `number`.** Microsecond timestamps (`bar_utc_us`, `as_of_utc_us`) exceed
  `Number.MAX_SAFE_INTEGER` only above the year 2255; until then they are exact. A consumer that
  stores them as strings must convert explicitly.
- **No index signature.** Every schema is `additionalProperties: false`: an unknown key is a
  contract violation, not an extension point.

This package is types only. There is no client, no runtime validation and no default endpoint: the
local API is loopback-only and needs a bearer token, and guessing a client contract before the
endpoint contract exists is exactly the kind of invention this project refuses. Runtime validation
belongs to the agent (`qrconnect validate`), which reports `PASS` / `FAIL` / `UNKNOWN`.
