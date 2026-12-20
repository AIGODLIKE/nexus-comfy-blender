# Windows Blender Symbol Resolver

This directory contains the complete Nexus UI Web source and build interface
for the Windows x64 Blender symbol resolver. The executable reads Blender PDB
files with its own bounded MSF/PDB/CodeView reader, uses vendored Zydis/Zycore
for instruction decoding, and returns JSON through the command-line process
interface implemented by `resolve_blender_symbols.py`.

The ACGGIT-owned implementation is pure Zig under `zig/`; the only vendored
third-party source is the decoder-only Zydis amalgamation under
`zig/vendor/zydis/`. Build inputs are pinned by `zig/toolchain.json`: a fixed
Zig 0.16.0 distribution and the recorded Zydis file hashes. No Visual Studio,
Windows SDK, CMake, Ninja, Git, or network access is required or used.

Before building, obtain the Zig archive pinned in
[`zig/toolchain.json`](zig/toolchain.json), verify its recorded SHA-256, and
extract it so the compiler is at
`Zig/zig-x86_64-windows-0.16.0/zig.exe` under the repository root. This directory
is ignored by Git. The driver uses that compiler without downloading it or
searching for a system Zig installation.

For Python installation and the repository environment, see [development setup](../../../../docs/en/gate.md#first-time-development-setup).
The full source-check dependencies are needed only when running the source gate.
For the resolver-only toolchain and compile-check route, see [Windows compile setup](../../../../docs/en/runtime.md#maintainer-compile-setup);
the other Windows native targets have separate prerequisites.
Then run the shared build driver:

```powershell
& .venv/Scripts/python.exe nexus_web/build_scripts/windows/zig_resolver_build.py `
    --cache-root C:/build/nexus-cache --output C:/build/blender_symbol_extractor.exe `
    --proof C:/build/resolver_build_proof.json
```

Run from the repository root, replacing the example output paths as needed.

The driver verifies the Zig executable and complete library-tree identity,
the vendored hashes, and the generated public targets before it builds with
`zig build`. It then audits the artifact (PE32+ console, whitelisted system DLL
imports, embedded icon/version resource, empty certificate table, no leaked
build-machine strings). Gate-side checks (`zig fmt`, host unit tests,
generated-target reconciliation, toolchain identity) live in
`nexus_web/build_scripts/windows/zig_resolver_checks.py`.

The resolver protocol and Python-side process adapter remain in the tracked
`resolve_blender_symbols.py` and `nexus_web/native/symbols/` sources. See
`THIRD_PARTY_LICENSES.md` for the component licenses.

The `zig-v3` strategies prove texture parameter provenance and store width,
cross-check the base-format getter, read the named `RGBA8` data entry, and
follow the shader selector to the actual bounded dispatch table. They fail on
ambiguous or unsupported shapes instead of guessing a table start or using
per-version offset lists. Production strategies are exercised by the existing
host test root, linked with the same vendored Zydis configuration.

A framework update must deliver the rebuilt embedded extractor. Updating only
the independently distributed runtime component does not update an older
add-on's extractor. Build identifiers invalidate older caches; forced rereads
bypass the current cache and retain one selected task through polling.
