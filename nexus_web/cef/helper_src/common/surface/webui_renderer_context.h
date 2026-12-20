#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_RENDERER_CONTEXT_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_RENDERER_CONTEXT_H_

#include <memory>
#include <string>
#include <utility>
#include <vector>

#include "common/surface/webui_context.h"
#include "include/cef_browser.h"
#include "include/cef_dom.h"
#include "include/cef_v8.h"

namespace nexus_web_helper {
class PageReceivers;
class RendererUpstreams;

class WebUIRendererContext {
 public:
  // Renderer-thread-only. Browser and V8 references are retained only until
  // their matching CEF destruction/release callbacks.
  explicit WebUIRendererContext(bool enable_native_select);

  void OnBrowserCreated(CefRefPtr<CefBrowser> browser,
                        CefRefPtr<CefDictionaryValue> extra_info);
  void OnBrowserDestroyed(CefRefPtr<CefBrowser> browser);
  void OnContextCreated(CefRefPtr<CefBrowser> browser,
                        CefRefPtr<CefFrame> frame,
                        CefRefPtr<CefV8Context> context);
  void OnContextReleased(CefRefPtr<CefBrowser> browser,
                         CefRefPtr<CefFrame> frame,
                         CefRefPtr<CefV8Context> context);
  void OnFocusedNodeChanged(CefRefPtr<CefBrowser> browser,
                            CefRefPtr<CefFrame> frame,
                            CefRefPtr<CefDOMNode> node);
  bool OnProcessMessageReceived(CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame> frame,
                                CefProcessId source, CefRefPtr<CefProcessMessage> message);

 private:
  struct BrowserRecord {
    CefRefPtr<CefBrowser> browser;
    WebUIBrowserMetadata metadata;
  };

  struct ContextRecord {
    CefRefPtr<CefBrowser> browser;
    std::string frame_id;
    CefRefPtr<CefV8Context> context;
    WebUIContextIdentity identity;
    std::vector<CefRefPtr<CefV8Value>> cleanup;
    std::vector<std::pair<std::string, CefRefPtr<CefV8Value>>> exports;
    std::shared_ptr<bool> bindings_active = std::make_shared<bool>(false);
    CefRefPtr<CefV8Value> release_listener;
    CefRefPtr<CefV8Value> remove_listener;
    bool lifecycle_released = false;
    bool deferred_reported = false;
    std::shared_ptr<PageReceivers> receivers;
  };

  bool ReceivePageData(CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args);
  std::string ReleaseResources(ContextRecord& record);
  void ReleasePage(const std::string& context_token);
  void FailCommunication(const std::string& context_token, const std::string& failure = "communication");
  void CompleteDeferredInitialization(const std::string& context_token, bool success);
  bool InstallBindings(ContextRecord& record);
  bool InstallScripts(ContextRecord& record, const WebUIBrowserMetadata& metadata,
                      std::string* failure);
  const WebUIBrowserMetadata* BrowserMetadata(
      CefRefPtr<CefBrowser> browser) const;
  const WebUIContextIdentity* ContextIdentity(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame) const;
  void SendContextLifecycle(CefRefPtr<CefFrame> frame,
                            const WebUIBrowserMetadata& metadata,
                            const WebUIContextIdentity& identity,
                            const char* message_name,
                            const std::string& failure = {}) const;

  const bool enable_native_select_;
  std::shared_ptr<RendererUpstreams> upstreams_;
  std::vector<BrowserRecord> browser_records_;
  std::vector<ContextRecord> context_records_;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_WEBUI_RENDERER_CONTEXT_H_
