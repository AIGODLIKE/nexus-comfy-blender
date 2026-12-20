#include "probe_app.h"

#include <utility>

#include "common/runtime/resource_scheme.h"
#include "include/cef_command_line.h"
#include "include/wrapper/cef_helpers.h"

ProbeApp::ProbeApp() = default;

ProbeApp::ProbeApp(CommandLineConfig config)
    : command_line_config_(
          std::make_unique<CommandLineConfig>(std::move(config))) {}

void ProbeApp::OnBeforeCommandLineProcessing(
    const CefString& process_type,
    CefRefPtr<CefCommandLine> command_line) {
  if (!process_type.empty()) {
    return;
  }
  command_line->AppendSwitch("use-mock-keychain");
  command_line->AppendSwitchWithValue("autoplay-policy",
                                      "no-user-gesture-required");
}

void ProbeApp::OnRegisterCustomSchemes(
    CefRawPtr<CefSchemeRegistrar> registrar) {
  RegisterNexusWebResourceScheme(registrar);
}

void ProbeApp::OnContextInitialized() {
  CEF_REQUIRE_UI_THREAD();
  if (!command_line_config_) {
    return;
  }
  surface_manager_ =
      new HelperRuntime(std::move(command_line_config_->manager_config));
  command_line_config_.reset();
  surface_manager_->Start();
}

void ProbeApp::OnBrowserCreated(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefDictionaryValue> extra_info) {
  renderer_context_.OnBrowserCreated(browser, extra_info);
}

void ProbeApp::OnBrowserDestroyed(CefRefPtr<CefBrowser> browser) {
  renderer_context_.OnBrowserDestroyed(browser);
}

void ProbeApp::OnContextCreated(CefRefPtr<CefBrowser> browser,
                                CefRefPtr<CefFrame> frame,
                                CefRefPtr<CefV8Context> context) {
  renderer_context_.OnContextCreated(browser, frame, context);
}

void ProbeApp::OnContextReleased(CefRefPtr<CefBrowser> browser,
                                 CefRefPtr<CefFrame> frame,
                                 CefRefPtr<CefV8Context> context) {
  renderer_context_.OnContextReleased(browser, frame, context);
}

void ProbeApp::OnFocusedNodeChanged(CefRefPtr<CefBrowser> browser,
                                    CefRefPtr<CefFrame> frame,
                                    CefRefPtr<CefDOMNode> node) {
  renderer_context_.OnFocusedNodeChanged(browser, frame, node);
}
