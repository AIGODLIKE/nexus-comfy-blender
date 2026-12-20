// SPDX-FileCopyrightText: 2026 ACGGIT
// SPDX-License-Identifier: Apache-2.0

#import <Cocoa/Cocoa.h>
#import <ApplicationServices/ApplicationServices.h>

#include <string>
#include <utility>
#include "include/cef_application_mac.h"
#include "include/cef_command_line.h"
#include "include/wrapper/cef_helpers.h"
#include "include/wrapper/cef_library_loader.h"
#include "app/command_line_config.h"
#include "probe_app.h"

@interface ProbeApplication : NSApplication <CefAppProtocol> {
 @private
  BOOL handlingSendEvent_;
}
@end

@implementation ProbeApplication
- (BOOL)isHandlingSendEvent {
  return handlingSendEvent_;
}

- (void)setHandlingSendEvent:(BOOL)handlingSendEvent {
  handlingSendEvent_ = handlingSendEvent;
}

- (void)sendEvent:(NSEvent*)event {
  CefScopedSendingEvent sendingEventScoper;
  [super sendEvent:event];
}
@end

static void MakeCurrentProcessAccessory() {
  ProcessSerialNumber psn = {0, kCurrentProcess};
  TransformProcessType(&psn, kProcessTransformToUIElementApplication);
}

int main(int argc, char* argv[]) {
  MakeCurrentProcessAccessory();

  CefScopedLibraryLoader library_loader;
  if (!library_loader.LoadInMain()) {
    return 1;
  }

  CefMainArgs main_args(argc, argv);

  @autoreleasepool {
    [ProbeApplication sharedApplication];
    CHECK([NSApp isKindOfClass:[ProbeApplication class]]);
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];

    CefSettings settings;
    settings.windowless_rendering_enabled = true;
    settings.background_color = CefColorSetARGB(0, 0, 0, 0);

#if !defined(CEF_USE_SANDBOX)
    settings.no_sandbox = true;
#endif

    CefRefPtr<CefCommandLine> command_line = CefCommandLine::CreateCommandLine();
    command_line->InitFromArgv(argc, argv);
    CommandLineConfig runtime_config =
        CommandLineConfig::FromCommandLine(command_line);
    const std::string cef_root_dir =
        command_line->GetSwitchValue("nexus-web-ui-cef-root-dir").ToString();
    const std::string cef_cache_path =
        command_line->GetSwitchValue("nexus-web-ui-cache-dir").ToString();
    if (cef_root_dir.empty() || cef_cache_path.empty()) {
      return 2;
    }
    CefString(&settings.root_cache_path) = cef_root_dir;
    CefString(&settings.cache_path) = cef_cache_path;

    CefRefPtr<ProbeApp> app(new ProbeApp(std::move(runtime_config)));

    if (!CefInitialize(main_args, settings, app.get(), nullptr)) {
      return CefGetExitCode();
    }

    CefRunMessageLoop();

    CefShutdown();
  }

  return 0;
}
