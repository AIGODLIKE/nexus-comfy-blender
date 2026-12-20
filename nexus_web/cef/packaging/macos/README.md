# macOS Helper Packaging

This directory is reserved for macOS packaging assets for
`NexusWebUIRuntime.app`, separate from the helper source itself.

Packaging assets in this tree are Git-tracked inputs. The built helper app,
CEF framework, downloads, caches, build output, and staged runtime package stay
outside Git and are injected only by an explicit release staging flow.

First-time maintainers should follow [development setup](../../../../docs/en/gate.md#first-time-development-setup)
and [Mac compile setup](../../../../docs/en/runtime.md#maintainer-compile-setup)
before building a signed app for packaging.

The signed Release app is not a server ZIP by itself. Create the public runtime
ZIP only with `nexus_web/build_scripts/macos/package_runtime.py`; do not replace
that entry point with a manual `ditto` or Finder archive. The script excludes
resource forks, AppleDouble `._` files, and Finder metadata, requires a frozen-content source identity, the original native and bridge build proofs, and
all runtime legal files, verifies the app signature before packaging, then
extracts the ZIP through the product downloader and verifies the signature,
identity, legal files, and SHA-256 again. The final ZIP appears only after every
check succeeds. This entry point is local-only: it never uploads the ZIP or
changes a server manifest.

The identity records the original framework release and build source. A later
compatible framework release does not require changing these fields or the
component version. The proofs enter the app before final signing; post-signing file and ZIP hashes stay outside it. Offline package checks require neither the source checkout, private maintenance records, network access nor a signing private key. Packaging and installation copy the sealed app without rewriting its identity or signing it again. Preserve the original signed app when reusing it; native
inputs and package materials still require their applicable build and signing
validation.
