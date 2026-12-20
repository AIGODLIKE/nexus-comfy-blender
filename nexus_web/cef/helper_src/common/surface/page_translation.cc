#include "common/surface/page_translation.h"

#include <utility>

#include "common/contract/base64.h"
#include "include/cef_parser.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "page_translation_script.h"

namespace nexus_web_helper {
namespace {
using Dict = CefRefPtr<CefDictionaryValue>;
constexpr char kWorld[] = "NexusUIWeb.PageTranslation";
constexpr size_t kCommandLimit = 32 * 1024;

Dict Parse(const void* data, size_t size) {
  if (!data || size == 0 || size > 256 * 1024) return nullptr;
  auto value = CefParseJSON(data, size, JSON_PARSER_RFC);
  return value && value->GetType() == VTYPE_DICTIONARY ? value->GetDictionary() : nullptr;
}

bool Https(const std::string& url) {
  CefURLParts parts;
  if (url.size() > 2048 || !CefParseURL(url, parts) || CefString(&parts.scheme) != "https" ||
      parts.username.length || parts.password.length || !parts.host.length) return false;
  std::string host = CefString(&parts.host).ToString();
  while (!host.empty() && host.back() == '.') host.pop_back();
  return !host.empty() && host != "localhost" && !host.ends_with(".localhost") &&
      !host.starts_with("127.") && host != "[::1]" && !host.starts_with("[::ffff:") &&
      CefString(&parts.port) != "0";
}

bool Eligible(CefRefPtr<CefBrowser> browser) {
  auto frame = browser ? browser->GetMainFrame() : nullptr;
  return frame && frame->IsValid() && Https(frame->GetURL());
}

bool Identifier(const std::string& text) {
  return !text.empty() && text.size() <= 64 &&
      text.find_first_not_of("0123456789abcdef-") == std::string::npos;
}
}  // namespace

class TranslationObserver : public CefDevToolsMessageObserver {
 public:
  TranslationObserver(CefRefPtr<CefBrowser> browser, PageTranslation::Deliver deliver)
      : browser_(browser), deliver_(std::move(deliver)) {}

  void Loaded() {
    Reset();
    if (!Eligible(browser_)) return;
    Start(Step::page, "Page.enable", nullptr);
  }

  void Close() {
    Reset();
    deliver_ = {};
    browser_ = nullptr;
  }

  bool Submit(const std::string& encoded) {
    if (encoded.empty() || encoded.size() > kCommandLimit) return false;
    const std::string json = DecodeBase64String(encoded);
    auto command = Parse(json.data(), json.size());
    if (!command) return false;
    const auto request = command->GetString("request").ToString();
    const auto task = command->GetString("task").ToString();
    const auto doc = command->GetString("document").ToString();
    const auto op = command->GetString("op").ToString();
    if (!Identifier(request) || !Identifier(task) || !Identifier(doc) ||
        (op != "begin" && op != "next" && op != "apply" && op != "restore" && op != "cancel")) return false;
    if (doc != document_ || !Eligible(browser_) || context_.empty() ||
        (pending_ && (step_ != Step::command || (op != "restore" && op != "cancel")))) {
      Reply(request, doc, "stale");
      return true;
    }
    request_ = request;
    Call(Step::command, command);
    return true;
  }

  void OnDevToolsEvent(CefRefPtr<CefBrowser>, const CefString& method,
                       const void* data, size_t size) override {
    if (!browser_) return;
    if (method == "Runtime.executionContextsCleared") { Reset(); return; }
    if (method == "Runtime.executionContextCreated") {
      auto event = Parse(data, size);
      auto context = event ? event->GetDictionary("context") : nullptr;
      auto aux = context ? context->GetDictionary("auxData") : nullptr;
      if (context && aux && aux->GetString("type") == "isolated" &&
          context->GetString("name") == kWorld && aux->GetString("frameId") == frame_) {
        candidate_id_ = context->GetInt("id");
        candidate_ = context->GetString("uniqueId");
      }
      return;
    }
    if (method == "Runtime.executionContextDestroyed") {
      auto event = Parse(data, size);
      if (event && !context_.empty() && event->GetString("executionContextUniqueId") == context_) Reset();
    } else if (method == "Page.navigatedWithinDocument") {
      auto event = Parse(data, size);
      if (event && !frame_.empty() && event->GetString("frameId") == frame_ && !context_.empty()) Identify();
    } else if (method == "Page.documentOpened" || method == "Page.frameNavigated") {
      FrameNavigated(Parse(data, size));
    }
  }

  void OnDevToolsAgentDetached(CefRefPtr<CefBrowser>) override { Reset(); }

  void OnDevToolsMethodResult(CefRefPtr<CefBrowser>, int id, bool success,
                              const void* data, size_t size) override {
    if (!pending_ || id != pending_) return;
    const Step step = step_;
    pending_ = 0;
    auto result = success ? Parse(data, size) : nullptr;
    if (!result || !Eligible(browser_)) { Fail(); return; }
    if (step == Step::disable) { Start(Step::enable, "Runtime.enable", nullptr); return; }
    if (step == Step::enable) {
      auto params = CefDictionaryValue::Create();
      params->SetString("frameId", frame_);
      params->SetString("worldName", kWorld);
      Start(Step::world, "Page.createIsolatedWorld", params);
      return;
    }
    if (step == Step::page) { Start(Step::tree, "Page.getFrameTree", nullptr); return; }
    if (step == Step::tree) {
      auto tree = result->GetDictionary("frameTree");
      auto frame = tree ? tree->GetDictionary("frame") : nullptr;
      if (!frame || frame->HasKey("parentId") || frame->HasKey("unreachableUrl") ||
          frame->GetString("mimeType") != "text/html" || !Https(frame->GetString("url"))) return;
      frame_ = frame->GetString("id");
      // A same-process reload can recreate our named world before LoadEnd.
      // Replay context descriptions after selecting the committed top frame.
      Start(Step::disable, "Runtime.disable", nullptr);
      return;
    }
    if (step == Step::world) {
      if (candidate_.empty() || candidate_id_ != result->GetInt("executionContextId")) return;
      context_ = candidate_;
      Identify();
      return;
    }
    ReceiveScriptResult(step, result);
  }

 private:
  enum class Step { disable, enable, page, tree, world, identify, command };
  void ReceiveScriptResult(Step step, Dict result) {
    auto remote = result->GetDictionary("result");
    auto value = remote ? remote->GetDictionary("value") : nullptr;
    if (!value || result->HasKey("exceptionDetails")) { Fail(); return; }
    if (step == Step::identify) {
      const auto token = value->GetString("document").ToString();
      if (value->GetString("status") != "ready" || !Identifier(token)) return;
      document_ = token;
    }
    Emit(value);
    request_.clear();
    if (step == Step::command && value->GetString("status") == "stale") Identify();
  }

  void FrameNavigated(Dict event) {
    auto frame = event ? event->GetDictionary("frame") : nullptr;
    if (frame && !frame->HasKey("parentId")) {
      Reset();
      // Restoring a cached document does not necessarily raise CEF OnLoadEnd.
      if (event->GetString("type") == "BackForwardCacheRestore")
        CefPostTask(TID_UI, base::BindOnce(&TranslationObserver::Loaded, CefRefPtr<TranslationObserver>(this)));
    }
  }

  void Identify() {
    if (!request_.empty()) Reply(request_, document_, "stale");
    request_.clear();
    if (!document_.empty()) Reply("", document_, "expired");
    document_.clear();
    auto command = CefDictionaryValue::Create();
    command->SetString("op", "identify");
    Call(Step::identify, command);
  }

  void Call(Step step, Dict command) {
    auto params = CefDictionaryValue::Create();
    params->SetString("uniqueContextId", context_);
    params->SetString("functionDeclaration", step == Step::identify ? kPageTranslationScript :
        "function(request) { return globalThis.__nexusPageTranslation(request); }");
    params->SetBool("returnByValue", true);
    params->SetBool("silent", true);
    auto arg = CefDictionaryValue::Create();
    arg->SetDictionary("value", command);
    auto args = CefListValue::Create();
    args->SetDictionary(0, arg);
    params->SetList("arguments", args);
    Start(step, "Runtime.callFunctionOn", params);
  }

  void Start(Step step, const char* method, Dict params) {
    step_ = step;
    pending_ = browser_->GetHost()->ExecuteDevToolsMethod(0, method, params);
    if (!pending_) { Fail(); return; }
    CefPostDelayedTask(TID_UI, base::BindOnce(&TranslationObserver::Timeout,
        CefRefPtr<TranslationObserver>(this), pending_), 5000);
  }

  void Timeout(int id) { if (pending_ == id) Fail(); }
  void Fail() {
    if (!request_.empty()) Reply(request_, document_, "failed");
    request_.clear();
    pending_ = 0;
  }

  void Reset() {
    Fail();
    if (!document_.empty()) Reply("", document_, "expired");
    document_.clear();
    frame_.clear();
    context_.clear();
    candidate_.clear();
    candidate_id_ = 0;
  }

  void Reply(const std::string& request, const std::string& doc, const char* status) {
    auto value = CefDictionaryValue::Create();
    value->SetString("status", status);
    Send(value, request, doc);
  }

  void Emit(Dict value) { Send(value, request_, document_); }
  void Send(Dict result, const std::string& request, const std::string& doc) {
    if (!deliver_) return;
    auto value = CefValue::Create();
    auto copy = result->Copy(false);
    copy->SetString("document", doc);
    copy->SetString("request", request);
    value->SetDictionary(copy);
    const auto payload = CefWriteJSON(value, JSON_WRITER_DEFAULT).ToString();
    if (payload.size() <= kCommandLimit) deliver_(payload);
  }

  CefRefPtr<CefBrowser> browser_;
  PageTranslation::Deliver deliver_;
  Step step_ = Step::enable;
  int pending_ = 0, candidate_id_ = 0;
  std::string frame_, context_, candidate_, document_, request_;
  IMPLEMENT_REFCOUNTING(TranslationObserver);
};

PageTranslation::PageTranslation() = default;
PageTranslation::PageTranslation(PageTranslation&&) noexcept = default;
PageTranslation& PageTranslation::operator=(PageTranslation&&) noexcept = default;
PageTranslation::~PageTranslation() { Close(); }

void PageTranslation::Loaded(CefRefPtr<CefBrowser> browser, const std::string& source, Deliver deliver) {
  if (!Https(source)) return;
  if (!observer_) {
    if (!Eligible(browser)) return;
    observer_ = new TranslationObserver(browser, std::move(deliver));
    registration_ = browser->GetHost()->AddDevToolsMessageObserver(observer_);
  }
  observer_->Loaded();
}

bool PageTranslation::Submit(const std::string& payload) { return observer_ && observer_->Submit(payload); }
void PageTranslation::Close() {
  if (observer_) observer_->Close();
  registration_ = nullptr;
  observer_ = nullptr;
}
}  // namespace nexus_web_helper
