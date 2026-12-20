#ifndef CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_INPUT_DISPATCHER_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_INPUT_DISPATCHER_H_

#include "include/cef_browser.h"
#include "common/contract/control_protocol.h"

struct InputDispatchResult {
  bool handled = false;
  bool browser_state_changed = false;
};

InputDispatchResult DispatchSurfaceInput(CefRefPtr<CefBrowser> browser,
                                         const ControlCommand& command,
                                         int* width,
                                         int* height,
                                         double* scale_factor,
                                         int* ime_composition_caret);

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_INPUT_DISPATCHER_H_
