#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_BROWSER_STATE_TRACKER_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_BROWSER_STATE_TRACKER_H_

#include <string>

#include "include/cef_browser.h"

class BrowserStateTracker {
 public:
  void SetUrl(std::string url);
  void SetTitle(std::string title);
  void SetLoadingState(CefRefPtr<CefBrowser> browser,
                       bool loading,
                       bool can_go_back,
                       bool can_go_forward);
  void RefreshFromBrowser(CefRefPtr<CefBrowser> browser);
  std::string EncodedPayload() const;

 private:
  std::string url_;
  std::string title_;
  bool loading_ = false;
  bool can_go_back_ = false;
  bool can_go_forward_ = false;
};

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_BROWSER_STATE_TRACKER_H_
