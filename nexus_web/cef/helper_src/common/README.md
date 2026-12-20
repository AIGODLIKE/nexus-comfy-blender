# Shared Web Helper Source

This directory owns the platform-neutral Web Helper rules used by the macOS
and Windows runtime targets. `NexusWebHelperCommon` is a static library with an
explicit source list; both real Helper targets link it, while the macOS frame
broker remains independent.

## Ownership

- `contract/` owns the control-line model/parser, base64 and event payload
  encoding, standard-output encoding, and the checked upstream event-ring
  writer.
- `runtime/` owns browser-state context reuse, resource-store layout, resource
  identity, budgets, manifests, scheme behavior, rejection policy, and WebUI
  event queueing/coalescing.
- `surface/` owns browser-state transitions, local-document policy, and WebUI
  script construction.
- `tests/` is the native behavior harness run by both platform build entries.

Platform directories retain only operating-system or lifecycle adapters, such
as digest providers, secure filesystem access, mapped-memory setup, CEF task
scheduling, clocks, and native window integration. Common code must not include
platform headers, inspect platform paths, own native handles, or branch on
platform macros.
