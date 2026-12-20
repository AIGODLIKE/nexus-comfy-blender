#include "common/surface/webui_upstream.h"
#include <chrono>
#include <limits>
#include "common/contract/event_payload.h"
#include "common/surface/webui_context.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {
bool ReadNumber(CefRefPtr<CefListValue> args, std::size_t index, std::uint64_t* value) {
  if (args->GetType(index) != VTYPE_STRING || args->GetString(index).length() > 20) return false;
  const auto text = args->GetString(index).ToString();
  if (text.empty() || (text.size() > 1 && text.front() == '0')) return false;
  *value = 0;
  for (const char digit : text) {
    if (digit < '0' || digit > '9' ||
        *value > (std::numeric_limits<std::uint64_t>::max() - (digit - '0')) / 10) return false;
    *value = *value * 10 + (digit - '0');
  }
  return true;
}
bool SetPositions(CefRefPtr<CefListValue> args, std::size_t offset,
                   const std::array<UpstreamPosition, 2>& positions) {
  for (std::size_t route = 0; route < 2; ++route)
    if (!args->SetString(offset + route * 2, std::to_string(positions[route].items)) ||
        !args->SetString(offset + route * 2 + 1, std::to_string(positions[route].bytes))) return false;
  return true;
}
bool ReadV8Batch(const std::string& token, const CefV8ValueList& args, PageUpstreamBatch* batch) {
  if (args.size() != 2 || !args[0]->IsString() || args[0]->GetStringValue().length() > 7 ||
      !args[1]->IsArray()) return false;
  const auto count = args[1]->GetArrayLength();
  if (count < 1 || count > static_cast<int>(kUpstreamBatchItems)) return false;
  std::size_t bytes = 0;
  batch->context_token = token;
  batch->kind = args[0]->GetStringValue().ToString();
  for (int index = 0; index < count; ++index) {
    auto item = args[1]->GetValue(index);
    if (!item || !item->IsArray() || item->GetArrayLength() != 3) return false;
    std::array<CefRefPtr<CefV8Value>, 3> fields;
    for (int field = 0; field < 3; ++field) {
      fields[field] = item->GetValue(field);
      if (!fields[field] || !fields[field]->IsString()) return false;
    }
    if (fields[0]->GetStringValue().length() > kMaxWebUIMessagePayloadBytes ||
        fields[1]->GetStringValue().length() > kPageMessageKeyBytes ||
        fields[2]->GetStringValue().length() > 5) return false;
    PageUpstreamMessage message{token, batch->kind, fields[0]->GetStringValue().ToString(),
        fields[1]->GetStringValue().ToString()};
    if (!ParseLatencyPhase(fields[2]->GetStringValue().ToString(), &message.latency)) return false;
    bytes += message.encoded_payload.size();
    if (bytes > kUpstreamBatchBytes) return false;
    batch->messages.push_back(std::move(message));
  }
  return ValidUpstreamBatch(*batch);
}
bool ReadDeadline(CefRefPtr<CefListValue> args, std::int64_t* value) {
  std::uint64_t deadline = 0;
  if (!ReadNumber(args, 5, &deadline) || deadline == 0 ||
      deadline > static_cast<std::uint64_t>(UpstreamNow() + kUpstreamDeadlineMs)) return false;
  *value = static_cast<std::int64_t>(deadline);
  return true;
}
bool SetBatchHeader(CefRefPtr<CefListValue> list, CefRefPtr<CefListValue> items,
                     const PageUpstreamBatch& batch, const UpstreamPosition& previous,
                     std::int64_t submitted_at) {
  return list->SetString(0, batch.context_token) && list->SetString(1, batch.kind) &&
      list->SetString(2, std::to_string(previous.items + batch.messages.size())) &&
      list->SetString(3, std::to_string(previous.bytes + UpstreamBatchBytes(batch))) &&
      list->SetList(4, items) && list->SetString(5, std::to_string(submitted_at + kUpstreamDeadlineMs));
}
class UpstreamHandler : public CefV8Handler {
 public:
  UpstreamHandler(std::weak_ptr<RendererUpstreams> owner, std::string token, bool registration)
      : owner_(std::move(owner)), token_(std::move(token)), registration_(registration) {}
  bool Execute(const CefString&, CefRefPtr<CefV8Value>, const CefV8ValueList& args,
               CefRefPtr<CefV8Value>& result, CefString& exception) override {
    auto owner = owner_.lock();
    bool accepted = false;
    if (owner) {
      if (registration_) accepted = args.size() == 1 && owner->Register(token_, args[0]);
      else accepted = owner->Post(token_, args, exception);
    }
    result = CefV8Value::CreateBool(accepted);
    return true;
  }
 private:
  std::weak_ptr<RendererUpstreams> owner_;
  std::string token_;
  bool registration_;
  IMPLEMENT_REFCOUNTING(UpstreamHandler);
};
}
std::int64_t UpstreamNow() {
  return std::chrono::duration_cast<std::chrono::milliseconds>(
      std::chrono::steady_clock::now().time_since_epoch()).count();
}
bool ReadUpstreamPositions(CefRefPtr<CefListValue> args, std::size_t offset,
                            std::array<UpstreamPosition, 2>* positions) {
  if (!args || args->GetSize() < offset + 4) return false;
  for (std::size_t route = 0; route < 2; ++route)
    if (!ReadNumber(args, offset + route * 2, &(*positions)[route].items) ||
        !ReadNumber(args, offset + route * 2 + 1, &(*positions)[route].bytes)) return false;
  return true;
}
bool ReadPageUpstreamBatch(CefRefPtr<CefListValue> args, PageUpstreamBatch* batch) {
  if (!args || !batch || args->GetSize() != 6 || args->GetType(0) != VTYPE_STRING ||
      args->GetString(0).length() > 128 || args->GetType(1) != VTYPE_STRING ||
      args->GetString(1).length() > 7 || !ReadNumber(args, 2, &batch->end.items) ||
      !ReadNumber(args, 3, &batch->end.bytes)) return false;
  if (!ReadDeadline(args, &batch->deadline)) return false;
  batch->context_token = args->GetString(0).ToString();
  batch->kind = args->GetString(1).ToString();
  auto items = args->GetList(4);
  if (!items || items->GetSize() < 1 || items->GetSize() > kUpstreamBatchItems) return false;
  for (std::size_t index = 0; index < items->GetSize(); ++index) {
    auto item = items->GetList(index);
    if (!item || item->GetSize() != 3 || item->GetType(0) != VTYPE_STRING ||
        item->GetString(0).length() > kMaxWebUIMessagePayloadBytes ||
        item->GetType(1) != VTYPE_STRING || item->GetString(1).length() > kPageMessageKeyBytes ||
        item->GetType(2) != VTYPE_STRING || item->GetString(2).length() > 5) return false;
    PageUpstreamMessage message{batch->context_token, batch->kind,
        item->GetString(0).ToString(), item->GetString(1).ToString()};
    if (!ParseLatencyPhase(item->GetString(2).ToString(), &message.latency)) return false;
    batch->messages.push_back(std::move(message));
  }
  return ValidUpstreamBatch(*batch);
}
void SendUpstreamProgress(CefRefPtr<CefFrame> frame, const std::string& token,
                          const std::array<UpstreamPosition, 2>& positions, std::size_t capacity) {
  auto message = CefProcessMessage::Create(kUpstreamProgressName);
  auto args = message->GetArgumentList();
  if (!args->SetString(0, token) || !SetPositions(args, 1, positions) ||
      !args->SetInt(5, static_cast<int>(capacity))) return;
  frame->SendProcessMessage(PID_RENDERER, message);
}
bool RendererUpstreams::Add(const std::string& token, CefRefPtr<CefV8Context> context,
                            std::shared_ptr<bool> active) {
  // Retired zero-data contexts awaiting admission/discard feedback count too.
  // This also bounds lifecycle IPC during repeated refresh while the browser stalls.
  std::size_t active_pages = 0;
  for (const auto& entry : pages_) if (!entry.second.retired) ++active_pages;
  if (active_pages >= kUpstreamMaxPages || pages_.size() >= kUpstreamProcessItems + kUpstreamMaxPages) return false;
  Page page;
  page.context = context;
  page.frame = context->GetFrame();
  page.browser = context->GetBrowser();
  page.active = std::move(active);
  page.created = UpstreamNow();
  pages_.emplace(token, std::move(page));
  ScheduleDeadline();
  return true;
}
CefRefPtr<CefV8Value> RendererUpstreams::Binding(const std::string& token) {
  return CefV8Value::CreateFunction("nexusWebUIPostMessage", new UpstreamHandler(weak_from_this(), token, false));
}
CefRefPtr<CefV8Value> RendererUpstreams::Registration(const std::string& token) {
  return CefV8Value::CreateFunction("registerUpstream", new UpstreamHandler(weak_from_this(), token, true));
}
bool RendererUpstreams::Register(const std::string& token, CefRefPtr<CefV8Value> function) {
  auto found = pages_.find(token);
  if (found == pages_.end() || found->second.retired || found->second.progress ||
      !function || !function->IsFunction()) return false;
  const auto current = CefV8Context::GetCurrentContext();
  if (!current || !current->IsSame(found->second.context)) return false;
  found->second.progress = function;
  Notify(token);
  return true;
}
bool RendererUpstreams::Post(const std::string& token, const CefV8ValueList& args, CefString& exception) {
  auto found = pages_.find(token);
  if (found == pages_.end() || found->second.retired || !*found->second.active) return false;
  auto& page = found->second;
  const auto current = CefV8Context::GetCurrentContext();
  if (!current || !current->IsSame(page.context) || !page.frame->IsMain() ||
      !IsLocalWebUIFrameUrl(page.frame->GetURL().ToString())) return false;
  if (page.credits.Expired(UpstreamNow())) { failed_(token, "upstream_expired"); Retire(token); return false; }
  PageUpstreamBatch batch;
  if (!ReadV8Batch(token, args, &batch)) { exception = "Invalid or oversized WebUI upstream batch."; return false; }
  std::size_t pending = 0;
  for (const auto& entry : pages_) pending += entry.second.credits.pending_items();
  if (pending + batch.messages.size() > kUpstreamProcessItems) return false;
  if (page.retired || !*page.active) return false;
  auto message = CefProcessMessage::Create(kNexusWebUIMessageName);
  auto list = message->GetArgumentList();
  auto items = CefListValue::Create();
  for (std::size_t index = 0; index < batch.messages.size(); ++index) {
    auto item = CefListValue::Create();
    if (!item->SetString(0, batch.messages[index].encoded_payload) ||
        !item->SetString(1, batch.messages[index].coalesce_key) ||
        !item->SetString(2, LatencyPhaseName(batch.messages[index].latency)) ||
        !items->SetList(index, item)) return false;
  }
  const auto previous = page.credits.submitted()[UpstreamRoute(batch.kind)];
  const auto submitted_at = UpstreamNow();
  if (!SetBatchHeader(list, items, batch, previous, submitted_at) ||
      !page.credits.Submit(&batch, submitted_at)) return false;
  page.frame->SendProcessMessage(PID_BROWSER, message);
  ScheduleDeadline();
  return true;
}
void RendererUpstreams::Progress(CefRefPtr<CefListValue> args) {
  if (!args || args->GetSize() != 6 || args->GetType(0) != VTYPE_STRING ||
      args->GetString(0).length() > 128 || args->GetType(5) != VTYPE_INT) return;
  const auto token = args->GetString(0).ToString();
  auto found = pages_.find(token);
  if (found == pages_.end()) return;
  auto& page = found->second;
  if (!page.retired && (page.credits.Expired(UpstreamNow()) ||
      (!page.credits.capacity() && UpstreamNow() - page.created >= kUpstreamDeadlineMs))) {
    failed_(token, "upstream_expired"); Retire(token); return;
  }
  std::array<UpstreamPosition, 2> positions{};
  if (!ReadUpstreamPositions(args, 1, &positions) ||
      !page.credits.Progress(positions, static_cast<std::size_t>(args->GetInt(5)))) {
    if (!page.retired) { failed_(token, "upstream_feedback"); Retire(token); }
    return;
  }
  if (page.retired && !page.credits.pending_items()) { pages_.erase(found); return; }
  Notify(token);
}
void RendererUpstreams::Notify(const std::string& token) {
  auto found = pages_.find(token);
  if (found == pages_.end()) return;
  auto& page = found->second;
  if (page.retired || !page.progress || !*page.active || !page.context->IsValid()) return;
  if (!page.context->Enter()) { failed_(token, "upstream_context"); Retire(token); return; }
  auto context = page.context;
  auto function = page.progress;
  function->ClearException();
  function->SetRethrowExceptions(false);
  auto result = function->ExecuteFunctionWithContext(context, nullptr,
      {CefV8Value::CreateInt(static_cast<int>(page.credits.available())),
       CefV8Value::CreateInt(static_cast<int>(page.credits.available_bytes())),
       CefV8Value::CreateInt(static_cast<int>(page.credits.capacity()))});
  const bool failed = !result || function->HasException();
  context->Exit();
  if (failed) { failed_(token, "upstream_receiver"); Retire(token); }
}
void RendererUpstreams::Retire(const std::string& token) {
  auto found = pages_.find(token);
  if (found == pages_.end() || found->second.retired) return;
  auto& page = found->second;
  page.retired = true;
  *page.active = false;
  page.progress = nullptr;
  page.context = nullptr;
  auto message = CefProcessMessage::Create(kUpstreamRetiredName);
  auto args = message->GetArgumentList();
  if (args->SetString(0, token) && SetPositions(args, 1, page.credits.submitted()))
    page.frame->SendProcessMessage(PID_BROWSER, message);
}
void RendererUpstreams::ForgetBrowser(CefRefPtr<CefBrowser> browser) {
  // Browser destruction proves this endpoint can no longer submit work.
  // Distinct browser instances can share an ID during document replacement.
  for (auto item = pages_.begin(); item != pages_.end();) {
    if (item->second.browser && item->second.browser->IsSame(browser)) {
      *item->second.active = false;
      item = pages_.erase(item);
    } else ++item;
  }
}
void RendererUpstreams::ScheduleDeadline() {
  if (deadline_scheduled_) return;
  deadline_scheduled_ = true;
  CefPostDelayedTask(TID_RENDERER, base::BindOnce([](std::weak_ptr<RendererUpstreams> weak) {
    if (auto owner = weak.lock()) owner->CheckDeadline();
  }, weak_from_this()), 100);
}
void RendererUpstreams::CheckDeadline() {
  deadline_scheduled_ = false;
  std::vector<std::string> expired;
  bool pending = false;
  const auto now = UpstreamNow();
  for (const auto& entry : pages_) {
    const auto& page = entry.second;
    if (page.retired) continue;
    if (page.credits.Expired(now) || (!page.credits.capacity() && now - page.created >= kUpstreamDeadlineMs))
      expired.push_back(entry.first);
    else if (!page.credits.capacity() || page.credits.pending_items()) pending = true;
  }
  for (const auto& token : expired) { failed_(token, "upstream_expired"); Retire(token); }
  if (pending) ScheduleDeadline();
}
}  // namespace nexus_web_helper
