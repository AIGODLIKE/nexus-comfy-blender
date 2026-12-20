#include "common/surface/webui_page_delivery.h"
#include "common/surface/webui_renderer_context.h"
#include "common/surface/webui_upstream.h"
#include "include/cef_process_message.h"
#include "include/wrapper/cef_helpers.h"
#include <charconv>

namespace nexus_web_helper {
namespace {
class RegisterReceiverHandler : public CefV8Handler {
 public:
  explicit RegisterReceiverHandler(std::weak_ptr<PageReceivers> receivers)
      : receivers_(std::move(receivers)) {}
  bool Execute(const CefString&, CefRefPtr<CefV8Value>, const CefV8ValueList& args,
               CefRefPtr<CefV8Value>& result, CefString& exception) override {
    auto receivers = receivers_.lock();
    if (!receivers || args.size() != 2 || !args[0]->IsInt() ||
        !receivers->Register(args[0]->GetIntValue(), args[1])) {
      exception = "Invalid or duplicate private page receiver registration.";
    } else { result = CefV8Value::CreateBool(true); }
    return true;
  }
 private:
  std::weak_ptr<PageReceivers> receivers_;
  IMPLEMENT_REFCOUNTING(RegisterReceiverHandler);
};
class DeliveryCompleteHandler : public CefV8Handler {
 public:
  DeliveryCompleteHandler(std::weak_ptr<PageReceivers> owner, std::uint64_t end, std::size_t index)
      : owner_(std::move(owner)), end_(end), index_(index) {}
  bool Execute(const CefString&, CefRefPtr<CefV8Value>, const CefV8ValueList& args,
               CefRefPtr<CefV8Value>& result, CefString&) override {
    const auto owner = owner_.lock();
    const bool valid = args.size() == 1 && args[0]->IsBool();
    result = CefV8Value::CreateBool(owner && owner->Complete(end_, index_, valid && args[0]->GetBoolValue()));
    return true;
  }
 private:
  std::weak_ptr<PageReceivers> owner_;
  std::uint64_t end_;
  std::size_t index_;
  IMPLEMENT_REFCOUNTING(DeliveryCompleteHandler);
};
bool Number(CefRefPtr<CefListValue> args, std::size_t index, std::uint64_t* value) {
  if (!args || args->GetType(index) != VTYPE_STRING || args->GetString(index).length() > 20) return false;
  const auto text = args->GetString(index).ToString();
  const auto parsed = std::from_chars(text.data(), text.data() + text.size(), *value);
  return parsed.ec == std::errc() && parsed.ptr == text.data() + text.size() && *value > 0;
}
bool ReadDeliveryHeader(CefRefPtr<CefListValue> args, PageDataEnvelope* data) {
  std::uint64_t deadline = 0;
  if (!args || args->GetSize() != 7 || args->GetType(3) != VTYPE_STRING || args->GetString(3).length() > 128 ||
      !Number(args, 5, &data->delivery_end) || !Number(args, 6, &deadline) || deadline > INT64_MAX) return false;
  data->context_token = args->GetString(3).ToString();
  data->deadline = static_cast<std::int64_t>(deadline);
  return !data->context_token.empty();
}
bool ReadMessages(CefRefPtr<CefListValue> list, std::vector<PageDataMessage>* messages) {
  if (!list || list->GetSize() == 0 || list->GetSize() > kPageDataMaxItems) return false;
  std::size_t bytes = 0;
  for (std::size_t index = 0; index < list->GetSize(); ++index) {
    auto item = list->GetList(index);
    if (!item || item->GetSize() != 2 || item->GetType(0) != VTYPE_STRING ||
        item->GetType(1) != VTYPE_STRING || item->GetString(0).length() > 8 ||
        item->GetString(1).length() > kPageDataMaxItemBytes) return false;
    PageDataMessage message{item->GetString(0).ToString(), item->GetString(1).ToString()};
    if (!ValidPageDataMessage(message)) return false;
    bytes += message.payload.size();
    if (bytes > kPageDataMaxBytes) return false;
    messages->push_back(std::move(message));
  }
  return true;
}
bool MatchesPage(CefRefPtr<CefListValue> args,
                 const WebUIBrowserMetadata& metadata,
                 const WebUIContextIdentity& identity) {
  return args && args->GetSize() == 7 && args->GetType(0) == VTYPE_INT &&
      args->GetType(1) == VTYPE_STRING && args->GetType(2) == VTYPE_STRING &&
      args->GetType(3) == VTYPE_STRING && args->GetInt(0) == kNexusWebUIBinaryProtocol &&
      args->GetString(1) == metadata.session_id && args->GetString(2) == identity.document_id &&
      args->GetString(3) == identity.context_token;
}
}
bool PageReceivers::Register(int route, CefRefPtr<CefV8Value> function) {
  if (!*active_ || route < 0 || route > 1 || functions_[route] || !function ||
      !function->IsFunction()) return false;
  auto current = CefV8Context::GetCurrentContext();
  if (!current || !current->IsSame(context_)) return false;
  functions_[route] = function;
  return true;
}
CefRefPtr<CefV8Value> CreatePageReceiverRegistration(const std::shared_ptr<PageReceivers>& receivers) {
  return CefV8Value::CreateFunction("registerReceiver", new RegisterReceiverHandler(receivers));
}
void SendPageDataReceipt(CefRefPtr<CefFrame> frame, const std::string& token, std::uint64_t end, int status) {
  if (!frame || token.empty() || !end) return;
  auto message = CefProcessMessage::Create(kPageDataProgressName);
  auto args = message->GetArgumentList();
  if (args->SetString(0, token) && args->SetString(1, std::to_string(end)) && args->SetInt(2, status))
    frame->SendProcessMessage(PID_BROWSER, message);
}
void PageReceivers::Clear() {
  for (const auto& item : batches_) SendPageDataReceipt(frame_, token_, item.first, 2);
  batches_.clear();
  functions_ = {};
}
void PageReceivers::Finish(std::uint64_t end, int status) {
  if (!batches_.erase(end)) return;
  SendPageDataReceipt(frame_, token_, end, status);
}
bool PageReceivers::Complete(std::uint64_t end, std::size_t index, bool success) {
  const auto current = CefV8Context::GetCurrentContext();
  if (!*active_ || !current || !current->IsSame(context_)) return false;
  const auto found = batches_.find(end);
  if (found == batches_.end()) return true;
  auto batch = found->second;
  if (!success || batch->deadline <= UpstreamNow() || index >= 16) {
    Finish(end, 1);
    failed_();
    return false;
  }
  batch->mask |= 1u << index;
  if (batch->mask == batch->expected && !batch->delivering) Finish(end, 0);
  return true;
}
PageDeliveryResult PageReceivers::DeliverOne(const PageDataMessage& message, std::uint64_t end,
                                              std::size_t index, const std::function<bool()>& current) {
  if (!*active_ || !current()) return PageDeliveryResult::kReleased;
  auto function = functions_[message.route == "response" ? 0 : 1];
  if (!function || !function->IsValid() || !context_->IsValid() || !context_->Enter())
    return PageDeliveryResult::kFailed;
  function->ClearException();
  function->SetRethrowExceptions(false);
  CefV8ValueList arguments{CefV8Value::CreateString(message.payload)};
  if (message.route == "host") arguments.push_back(CefV8Value::CreateFunction("deliveryComplete",
      new DeliveryCompleteHandler(weak_from_this(), end, index)));
  auto result = function->ExecuteFunctionWithContext(context_, nullptr, arguments);
  const bool failed = !result || function->HasException() || !result->IsBool();
  const bool accepted = !failed && result->GetBoolValue();
  if (accepted && message.route == "response") Complete(end, index, true);
  context_->Exit();
  // The call may synchronously clear this page's record and receivers.
  if (!*active_ || !current()) return PageDeliveryResult::kReleased;
  return accepted ? PageDeliveryResult::kDelivered : PageDeliveryResult::kFailed;
}
PageDeliveryResult PageReceivers::Deliver(const PageDataEnvelope& data,
                                         const std::function<bool()>& current) {
  if (data.delivery_end < data.messages.size() || data.delivery_end - data.messages.size() != received_)
    return PageDeliveryResult::kFailed;
  std::size_t bytes = 0;
  for (const auto& item : batches_) bytes += item.second->bytes;
  auto batch = std::make_shared<Batch>();
  for (const auto& message : data.messages) batch->bytes += message.payload.size();
  if (batches_.size() >= 8 || bytes + batch->bytes > 512 * 1024 || batches_.count(data.delivery_end))
    return PageDeliveryResult::kFailed;
  batch->expected = (1u << data.messages.size()) - 1;
  batch->deadline = data.deadline;
  batches_[data.delivery_end] = batch;
  received_ = data.delivery_end;
  for (std::size_t index = 0; index < data.messages.size(); ++index) {
    const auto result = DeliverOne(data.messages[index], data.delivery_end, index, current);
    if (result != PageDeliveryResult::kDelivered) return result;
  }
  batch->delivering = false;
  if (batch->mask == batch->expected && batches_.count(data.delivery_end)) Finish(data.delivery_end, 0);
  return PageDeliveryResult::kDelivered;
}
void PageReceivers::Reject(std::uint64_t end) {
  batches_.erase(end);
  SendPageDataReceipt(frame_, token_, end, 1);
}
bool PageDataMatches(const PageDataEnvelope& data, std::uint64_t epoch,
                     std::uint64_t creation, std::uint64_t generation,
                     const std::string& document, const std::string& context) {
  return epoch > 0 && creation > 0 && generation > 0 &&
      data.helper_epoch == epoch && data.creation_sequence == creation &&
      data.page_generation == generation && !document.empty() && !context.empty() &&
      data.document_id == document && data.context_token == context;
}
bool ForwardPageData(CefRefPtr<CefFrame> frame, const std::string& session_id,
                     const PageDataEnvelope& data) {
  if (!frame || !frame->IsMain() || !IsLocalWebUIFrameUrl(frame->GetURL().ToString())) return false;
  auto message = CefProcessMessage::Create(kPageDataMessageName);
  auto args = message ? message->GetArgumentList() : nullptr;
  auto items = CefListValue::Create();
  if (!args || !items) return false;
  for (std::size_t index = 0; index < data.messages.size(); ++index) {
    auto item = CefListValue::Create();
    if (!item || !item->SetString(0, data.messages[index].route) ||
        !item->SetString(1, data.messages[index].payload) || !items->SetList(index, item)) return false;
  }
  if (!args->SetInt(0, kNexusWebUIBinaryProtocol) || !args->SetString(1, session_id) ||
      !args->SetString(2, data.document_id) || !args->SetString(3, data.context_token) ||
      !args->SetList(4, items) || !args->SetString(5, std::to_string(data.delivery_end)) ||
      !args->SetString(6, std::to_string(data.deadline))) return false;
  frame->SendProcessMessage(PID_RENDERER, message);
  return true;
}
bool WebUIRendererContext::OnProcessMessageReceived(CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame, CefProcessId source, CefRefPtr<CefProcessMessage> message) {
  CEF_REQUIRE_RENDERER_THREAD();
  if (!message) return false;
  if (message->GetName() == kUpstreamProgressName) {
    if (source == PID_BROWSER && browser && frame && frame->IsMain())
      upstreams_->Progress(message->GetArgumentList());
    return true;
  }
  if (message->GetName() != kPageDataMessageName) return false;
  if (source != PID_BROWSER || !browser || !frame || !frame->IsMain()) return true;
  return ReceivePageData(browser, frame, message->GetArgumentList());
}
bool WebUIRendererContext::ReceivePageData(CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args) {
  const auto* identity = ContextIdentity(browser, frame);
  const auto* metadata = BrowserMetadata(browser);
  PageDataEnvelope data;
  if (!ReadDeliveryHeader(args, &data)) return true;
  const auto wire_token = data.context_token;
  const auto end = data.delivery_end;
  if (!identity || !metadata || !IsTrustedLocalWebUIDocument(metadata->source_url, frame->GetURL().ToString()) ||
      !MatchesPage(args, *metadata, *identity)) {
    SendPageDataReceipt(frame, wire_token, end, 2);
    return true;
  }
  const auto token = identity->context_token;
  std::shared_ptr<PageReceivers> receivers;
  for (const auto& record : context_records_) if (record.identity.context_token == token) receivers = record.receivers;
  if (!receivers || data.deadline <= UpstreamNow() || data.deadline > UpstreamNow() + 5000 ||
      !ReadMessages(args->GetList(4), &data.messages)) {
    SendPageDataReceipt(frame, token, end, 1);
    FailCommunication(token);
    return true;
  }
  const auto result = receivers->Deliver(data, [this, browser, frame, token]() {
    const auto* current = ContextIdentity(browser, frame);
    return current && current->context_token == token;
  });
  if (result == PageDeliveryResult::kFailed) {
    receivers->Reject(end);
    FailCommunication(token);
  } else if (result == PageDeliveryResult::kReleased) ReleasePage(token);
  return true;
}
}  // namespace nexus_web_helper
