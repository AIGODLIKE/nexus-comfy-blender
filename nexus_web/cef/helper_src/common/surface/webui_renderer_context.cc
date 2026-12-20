#include "common/surface/webui_renderer_context.h"

#include <algorithm>
#include <functional>
#include <string>
#include <utility>

#include "common/contract/event_payload.h"
#include "common/surface/webui_page_delivery.h"
#include "common/surface/webui_upstream.h"
#include "include/cef_process_message.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

constexpr char kPostMessageFunctionName[] = "nexusWebUIPostMessage";
constexpr char kNativeSelectFunctionName[] = "nexusWebUINativeSelect";

bool SameBrowser(CefRefPtr<CefBrowser> left,
                 CefRefPtr<CefBrowser> right) {
  return left && right && left->IsSame(right);
}

bool RequireLocalMainFrame(CefRefPtr<CefFrame> frame,
                           CefString& exception,
                           const char* function_name) {
  if (!frame) {
    exception = "No active frame.";
    return false;
  }
  if (!frame->IsMain() || !IsLocalWebUIFrameUrl(frame->GetURL().ToString())) {
    exception = std::string(function_name) +
                " is only available to local main-frame WebUI documents.";
    return false;
  }
  return true;
}

class WebUIMessageV8Handler : public CefV8Handler {
 public:
  WebUIMessageV8Handler(std::string context_token, std::shared_ptr<bool> active,
      std::weak_ptr<RendererUpstreams> upstreams)
      : context_token_(std::move(context_token)), active_(std::move(active)), upstreams_(std::move(upstreams)) {}

  bool Execute(const CefString& name,
               CefRefPtr<CefV8Value> object,
               const CefV8ValueList& arguments,
               CefRefPtr<CefV8Value>& retval,
               CefString& exception) override {
    (void)object;
    if (!*active_) {
      exception = "WebUI document is disposed.";
      return true;
    }
    const std::string function_name = name.ToString();
    if (function_name == kNativeSelectFunctionName) {
      return ExecuteNativeSelect(arguments, retval, exception);
    }
    return false;
  }

 private:
  bool ExecuteNativeSelect(const CefV8ValueList& arguments,
                           CefRefPtr<CefV8Value>& retval,
                           CefString& exception) {
    if (arguments.size() != 1 || !arguments[0]->IsString()) {
      exception = "nexusWebUINativeSelect expects one string argument.";
      return true;
    }
    CefRefPtr<CefV8Context> context = CefV8Context::GetCurrentContext();
    if (!context) {
      exception = "No active V8 context.";
      return true;
    }
    CefRefPtr<CefFrame> frame = context->GetFrame();
    if (!RequireLocalMainFrame(frame, exception, "nexusWebUINativeSelect")) {
      return true;
    }
    if (arguments[0]->GetStringValue().ToString().size() >
        kMaxWebUIMessagePayloadBytes) {
      exception = "nexusWebUINativeSelect payload is too large.";
      return true;
    }
    auto item = CefV8Value::CreateArray(3);
    auto items = CefV8Value::CreateArray(1);
    item->SetValue(0, arguments[0]);
    item->SetValue(1, CefV8Value::CreateString("@nexus.native_select"));
    item->SetValue(2, CefV8Value::CreateString("none"));
    items->SetValue(0, item);
    const auto upstreams = upstreams_.lock();
    retval = CefV8Value::CreateBool(upstreams && upstreams->Post(context_token_,
        {CefV8Value::CreateString("ordered"), items}, exception));
    return true;
  }

  const std::string context_token_;
  const std::shared_ptr<bool> active_;
  const std::weak_ptr<RendererUpstreams> upstreams_;

  IMPLEMENT_REFCOUNTING(WebUIMessageV8Handler);
  DISALLOW_COPY_AND_ASSIGN(WebUIMessageV8Handler);
};

class PageInitializationV8Handler : public CefV8Handler {
 public:
  PageInitializationV8Handler(std::shared_ptr<bool> active, std::function<void(bool)> complete)
      : active_(std::move(active)), complete_(std::move(complete)) {}

  bool Execute(const CefString&, CefRefPtr<CefV8Value>, const CefV8ValueList& arguments,
               CefRefPtr<CefV8Value>& retval, CefString& exception) override {
    if (arguments.size() != 1 || !arguments[0]->IsBool()) {
      exception = "Page initialization expects one boolean result.";
      return true;
    }
    if (*active_) complete_(arguments[0]->GetBoolValue());
    retval = CefV8Value::CreateUndefined();
    return true;
  }

 private:
  const std::shared_ptr<bool> active_;
  const std::function<void(bool)> complete_;
  IMPLEMENT_REFCOUNTING(PageInitializationV8Handler);
  DISALLOW_COPY_AND_ASSIGN(PageInitializationV8Handler);
};

class PageReleaseV8Handler : public CefV8Handler {
 public:
  PageReleaseV8Handler(std::shared_ptr<bool> active, std::function<void()> release)
      : active_(std::move(active)), release_(std::move(release)) {}

  bool Execute(const CefString&, CefRefPtr<CefV8Value>, const CefV8ValueList&,
               CefRefPtr<CefV8Value>& retval, CefString&) override {
    if (*active_) release_();
    retval = CefV8Value::CreateUndefined();
    return true;
  }

 private:
  const std::shared_ptr<bool> active_;
  const std::function<void()> release_;
  IMPLEMENT_REFCOUNTING(PageReleaseV8Handler);
  DISALLOW_COPY_AND_ASSIGN(PageReleaseV8Handler);
};

class PageCommunicationV8Handler : public CefV8Handler {
 public:
  PageCommunicationV8Handler(std::shared_ptr<bool> active,
      std::function<void(const std::string&)> failed) : active_(std::move(active)), failed_(std::move(failed)) {}
  bool Execute(const CefString&, CefRefPtr<CefV8Value>, const CefV8ValueList& args,
      CefRefPtr<CefV8Value>& result, CefString& exception) override {
    std::string stage;
    if (args.size() > 1 || (!args.empty() && !args[0]->IsString())) {
      exception = "Invalid communication failure stage."; return true;
    }
    if (!args.empty()) {
      if (args[0]->GetStringValue().length() > 13) { exception = "Oversized communication failure stage."; return true; }
      stage = args[0]->GetStringValue().ToString();
    }
    if (!stage.empty() && stage != "submit" && stage != "queue_timeout") {
      exception = "Unknown communication failure stage."; return true;
    }
    if (*active_) failed_(stage.empty() ? "communication" : "communication_" + stage);
    result = CefV8Value::CreateUndefined();
    return true;
  }
 private:
  std::shared_ptr<bool> active_;
  std::function<void(const std::string&)> failed_;
  IMPLEMENT_REFCOUNTING(PageCommunicationV8Handler);
};

bool RunInstaller(CefRefPtr<CefV8Context> context,
                  const PreloadResource& resource,
                  CefRefPtr<CefV8Value> parameters,
                  CefRefPtr<CefV8Value>* cleanup,
                  std::string* failure) {
  CefRefPtr<CefV8Value> installer;
  CefRefPtr<CefV8Exception> exception;
  if (!context->Eval(resource.content, resource.path, 1, installer, exception) || exception) {
    *failure = "preload_eval";
    return false;
  }
  if (!installer || !installer->IsFunction()) {
    *failure = "preload_installer";
    return false;
  }
  installer->SetRethrowExceptions(false);
  *cleanup = installer->ExecuteFunctionWithContext(context, nullptr, {parameters});
  if (installer->HasException() || !*cleanup) {
    *failure = "preload_call";
    return false;
  }
  if (!(*cleanup)->IsFunction()) {
    *failure = "preload_cleanup";
    return false;
  }
  return true;
}

}  // namespace

bool WebUIRendererContext::InstallBindings(ContextRecord& record) {
  auto global = record.context->GetGlobal();
  if (!global) return false;
  CefRefPtr<CefV8Handler> handler =
      new WebUIMessageV8Handler(record.identity.context_token, record.bindings_active, upstreams_);
  for (const char* name : {kPostMessageFunctionName, kNativeSelectFunctionName}) {
    if (name == kNativeSelectFunctionName && !enable_native_select_) continue;
    auto function = name == kPostMessageFunctionName ? upstreams_->Binding(record.identity.context_token) :
        CefV8Value::CreateFunction(name, handler);
    if (!function) return false;
    // Track before assignment so a partial binding failure is rolled back too.
    record.exports.emplace_back(name, function);
    if (!global->SetValue(name, function, V8_PROPERTY_ATTRIBUTE_NONE) || global->HasException()) return false;
  }
  const auto token = record.identity.context_token;
  record.release_listener = CefV8Value::CreateFunction("pagehide",
      new PageReleaseV8Handler(record.bindings_active, [this, token]() { ReleasePage(token); }));
  auto add_listener = global->GetValue("addEventListener");
  record.remove_listener = global->GetValue("removeEventListener");
  if (!record.release_listener || !add_listener || !add_listener->IsFunction() ||
      !record.remove_listener || !record.remove_listener->IsFunction()) return false;
  add_listener->SetRethrowExceptions(false);
  auto result = add_listener->ExecuteFunctionWithContext(record.context, global,
      {CefV8Value::CreateString("pagehide"), record.release_listener});
  if (!result || add_listener->HasException()) return false;
  *record.bindings_active = true;
  return true;
}

void WebUIRendererContext::ReleasePage(const std::string& context_token) {
  CEF_REQUIRE_RENDERER_THREAD();
  for (auto& record : context_records_) {
    if (record.identity.context_token != context_token || record.lifecycle_released) continue;
    const auto failure = ReleaseResources(record);
    record.lifecycle_released = true;
    const auto* metadata = BrowserMetadata(record.browser);
    auto frame = record.context->GetFrame();
    if (metadata && frame) SendContextLifecycle(frame, *metadata, record.identity,
        kNexusWebUIContextReleasedMessageName, failure);
    return;
  }
}

void WebUIRendererContext::CompleteDeferredInitialization(const std::string& context_token,
                                                         bool success) {
  CEF_REQUIRE_RENDERER_THREAD();
  for (auto& record : context_records_) {
    if (record.identity.context_token != context_token || record.deferred_reported ||
        !*record.bindings_active) continue;
    record.deferred_reported = true;
    std::string failure;
    if (!success) {
      failure = "interaction_initialization";
      const auto cleanup_failure = ReleaseResources(record);
      if (!cleanup_failure.empty()) failure += ";" + cleanup_failure;
    }
    const auto* metadata = BrowserMetadata(record.browser);
    auto frame = record.context->GetFrame();
    if (metadata && frame) SendContextLifecycle(frame, *metadata, record.identity,
        kNexusWebUIContextDeferredMessageName, failure);
    return;
  }
}

bool WebUIRendererContext::InstallScripts(
    ContextRecord& record, const WebUIBrowserMetadata& metadata,
    std::string* failure) {
  if (!metadata.preload || metadata.preload->resources.empty()) {
    *failure = "preload_missing";
    return false;
  }
  auto parameters = CefV8Value::CreateObject(nullptr, nullptr);
  record.receivers = std::make_shared<PageReceivers>(record.context, record.bindings_active,
      record.identity.context_token, [this, token = record.identity.context_token]() { FailCommunication(token); });
  auto register_receiver = CreatePageReceiverRegistration(record.receivers);
  auto register_upstream = upstreams_->Registration(record.identity.context_token);
  const auto token = record.identity.context_token;
  auto complete = CefV8Value::CreateFunction("initializationComplete",
      new PageInitializationV8Handler(record.bindings_active,
          [this, token](bool success) { CompleteDeferredInitialization(token, success); }));
  auto failed = CefV8Value::CreateFunction("communicationFailed",
      new PageCommunicationV8Handler(record.bindings_active,
          [this, token](const std::string& failure) { FailCommunication(token, failure); }));
  if (!parameters || !register_upstream || !parameters->SetValue("registerUpstream", register_upstream, V8_PROPERTY_ATTRIBUTE_READONLY) ||
      !register_receiver || !parameters->SetValue("registerReceiver", register_receiver, V8_PROPERTY_ATTRIBUTE_READONLY) ||
      !parameters->SetValue("sessionId", CefV8Value::CreateString(metadata.session_id), V8_PROPERTY_ATTRIBUTE_READONLY) ||
      !parameters->SetValue("documentId", CefV8Value::CreateString(record.identity.document_id), V8_PROPERTY_ATTRIBUTE_READONLY) ||
      !complete || !parameters->SetValue("initializationComplete", complete, V8_PROPERTY_ATTRIBUTE_READONLY) ||
      !failed || !parameters->SetValue("communicationFailed", failed, V8_PROPERTY_ATTRIBUTE_READONLY)) {
    *failure = "preload_parameters";
    return false;
  }
  for (const auto& resource : metadata.preload->resources) {
    if (resource.format != "javascript") continue;
    CefRefPtr<CefV8Value> cleanup;
    if (!RunInstaller(record.context, resource, parameters, &cleanup, failure)) return false;
    record.cleanup.push_back(cleanup);
  }
  if (!*record.bindings_active || !record.receivers->ready()) {
    *failure = "interaction_initialization";
    return false;
  }
  return true;
}

WebUIRendererContext::WebUIRendererContext(bool enable_native_select)
    : enable_native_select_(enable_native_select),
      upstreams_(std::make_shared<RendererUpstreams>([this](const std::string& token, const char* stage) {
        FailCommunication(token, std::string("communication_") + stage); })) {}

void WebUIRendererContext::FailCommunication(const std::string& context_token, const std::string& failure) {
  for (auto& record : context_records_) {
    if (record.identity.context_token != context_token || !*record.bindings_active) continue;
    const auto* metadata = BrowserMetadata(record.browser);
    if (metadata && record.context && record.context->IsValid()) {
      SendContextLifecycle(record.context->GetFrame(), *metadata, record.identity,
                           kNexusWebUIContextFailedMessageName, failure);
    }
    ReleaseResources(record);
    return;
  }
}

void WebUIRendererContext::OnBrowserCreated(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefDictionaryValue> extra_info) {
  CEF_REQUIRE_RENDERER_THREAD();
  if (!browser || browser->IsPopup()) {
    return;
  }
  WebUIBrowserMetadata metadata;
  if (!ReadWebUIBrowserExtraInfo(extra_info, &metadata)) {
    return;
  }
  for (BrowserRecord& record : browser_records_) {
    if (SameBrowser(record.browser, browser)) {
      record.metadata = std::move(metadata);
      return;
    }
  }
  browser_records_.push_back(BrowserRecord{browser, std::move(metadata)});
}

void WebUIRendererContext::OnBrowserDestroyed(
    CefRefPtr<CefBrowser> browser) {
  CEF_REQUIRE_RENDERER_THREAD();
  if (!browser) {
    return;
  }
  upstreams_->ForgetBrowser(browser);
  context_records_.erase(
      std::remove_if(context_records_.begin(), context_records_.end(),
                     [browser](const ContextRecord& record) {
                       const bool matches = SameBrowser(record.browser, browser);
                       if (matches) *record.bindings_active = false;
                       return matches;
                     }),
      context_records_.end());
  browser_records_.erase(
      std::remove_if(browser_records_.begin(), browser_records_.end(),
                     [browser](const BrowserRecord& record) {
                       return SameBrowser(record.browser, browser);
                     }),
      browser_records_.end());
}

void WebUIRendererContext::OnContextCreated(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefV8Context> context) {
  CEF_REQUIRE_RENDERER_THREAD();
  if (!browser || !frame || !frame->IsMain() || !context) {
    return;
  }
  // Only the main world represents a document for WebUI lifecycle and bindings.
  auto main_world = frame->GetV8Context();
  if (!main_world || !main_world->IsSame(context)) return;
  const WebUIBrowserMetadata* metadata = BrowserMetadata(browser);
  if (!metadata) {
    return;
  }
  for (const auto& record : context_records_) {
    if (record.context && record.context->IsSame(context)) return;
  }
  const int browser_id = browser->GetIdentifier();
  const std::string frame_id = frame->GetIdentifier().ToString();
  const WebUIContextIdentity identity =
      NewWebUIContextIdentity(browser_id, frame_id);
  context_records_.push_back(
      ContextRecord{browser, frame_id, context, identity, {}, {},
                    std::make_shared<bool>(false), nullptr, nullptr, false});
  if (IsTrustedLocalWebUIDocument(metadata->source_url, frame->GetURL().ToString()) &&
      !upstreams_->Add(identity.context_token, context, context_records_.back().bindings_active)) {
    context_records_.pop_back();
    return;
  }
  SendContextLifecycle(frame, *metadata, identity,
                       kNexusWebUIContextCreatedMessageName);
  if (!IsTrustedLocalWebUIDocument(metadata->source_url,
                                   frame->GetURL().ToString())) {
    return;
  }
  auto& record = context_records_.back();
  std::string failure;
  bool installed = InstallBindings(record);
  if (!installed) failure = "bindings";
  if (installed) installed = InstallScripts(record, *metadata, &failure);
  if (!installed) {
    const auto cleanup_failure = ReleaseResources(record);
    if (!cleanup_failure.empty()) failure += ";" + cleanup_failure;
  }
  SendContextLifecycle(frame, *metadata, identity,
      installed ? kNexusWebUIContextInitializedMessageName
                : kNexusWebUIContextFailedMessageName, failure);
}

void WebUIRendererContext::OnContextReleased(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefV8Context> context) {
  CEF_REQUIRE_RENDERER_THREAD();
  if (!browser || !frame || !frame->IsMain()) {
    return;
  }
  const std::string frame_id = frame->GetIdentifier().ToString();
  if (!context) {
    return;
  }
  const WebUIBrowserMetadata* metadata = BrowserMetadata(browser);
  for (auto item = context_records_.begin(); item != context_records_.end();
       ++item) {
    if (!SameBrowser(item->browser, browser) || item->frame_id != frame_id ||
        !item->context || !context->IsSame(item->context)) {
      continue;
    }
    // CEF 144 forbids script execution in OnContextReleased, even while the
    // V8 handles are valid. Normal teardown has already run at pagehide.
    upstreams_->Retire(item->identity.context_token);
    *item->bindings_active = false;
    if (item->receivers) item->receivers->Clear();
    if (metadata && !item->lifecycle_released) {
      SendContextLifecycle(frame, *metadata, item->identity,
                           kNexusWebUIContextReleasedMessageName);
    }
    context_records_.erase(item);
    return;
  }
}

void WebUIRendererContext::OnFocusedNodeChanged(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefDOMNode> node) {
  CEF_REQUIRE_RENDERER_THREAD();
  if (!frame) {
    return;
  }
  const WebUIContextIdentity* identity = ContextIdentity(browser, frame);
  if (!identity) {
    return;
  }
  CefRefPtr<CefProcessMessage> message =
      CefProcessMessage::Create(kNexusWebTextFocusMessageName);
  CefRefPtr<CefListValue> args = message->GetArgumentList();
  const bool focused = node != nullptr;
  args->SetBool(0, focused);
  args->SetBool(1, focused && node->IsEditable());
  args->SetString(2, focused ? node->GetElementTagName() : CefString());
  args->SetString(3, identity->context_token);
  frame->SendProcessMessage(PID_BROWSER, message);
}

std::string WebUIRendererContext::ReleaseResources(ContextRecord& record) {
  upstreams_->Retire(record.identity.context_token);
  *record.bindings_active = false;
  if (record.receivers) record.receivers->Clear();
  std::string failure;
  if (record.context && record.context->IsValid()) {
    const bool entered = record.context->Enter();
    if (!entered) {
      record.cleanup.clear();
      record.exports.clear();
      record.release_listener = nullptr;
      record.remove_listener = nullptr;
      return "cleanup_context";
    }
    for (auto item = record.cleanup.rbegin(); item != record.cleanup.rend(); ++item) {
      if (!(*item)->IsValid()) {
        if (failure.empty()) failure = "cleanup_invalid";
        continue;
      }
      (*item)->ClearException();
      (*item)->SetRethrowExceptions(false);
      const auto result = (*item)->ExecuteFunctionWithContext(record.context, nullptr, {});
      if ((!result || (*item)->HasException()) && failure.empty()) failure = "cleanup_call";
    }
    auto global = record.context->GetGlobal();
    for (auto item = record.exports.rbegin(); global && item != record.exports.rend(); ++item) {
      global->ClearException();
      auto current = global->GetValue(item->first);
      const bool failed = !current || global->HasException() ||
          (current->IsSame(item->second) && !global->DeleteValue(item->first)) ||
          global->HasException();
      if (failed && failure.empty()) {
        failure = "cleanup_export";
      }
    }
    if (global && record.release_listener && record.remove_listener) {
      record.remove_listener->ClearException();
      record.remove_listener->SetRethrowExceptions(false);
      auto result = record.remove_listener->ExecuteFunctionWithContext(record.context, global,
          {CefV8Value::CreateString("pagehide"), record.release_listener});
      if ((!result || record.remove_listener->HasException()) && failure.empty()) failure = "cleanup_listener";
    }
    record.context->Exit();
  }
  record.cleanup.clear();
  record.exports.clear();
  record.release_listener = nullptr;
  record.remove_listener = nullptr;
  return failure;
}

const WebUIBrowserMetadata* WebUIRendererContext::BrowserMetadata(
    CefRefPtr<CefBrowser> browser) const {
  if (!browser) {
    return nullptr;
  }
  for (auto item = browser_records_.rbegin(); item != browser_records_.rend();
       ++item) {
    if (SameBrowser(item->browser, browser)) {
      return &item->metadata;
    }
  }
  return nullptr;
}

const WebUIContextIdentity* WebUIRendererContext::ContextIdentity(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame) const {
  if (!browser || !frame || !frame->IsMain()) {
    return nullptr;
  }
  CefRefPtr<CefV8Context> current = frame->GetV8Context();
  if (!current) {
    return nullptr;
  }
  const std::string frame_id = frame->GetIdentifier().ToString();
  for (auto item = context_records_.rbegin(); item != context_records_.rend();
       ++item) {
    if (SameBrowser(item->browser, browser) && item->frame_id == frame_id &&
        item->context && current->IsSame(item->context)) {
      return &item->identity;
    }
  }
  return nullptr;
}

void WebUIRendererContext::SendContextLifecycle(
    CefRefPtr<CefFrame> frame,
    const WebUIBrowserMetadata& metadata,
    const WebUIContextIdentity& identity,
    const char* message_name,
    const std::string& failure) const {
  CefRefPtr<CefProcessMessage> message = CefProcessMessage::Create(message_name);
  CefRefPtr<CefListValue> args = message->GetArgumentList();
  args->SetString(0, metadata.session_id);
  args->SetString(1, identity.document_id);
  args->SetString(2, identity.context_token);
  args->SetString(3, frame->GetURL());
  args->SetInt(4, metadata.runtime_protocol);
  args->SetString(5, frame->GetIdentifier());
  args->SetString(6, failure);
  frame->SendProcessMessage(PID_BROWSER, message);
}

}  // namespace nexus_web_helper
