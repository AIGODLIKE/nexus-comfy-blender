#include "common/surface/browser_state_tracker.h"

#include <utility>

#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "include/cef_frame.h"

void BrowserStateTracker::SetUrl(std::string url) {
  url_ = std::move(url);
}

void BrowserStateTracker::SetTitle(std::string title) {
  title_ = std::move(title);
}

void BrowserStateTracker::SetLoadingState(CefRefPtr<CefBrowser> browser,
                                          bool loading,
                                          bool can_go_back,
                                          bool can_go_forward) {
  loading_ = loading;
  can_go_back_ = can_go_back;
  can_go_forward_ = can_go_forward;
  if (browser) {
    CefRefPtr<CefFrame> frame = browser->GetMainFrame();
    if (frame) {
      url_ = frame->GetURL().ToString();
    }
  }
}

void BrowserStateTracker::RefreshFromBrowser(CefRefPtr<CefBrowser> browser) {
  if (!browser) {
    return;
  }
  CefRefPtr<CefFrame> frame = browser->GetMainFrame();
  if (frame) {
    url_ = frame->GetURL().ToString();
  }
  can_go_back_ = browser->CanGoBack();
  can_go_forward_ = browser->CanGoForward();
  loading_ = browser->IsLoading();
}

std::string BrowserStateTracker::EncodedPayload() const {
  const std::string json = BrowserStateJson(
      url_, title_, can_go_back_, can_go_forward_, loading_);
  return EncodeBase64String(json);
}
