#include "common/surface/browser_upstreams.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
BrowserUpstreams::BrowserUpstreams(Write write, Failed failed)
    : queue_([this](const std::string& token, const std::array<UpstreamPosition, 2>& positions,
                    std::size_t capacity) { Progress(token, positions, capacity); }),
      write_(std::move(write)), failed_(std::move(failed)) {}
bool BrowserUpstreams::Admit(const std::string& surface, const std::string& token, CefRefPtr<CefFrame> frame) {
  if (!frame || endpoints_.count(token)) return false;
  endpoints_.emplace(token, Endpoint{surface, frame});
  if (!queue_.Admit(surface, token)) { endpoints_.erase(token); return false; }
  Schedule();
  return true;
}
void BrowserUpstreams::CancelAdmission(const std::string& token) {
  if (queue_.CancelAdmission(token)) endpoints_.erase(token);
}
bool BrowserUpstreams::Receive(CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args) {
  PageUpstreamBatch batch;
  if (!ReadPageUpstreamBatch(args, &batch)) return false;
  auto found = endpoints_.find(batch.context_token);
  if (found == endpoints_.end() || !frame || found->second.frame->GetIdentifier() != frame->GetIdentifier()) return false;
  const auto token = batch.context_token;
  const auto result = queue_.Receive(std::move(batch), UpstreamNow());
  if (result == UpstreamReceive::kExpired) failed_(found->second.surface, token, "webui_upstream_timeout");
  Schedule();
  return result != UpstreamReceive::kInvalid;
}
bool BrowserUpstreams::Seal(CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args) {
  if (!args || args->GetSize() != 5 || args->GetType(0) != VTYPE_STRING ||
      args->GetString(0).length() > 128) return false;
  const auto token = args->GetString(0).ToString();
  std::array<UpstreamPosition, 2> positions{};
  if (!frame || !ReadUpstreamPositions(args, 1, &positions)) return false;
  auto found = endpoints_.find(token);
  if (found == endpoints_.end()) {
    // Admission may have failed before a browser record existed. A sealed zero
    // prefix proves no page payload was submitted, and settles the renderer's
    // bounded bootstrap record without granting a live/new context credit.
    if (positions == std::array<UpstreamPosition, 2>{})
      SendUpstreamProgress(frame, token, positions, kUpstreamPageBase);
    return true;
  }
  if (found->second.frame->GetIdentifier() != frame->GetIdentifier() ||
      !queue_.Seal(token, positions)) return false;
  // The final prefix also acknowledges retirement when its counters did not change.
  found->second.feedback_pending = true;
  Schedule();
  return true;
}
void BrowserUpstreams::RetireSurface(const std::string& surface) {
  queue_.ForgetSurface(surface);
  Schedule();
}
void BrowserUpstreams::DestroySurface(const std::string& surface) {
  queue_.DestroySurface(surface);
  for (auto item = endpoints_.begin(); item != endpoints_.end();) {
    if (item->second.surface == surface) item = endpoints_.erase(item);
    else ++item;
  }
}
void BrowserUpstreams::Progress(const std::string& token,
                                const std::array<UpstreamPosition, 2>& positions, std::size_t capacity) {
  auto found = endpoints_.find(token);
  if (found == endpoints_.end()) return;
  auto& endpoint = found->second;
  if (endpoint.capacity == capacity && endpoint.positions == positions) return;
  endpoint.capacity = capacity;
  endpoint.positions = positions;
  endpoint.feedback_pending = true;
}
void BrowserUpstreams::Schedule() {
  if (scheduled_) return;
  scheduled_ = true;
  CefPostDelayedTask(TID_UI, base::BindOnce([](std::weak_ptr<BrowserUpstreams> weak) {
    if (auto owner = weak.lock()) owner->Flush();
  }, weak_from_this()), 4);
}
void BrowserUpstreams::Flush() {
  scheduled_ = false;
  queue_.Flush(UpstreamNow(), [this](const std::string& token, const PageUpstreamMessage& message) {
    const auto found = endpoints_.find(token);
    return found == endpoints_.end() ? UpstreamWrite::kFailed :
        write_(found->second.surface, found->second.frame, message);
  }, [this](const std::string& token, const char* reason) {
    const auto found = endpoints_.find(token);
    if (found != endpoints_.end()) failed_(found->second.surface, token, reason);
  });
  for (auto item = endpoints_.begin(); item != endpoints_.end();) {
    auto& endpoint = item->second;
    if (endpoint.feedback_pending) {
      SendUpstreamProgress(endpoint.frame, item->first, endpoint.positions, endpoint.capacity);
      endpoint.feedback_pending = false;
    }
    if (!queue_.Contains(item->first)) item = endpoints_.erase(item);
    else ++item;
  }
  if (queue_.HasPending()) Schedule();
}
}  // namespace nexus_web_helper
