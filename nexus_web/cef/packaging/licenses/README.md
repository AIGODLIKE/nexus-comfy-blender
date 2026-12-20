# Runtime Package Legal Files

Every runtime carries the project notice (`NEXUS_UI_WEB_NOTICE.txt`), the CEF
license (`LICENSE.txt`) and Chromium's third-party credits (`CREDITS.html`).
New standalone runtime releases grant Apache-2.0 only for ACGGIT's own code.
The CEF and Chromium materials retain their upstream licenses and credits.

Starting with macOS 0.2.16 the sole project license file in the package is
`NEXUS_UI_WEB_APACHE-2.0.txt`. The original macOS 0.2.14 and 0.2.15 packages
carry both Apache and GPL project texts. Earlier macOS packages retain their
original GPL notice and text. Windows 0.2.14 and later carry only the project
Apache license. Windows 0.2.13 used a dual license and earlier packages retain
their original GPL terms.

Windows x64 runtime packages must also carry:

```text
WINDOWS_THIRD_PARTY_NOTICES.txt
WINDOWS_RUNTIME_COMPONENTS.json
DIRECTX_SHADER_COMPILER_LICENSE.txt
DIRECTX_SHADER_COMPILER_THIRD_PARTY_NOTICES.txt
```

- The project Apache license is copied from `nexus_web/LICENSE`. Packages that
  grant a project GPL license include its text from the root `COPYING`.
- `NEXUS_UI_WEB_NOTICE.txt` states the license grants for the ACGGIT-owned
  portions, preserves their copyright notice and provides the fixed
  third-party revisions and their build instructions.
- `LICENSE.txt` is the CEF license copied from the exact unpacked CEF binary
  distribution.
- `CREDITS.html` is the Chromium third-party credits file copied from the exact
  unpacked CEF binary distribution.
- `WINDOWS_THIRD_PARTY_NOTICES.txt` identifies Microsoft and graphics sidecars
  and maps them to their applicable terms.
- `WINDOWS_RUNTIME_COMPONENTS.json` records the exact Windows component source
  paths, versions, sizes, SHA-256 values, signature status, and notice coverage.
- The two DirectX Shader Compiler files preserve the official license and
  third-party notices for the DXC/DXIL versions present in the CEF package.

Windows stores the directory directly under `nexus_web_ui_runtime/`. macOS
stores it under `NexusWebUIRuntime.app/Contents/Resources/`.

The native runtime builders install the platform-appropriate files. Formal
distribution packaging must fail when any required file is missing or empty.
Project license texts must match the grants in that release and are checked
against their repository sources. Windows packaging additionally fails when an
audited component differs from its recorded source, size, or SHA-256.

Starting with macOS 0.2.17 and Windows 0.2.15, the licenses directory also supplies the matching CEF patch/build driver and
Chromium FFmpeg source with its platform configurations. Cache their exact
tarballs in the repository's ignored `CEF/upstream/` directory before
assembly. Use the CEF GitHub archive for the commit named in the platform
notice and the Chromium FFmpeg Gitiles archive for the specified revision.
The packagers verify the pinned SHA-256 for each file. For CEF 154 also cache the exact GodwinMix build-script archive from the commit in the notice. The names and SHA-256 values of all three archives are pinned in `nexus_web/build_scripts/_shared/runtime_licenses.py`. The two declarations and the release-specific Windows records are in `godwinmix/`. Install both `GODWINMIX_CEF_NOTICE_zh.md` and `GODWINMIX_CEF_NOTICE_en.md` with the runtime. The original CEF 150 records remain available for checking older packages.

The Windows packager installs `WINDOWS_PROJECT_NOTICE.txt` as
`NEXUS_UI_WEB_NOTICE.txt`. The company download service distributes the
accepted macOS and Windows packages and their shared V3 installer manifest.
Project sources are distributed separately through GitHub.

When only this notice changes, preserve the original build source identity,
build time and Windows build proof. On macOS, update a staging copy and
preserve the existing signing configuration when re-signing it. On Windows,
use `--no-update-helper-dir` to refresh only the candidate's file hashes.
Repackage through the native platform's existing validation path and compare
the original and candidate to confirm that program contents are unchanged.
Local packaging does not activate the candidate or update online downloads.
Use a new immutable ZIP identity and an incremented runtime revision when
publishing into an existing compatibility stream.
