#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_POPUP_BROWSER_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_POPUP_BROWSER_H_

#include <functional>
#include <map>
#include <memory>
#include <utility>
#include <vector>

#include "include/cef_client.h"

namespace nexus_web_helper {

// One surface owns its ordinary CEF popups, including pending and nested ones.
// No surface IDs, page initialization or trusted bridge state live here.
class PopupBrowserOwner {
 public:
  using Key = std::pair<int, int>;  // Opener browser ID and CEF popup ID.
  using Close = std::function<void()>;
  explicit PopupBrowserOwner(std::function<void(bool)> activity)
      : activity_(std::move(activity)) {}

  bool Reserve(Key key) {
    if (closed_ || !popups_.emplace(key, Close{}).second) return false;
    activity_(true);
    return true;
  }
  void Created(Key key, Close close) {
    const auto found = popups_.find(key);
    if (found == popups_.end()) return;
    found->second = std::move(close);
    if (closed_) {
      const Close request_close = found->second;
      request_close();
    }
  }
  void Retire(Key key) {
    if (popups_.erase(key)) activity_(false);
  }
  void CloseAll() {
    if (closed_) return;
    closed_ = true;
    // Closing can synchronously retire an entry. Never iterate live callbacks.
    std::vector<Close> closes;
    for (const auto& entry : popups_) {
      if (entry.second) closes.push_back(entry.second);
    }
    for (const auto& close : closes) close();
  }

 private:
  bool closed_ = false;
  std::map<Key, Close> popups_;
  std::function<void(bool)> activity_;
};

// Preserves CEF's navigation, request context and web opener semantics, but
// replaces the inherited surface client and renderer metadata.
bool PreparePopupBrowser(const std::shared_ptr<PopupBrowserOwner>& owner,
                         int opener_id, int popup_id,
                         CefRefPtr<CefClient>& client,
                         CefRefPtr<CefDictionaryValue>& extra_info);

}  // namespace nexus_web_helper
#endif
