// SPDX-FileCopyrightText: 2026 ACGGIT
// SPDX-License-Identifier: Apache-2.0

#include "include/cef_app.h"
#include "include/wrapper/cef_library_loader.h"
#include "probe_app.h"

#if defined(CEF_USE_SANDBOX)
#include "include/cef_sandbox_mac.h"
#endif

int main(int argc, char* argv[]) {
#if defined(CEF_USE_SANDBOX)
  CefScopedSandboxContext sandbox_context;
  if (!sandbox_context.Initialize(argc, argv)) {
    return 1;
  }
#endif

  CefScopedLibraryLoader library_loader;
  if (!library_loader.LoadInHelper()) {
    return 1;
  }

  CefMainArgs main_args(argc, argv);
  CefRefPtr<ProbeApp> app(new ProbeApp);
  return CefExecuteProcess(main_args, app.get(), nullptr);
}
