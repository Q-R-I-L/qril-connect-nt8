// Contract gate for the TypeScript bindings, without a toolchain.
//
// `qrconnect types --check` already compares the generated file byte-for-byte with what the
// schemas produce. This script exists for the other direction: a JavaScript consumer that only
// has the package — no Python, no generator — can still prove that `src/contracts.ts` names
// exactly the fields and required-ness the schemas declare. Two independent checks on two
// implementations is the point; a single check that both trust is not evidence.
//
// Exit 0 = agree, exit 1 = drift, with the field that drifted.

import { readFileSync, readdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const packageRoot = join(here, "..");
const schemaDir = join(packageRoot, "..", "data-contracts", "schema");
const contractsFile = join(packageRoot, "src", "contracts.ts");

const typescript = readFileSync(contractsFile, "utf8");

function camel(fileName) {
  return fileName
    .replace(/\.schema\.json$/, "")
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join("");
}

function interfaceBody(name) {
  const match = new RegExp(`export interface ${name} \\{\\n([\\s\\S]*?)\\n\\}`).exec(typescript);
  if (!match) throw new Error(`no interface named ${name}`);
  return match[1];
}

function fields(body) {
  const out = new Map();
  for (const raw of body.split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("/**") || line.startsWith("*")) continue;
    const match = /^([A-Za-z_][A-Za-z0-9_]*)(\??): /.exec(line);
    if (!match) throw new Error(`unparseable field line: ${line}`);
    out.set(match[1], match[2] !== "?");
  }
  return out;
}

const problems = [];
let checked = 0;

for (const file of readdirSync(schemaDir).filter((f) => f.endsWith(".schema.json")).sort()) {
  const document = JSON.parse(readFileSync(join(schemaDir, file), "utf8"));
  const name = camel(file);
  const required = new Set(document.required ?? []);
  const declared = new Set(Object.keys(document.properties ?? {}));
  const generated = fields(interfaceBody(name));
  checked += 1;

  for (const field of declared) {
    if (!generated.has(field)) problems.push(`${name}.${field}: in the schema, missing from contracts.ts`);
  }
  for (const field of generated.keys()) {
    if (!declared.has(field)) problems.push(`${name}.${field}: in contracts.ts, missing from the schema`);
  }
  for (const [field, isRequired] of generated) {
    if (declared.has(field) && isRequired !== required.has(field)) {
      problems.push(`${name}.${field}: required=${required.has(field)} in the schema, required=${isRequired} in contracts.ts`);
    }
  }
}

if (problems.length > 0) {
  console.error(problems.join("\n"));
  console.error(`\n${problems.length} drift(s) across ${checked} schemas — run \`qrconnect types\` and commit`);
  process.exit(1);
}
console.log(`${checked} schemas, contracts.ts agrees`);
