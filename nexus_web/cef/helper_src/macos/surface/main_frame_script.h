#ifndef CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MAIN_FRAME_SCRIPT_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MAIN_FRAME_SCRIPT_H_

#include <string>

#include "include/cef_browser.h"
bool ExecuteMainFrameScript(CefRefPtr<CefBrowser> browser,
                            const std::string& script);

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_MAIN_FRAME_SCRIPT_H_
