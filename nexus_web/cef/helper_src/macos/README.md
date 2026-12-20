# macOS Nexus UI Web Runtime Source

This directory is the canonical macOS CEF helper runtime source used for the
local `NexusWebUIRuntime.app` build.

## Build

For a new checkout, complete [development setup](../../../../docs/en/gate.md#first-time-development-setup)
and [Mac compile setup](../../../../docs/en/runtime.md#maintainer-compile-setup)
before using the build commands below.

Use the CEF binary SDK version and SHA-256 recorded in
[`cef_version.toml`](../../cef_version.toml). Keep the extracted SDK and build
outputs outside the tracked source files. The build requires the repository
Python environment (`.venv`), CMake, Ninja, and a C++20-capable macOS toolchain.
The pinned GodwinMix CEF 154 SDK was built into the Nexus helper using Xcode 27.2 and the macOS 27.2 SDK. Nexus UI Web targets macOS 13.
From the repository root, build the Release configuration used for packaging:

```sh
export NEXUS_WEB_CODESIGN_IDENTITY="your fixed project signing identity"
.venv/bin/python3 nexus_web/build_scripts/macos/build_helper.py \
  --cef-root /path/to/extracted-cef-sdk \
  --build-dir /path/to/helper-build \
  --config Release \
  --no-install
```

The build uses this directory as the canonical source. This example builds
and signs a complete candidate under `<build-dir>/Release/candidate/`, without
changing the active user-level installation. Configure the project's fixed
signing certificate explicitly; missing, unavailable and ad-hoc identities are
rejected before compilation. Nested code is signed individually from the
inside out and then deeply verified. `--compile-only` instead checks compilation
without signing or assembling a delivery candidate.
Omitting `--no-install` also installs the result into the user-level runtime
store and updates `current.json`. Runtime ZIP packaging is a separate step; see
[runtime architecture](../../../../docs/en/runtime.md#packaging-boundary).

## Runtime responsibilities

The helper owns CEF browser shutdown. Python passes a host lease through
`--nexus-web-ui-host-pid` and `--nexus-web-ui-host-watchdog-fd`; when the Blender host exits,
the helper closes the browser and reaches `CefShutdown()` before process exit.

Python passes helper-scoped CEF data through `--nexus-web-ui-cef-root-dir` and the
global fallback cache through `--nexus-web-ui-cache-dir`. Helper launch does not
carry page or surface data. Formal Web browsers are created only by the control
protocol's `create_surface` command. The helper passes a per-key `CefRequestContext`
to `CreateBrowser`. Ephemeral keys select an in-memory profile. Other keys use
`{cef_root_dir}/bs-<128-bit digest of the key>` for their profile.

Python passes `--nexus-web-ui-timing-file` and `--nexus-web-ui-helper-key` for startup
diagnostics. The helper appends page load, first paint, surface creation, and
surface close events to the shared `timing.jsonl` without enabling Chromium
trace by default.

## Source layout

- `contract/` owns helper protocol facts: launch/runtime config, control
  parsing, event line formats, timing/browser-state JSON helpers, and Mach
  message constants.
- `app/` owns process-level command-line parsing.
- `runtime/` owns helper-process state: control FIFO reading, ACK/event/timing
  output, browser-state `CefRequestContext` reuse, host lease checks, and
  surface routing.
- `surface/` owns per-browser behavior: the thin CEF callback adapter,
  input dispatch, browser state tracking, WebUI bridge JavaScript, and frame
  pipeline.

`HelperRuntime` is the helper-process owner. `CefSurfaceClient` is the thin CEF
callback adapter for one browser. File output goes through `EventSink`, control
FIFO reads go through `ControlServer`, CEF request contexts go through
`BrowserStateStore`, and macOS IOSurface Mach-port frame handoff goes through
`MacOSFrameTransport`.
