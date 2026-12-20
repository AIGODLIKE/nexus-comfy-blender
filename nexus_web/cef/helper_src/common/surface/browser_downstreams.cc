#include "common/surface/browser_downstreams.h"
#include "common/surface/webui_page_delivery.h"
#include "common/surface/webui_upstream.h"
#include "common/contract/event_payload.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include <charconv>
#include <algorithm>
#include <sstream>

namespace nexus_web_helper {
bool BrowserDownstreams::Admit(const std::string& surface, CefRefPtr<CefFrame> frame, const PageDataEnvelope& identity) {
  if (!frame || !queue_.Admit(surface, identity)) return false;
  frames_.emplace(identity.context_token, frame);
  return true;
}
bool BrowserDownstreams::Submit(const std::string& surface, CefRefPtr<CefFrame> frame, const PageDataEnvelope& data) {
  if (!frame || !queue_.Submit(surface, data, UpstreamNow())) return false;
  frames_[data.context_token] = frame;
  Schedule();
  return true;
}
void BrowserDownstreams::Schedule() {
  if (scheduled_ || queue_.Next().empty()) return;
  scheduled_ = true;
  CefPostTask(TID_UI, base::BindOnce(&BrowserDownstreams::Flush, shared_from_this()));
}
void BrowserDownstreams::Flush() {
  scheduled_ = false;
  std::size_t size = 0;
  for (int count = 0; count < 16; ++count) {
    const auto token = queue_.Next();
    const auto* data = queue_.Pending(token);
    if (!data) break;
    std::size_t bytes = 0;
    for (const auto& item : data->messages) bytes += item.payload.size();
    if (size + bytes > 256 * 1024) break;
    const auto surface = queue_.pages().at(token).surface;
    const auto endpoint = frames_.find(token);
    if (data->deadline <= UpstreamNow() || endpoint == frames_.end() ||
        !ForwardPageData(endpoint->second, surface, *data)) {
      Fail(token, "page_data_forward_failed");
      continue;
    }
    queue_.Sent(token);
    size += bytes;
  }
  FlushFeedback();
  Schedule();
}
void BrowserDownstreams::Receive(CefRefPtr<CefFrame> frame, CefRefPtr<CefListValue> args) {
  if (!frame || !args || args->GetSize() != 3 || args->GetType(0) != VTYPE_STRING ||
      args->GetString(0).length() > 128 || args->GetType(1) != VTYPE_STRING ||
      args->GetString(1).length() > 20 || args->GetType(2) != VTYPE_INT) return;
  const auto token = args->GetString(0).ToString();
  const auto text = args->GetString(1).ToString();
  std::uint64_t end = 0;
  const auto result = std::from_chars(text.data(), text.data() + text.size(), end);
  const auto endpoint = frames_.find(token);
  const auto browser = frame->GetBrowser();
  if (result.ec != std::errc() || result.ptr != text.data() + text.size() || !end || endpoint == frames_.end() ||
      endpoint->second->GetIdentifier() != frame->GetIdentifier() ||
      !browser || !endpoint->second->GetBrowser() ||
      endpoint->second->GetBrowser()->GetIdentifier() != browser->GetIdentifier()) return;
  const auto expired = queue_.Expired(UpstreamNow());
  if (std::find(expired.begin(), expired.end(), token) != expired.end()) Fail(token, "page_data_expired");
  if (!queue_.Consume(token, end, args->GetInt(2))) return;
  if (args->GetInt(2) == 1) Fail(token, "page_data_receiver_failed");
  FlushFeedback();
}
void BrowserDownstreams::Fail(const std::string& token, const char* reason) {
  const auto found = queue_.pages().find(token);
  if (found == queue_.pages().end()) return;
  const auto surface = found->second.surface;
  queue_.Retire(token);
  failed_(surface, token, reason);
}
void BrowserDownstreams::FlushFeedback() {
  for (const auto& item : queue_.pages()) {
    const auto& page = item.second;
    if (page.feedback_sequence || !page.consumed ||
        (page.consumed == page.published && page.terminal == page.published_terminal)) continue;
    std::ostringstream body;
    body << "{\"context\":\"" << JsonEscape(item.first) << "\",\"creation\":" << page.identity.creation_sequence
         << ",\"generation\":" << page.identity.page_generation << ",\"epoch\":" << page.identity.helper_epoch
         << ",\"end\":" << page.consumed << ",\"dispatched\":" << page.dispatched << ",\"status\":" << page.terminal << "}";
    const auto sequence = progress_({page.surface, item.first, page.identity.creation_sequence, page.identity.page_generation}, body.str());
    if (sequence) queue_.FeedbackPublished(item.first, sequence);
  }
}
void BrowserDownstreams::Poll() {
  for (const auto& token : queue_.Expired(UpstreamNow())) Fail(token, "page_data_expired");
  FlushFeedback();
  CollectFrames();
  Schedule();
}
void BrowserDownstreams::RetireSurface(const std::string& surface) {
  queue_.RetireSurface(surface);
  FlushFeedback();
  CollectFrames();
}
void BrowserDownstreams::DestroySurface(const std::string& surface) {
  for (const auto& item : queue_.pages())
    if (item.second.surface == surface) frames_.erase(item.first);
  queue_.DestroySurface(surface);
  FlushFeedback();
  CollectFrames();
}
void BrowserDownstreams::FeedbackConsumed(std::uint64_t sequence) {
  queue_.FeedbackConsumed(sequence);
  CollectFrames();
}
void BrowserDownstreams::CollectFrames() {
  for (auto item = frames_.begin(); item != frames_.end();) {
    if (!queue_.pages().count(item->first)) item = frames_.erase(item);
    else ++item;
  }
}
}
