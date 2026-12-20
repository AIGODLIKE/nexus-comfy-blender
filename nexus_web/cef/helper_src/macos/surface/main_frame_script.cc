#include "surface/main_frame_script.h"

#include "include/cef_frame.h"

bool ExecuteMainFrameScript(CefRefPtr<CefBrowser> browser,
                            const std::string& script) {
  if (!browser || script.empty()) {
    return false;
  }
  CefRefPtr<CefFrame> frame = browser->GetMainFrame();
  if (!frame) {
    return false;
  }

  // No per-call logging here: this runs once per downstream WebUI message,
  // and an stderr line per message floods helper.log.
  frame->ExecuteJavaScript(script, frame->GetURL(), 0);
  return true;
}
