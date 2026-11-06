# THIRD_PARTY_NOTICES

Components this project depends on, with their own terms. Nothing here is
redistributed as part of a release artefact unless explicitly stated.

## Build-time only (not shipped)

| Component | Version | Licence | Use |
|---|---|---|---|
| `Microsoft.NETFramework.ReferenceAssemblies` | 1.0.3 | MIT | reference assemblies so the add-on project compiles without a Windows machine; `PrivateAssets=all`, never copied to output |
| `System.Text.Json` (NuGet, netstandard2.0 target) | 8.0.5 | MIT | JSON for the shared library on non-Windows targets |
| .NET SDK | 8.0.x | MIT | build |

## Provided by the host installation (never bundled)

| Component | Licence | Use |
|---|---|---|
| NinjaTrader 8 assemblies (`NinjaTrader.Core`, `System.Text.Json`, `System.Memory`, `System.Buffers`, `System.Runtime.CompilerServices.Unsafe`, `System.Text.Encodings.Web`) | proprietary, NinjaTrader Group, LLC | referenced with `Private=false` from the installed NinjaTrader directory at build time; **never** copied into the repository, a release archive or a NuGet package |

Rationale: the add-on must not place a second `System.Text.Json` in the user's
`Custom` folder — that collides with NinjaTrader's own assemblies and breaks the
user's NinjaScript compilation. Binding to the host's copies is both the
technically correct and the licence-clean choice.

## Documentation references

NinjaTrader's distribution documentation was read to build the import archive
(DLLs in the archive root plus `AdditionalReferences.txt`). No text or code from
it is reproduced here.

## Rules for adding a dependency

1. Licence must be compatible with Apache-2.0 distribution (MIT, BSD, Apache-2.0,
   ISC: fine. GPL/AGPL in a linked component: not fine here).
2. It must be listed in this file in the same pull request that adds it.
3. No dependency may phone home. Anything that transmits data must be opt-in and
   documented in `SECURITY.md`.
