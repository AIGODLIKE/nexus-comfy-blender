#include "common/surface/popup_browser.h"

#include "include/base/cef_callback.h"
#include "include/cef_life_span_handler.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

class PopupBrowserClient : public CefClient, public CefLifeSpanHandler {
 public:
  PopupBrowserClient(std::shared_ptr<PopupBrowserOwner> owner,
                     PopupBrowserOwner::Key key)
      : owner_(std::move(owner)), key_(key) {}

  CefRefPtr<CefLifeSpanHandler> GetLifeSpanHandler() override { return this; }

  bool OnBeforePopup(CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame>,
      int popup_id, const CefString&, const CefString&,
      WindowOpenDisposition, bool, const CefPopupFeatures&, CefWindowInfo&,
      CefRefPtr<CefClient>& client, CefBrowserSettings&,
      CefRefPtr<CefDictionaryValue>& extra_info, bool*) override {
    return PreparePopupBrowser(owner_, browser->GetIdentifier(), popup_id, client, extra_info);
  }

  void OnBeforePopupAborted(CefRefPtr<CefBrowser> browser, int popup_id) override {
    owner_->Retire({browser->GetIdentifier(), popup_id});
  }

  void OnAfterCreated(CefRefPtr<CefBrowser> browser) override {
    CEF_REQUIRE_UI_THREAD();
    owner_->Created(key_, [browser] {
      // CEF is still constructing its platform delegate in OnAfterCreated.
      CefPostTask(TID_UI, base::BindOnce([](CefRefPtr<CefBrowser> target) {
        if (target->IsValid()) target->GetHost()->CloseBrowser(true);
      }, browser));
    });
  }

  void OnBeforeClose(CefRefPtr<CefBrowser>) override {
    CEF_REQUIRE_UI_THREAD();
    owner_->Retire(key_);
  }

 private:
  ~PopupBrowserClient() override {
    // CEF can discard a pending client without an abort callback when its
    // opener is destroyed. Release that reservation on the owning UI thread.
    if (CefCurrentlyOn(TID_UI)) owner_->Retire(key_);
    else CefPostTask(TID_UI, base::BindOnce(
        [](std::shared_ptr<PopupBrowserOwner> owner, PopupBrowserOwner::Key key) {
          owner->Retire(key);
        }, owner_, key_));
  }
  std::shared_ptr<PopupBrowserOwner> owner_;
  PopupBrowserOwner::Key key_;
  IMPLEMENT_REFCOUNTING(PopupBrowserClient);
  DISALLOW_COPY_AND_ASSIGN(PopupBrowserClient);
};

}  // namespace

bool PreparePopupBrowser(const std::shared_ptr<PopupBrowserOwner>& owner,
                         int opener_id, int popup_id,
                         CefRefPtr<CefClient>& client,
                         CefRefPtr<CefDictionaryValue>& extra_info) {
  CEF_REQUIRE_UI_THREAD();
  const PopupBrowserOwner::Key key{opener_id, popup_id};
  if (!owner->Reserve(key)) return true;
  client = new PopupBrowserClient(owner, key);
  extra_info = nullptr;
  return false;
}

}  // namespace nexus_web_helper
