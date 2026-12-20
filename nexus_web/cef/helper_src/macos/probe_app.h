#ifndef CEF_TESTS_NEXUS_CEF_PROBE_PROBE_APP_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_PROBE_APP_H_

#include <memory>

#include "app/command_line_config.h"
#include "common/surface/webui_renderer_context.h"
#include "include/cef_app.h"
#include "runtime/helper_runtime.h"

class ProbeApp : public CefApp,
                 public CefBrowserProcessHandler,
                 public CefRenderProcessHandler {
 public:
  ProbeApp();
  explicit ProbeApp(CommandLineConfig config);

  CefRefPtr<CefBrowserProcessHandler> GetBrowserProcessHandler() override {
    return this;
  }

  CefRefPtr<CefRenderProcessHandler> GetRenderProcessHandler() override {
    return this;
  }

  void OnBeforeCommandLineProcessing(
      const CefString& process_type,
      CefRefPtr<CefCommandLine> command_line) override;
  void OnRegisterCustomSchemes(CefRawPtr<CefSchemeRegistrar> registrar) override;
  void OnContextInitialized() override;
  void OnBrowserCreated(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefDictionaryValue> extra_info) override;
  void OnBrowserDestroyed(CefRefPtr<CefBrowser> browser) override;
  bool OnProcessMessageReceived(CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame> frame,
      CefProcessId source, CefRefPtr<CefProcessMessage> message) override {
    return renderer_context_.OnProcessMessageReceived(browser, frame, source, message);
  }
  void OnContextCreated(CefRefPtr<CefBrowser> browser,
                        CefRefPtr<CefFrame> frame,
                        CefRefPtr<CefV8Context> context) override;
  void OnContextReleased(CefRefPtr<CefBrowser> browser,
                         CefRefPtr<CefFrame> frame,
                         CefRefPtr<CefV8Context> context) override;
  void OnFocusedNodeChanged(CefRefPtr<CefBrowser> browser,
                            CefRefPtr<CefFrame> frame,
                            CefRefPtr<CefDOMNode> node) override;

 private:
  std::unique_ptr<CommandLineConfig> command_line_config_;
  CefRefPtr<HelperRuntime> surface_manager_;
  nexus_web_helper::WebUIRendererContext renderer_context_{true};

  IMPLEMENT_REFCOUNTING(ProbeApp);
  DISALLOW_COPY_AND_ASSIGN(ProbeApp);
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_PROBE_APP_H_
