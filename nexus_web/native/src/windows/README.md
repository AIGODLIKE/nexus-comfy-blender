# Windows Native Bridge Source

This directory contains the Windows implementation of the Nexus UI Web native
bridge.

## Responsibilities

- The Windows bridge is built from the `nexus_web_bridge_windows*` C/C++ source
  set. Shared/GPU ABI entry points stay in `nexus_web_bridge_windows.c`;
  lifecycle entry points stay in `nexus_web_bridge_windows_teardown.c`, and the
  isolated cursor ABI entry points stay with their implementation unit.
- Helper-to-host upstream channel reads live in
  `nexus_web_bridge_windows_upstream.c`, shared Windows/CRT helpers live in
  `nexus_web_bridge_windows_util.c`, slot texture cleanup lives in
  `nexus_web_bridge_windows_slot.c`, the per-window cursor lease lives in
  `nexus_web_bridge_windows_cursor.c`, and Blender symbol configuration lives in
  `nexus_web_bridge_windows_symbols.c`.
- `nexus_web_bridge_windows_vk_transaction.cpp` owns the authenticated Vulkan
  frame transaction. Borrowed Blender context identity and final drawability
  live in `nexus_web_bridge_windows_vk_context.cpp`; external-image capability
  queries live in `nexus_web_bridge_windows_vk_external.cpp`; reusable Vulkan
  resource transactions stay in `nexus_web_bridge_windows_vk_resource.cpp`.
  Pure result/state policy and the composite imported-image owner are private
  headers shared with the native fixture, while low-level GPU command recording,
  result classification and queue submission stay in the Vulkan C units.
- The Windows path imports the helper-published D3D11 shared texture through
  the active Blender GPU backend (Vulkan or OpenGL) and draws it in the Web
  window area.
- CPU pixel upload is kept only for explicit diagnostics and probes.

For a new checkout, complete [development setup](../../../../docs/en/gate.md#first-time-development-setup)
and [Windows compile setup](../../../../docs/en/runtime.md#maintainer-compile-setup)
before using the build commands below.

Build the Windows bridge with:

```powershell
nexus_web\build_scripts\windows\Build-WindowsBridgeMinimal.ps1
```

Build the Windows CEF helper with:

```powershell
nexus_web\build_scripts\windows\Build-NexusWebUIRuntime.ps1
```

Run these scripts from "Developer PowerShell for VS 2022" so `cl.exe` and the
Windows SDK headers are available. The native bridge also requires the
Vulkan SDK, including `Include/vulkan/vulkan.h` and `Lib/vulkan-1.lib`; pass
`-VulkanSdk <sdk-root>` or set `VULKAN_SDK`. For the CEF helper prerequisites,
see [its build notes](../../../cef/helper_src/windows/runtime/README.md#构建).
