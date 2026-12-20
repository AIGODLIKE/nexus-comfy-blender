#include "common/runtime/page_upstream_queue.h"
#include <algorithm>
#include <limits>
#include <set>

namespace nexus_web_helper {
namespace {
constexpr std::size_t kQueueBase = 4;
constexpr std::size_t kQueuePageMax = 16;
constexpr std::size_t kQueueProcessMax = 128;
constexpr std::size_t kLatestKeys = 8;
std::size_t PendingCount(const std::array<UpstreamPosition, 2>& end,
                         const std::array<UpstreamPosition, 2>& start) {
  return static_cast<std::size_t>((end[0].items - start[0].items) +
                                 (end[1].items - start[1].items));
}
}
std::size_t PageUpstreamQueue::charged_items() const {
  std::size_t count = 0;
  for (const auto& entry : pages_) {
    const auto& page = entry.second;
    count += page.active || !page.sealed ? page.capacity : PendingCount(page.submitted, page.received);
  }
  return count;
}
bool PageUpstreamQueue::CanReserve(std::size_t pending) const {
  std::size_t active = 0;
  for (const auto& entry : pages_) if (entry.second.active) ++active;
  return pending <= kUpstreamMaxPages - active &&
      charged_items() + pending * kUpstreamPageBase <= kUpstreamProcessItems;
}
bool PageUpstreamQueue::CancelAdmission(const std::string& token) {
  const auto found = pages_.find(token);
  if (found == pages_.end()) return true;
  const auto& page = found->second;
  if (page.received != std::array<UpstreamPosition, 2>{}) return false;
  pages_.erase(found);
  return true;
}
bool PageUpstreamQueue::Admit(const std::string& surface, const std::string& token) {
  if (token.empty() || token.size() > 128 || pages_.count(token)) return false;
  std::size_t active = 0;
  for (const auto& entry : pages_) if (entry.second.active) ++active;
  const auto charge = charged_items();
  if (active >= kUpstreamMaxPages || charge > kUpstreamProcessItems - kUpstreamPageBase) return false;
  Page page;
  page.surface = surface;
  // Preserve the basic window of every other page before lending spare slots.
  const auto reserve = (kUpstreamMaxPages - active - 1) * kUpstreamPageBase;
  const auto spare = kUpstreamProcessItems - charge;
  page.capacity = std::min(kUpstreamPageMax, spare > reserve ? spare - reserve : kUpstreamPageBase);
  auto item = pages_.emplace(token, std::move(page)).first;
  Report(token, item->second);
  return true;
}
void PageUpstreamQueue::Report(const std::string& token, const Page& page) {
  progress_(token, page.consumed, page.capacity);
}
UpstreamReceive PageUpstreamQueue::Receive(PageUpstreamBatch batch, std::int64_t now) {
  auto found = pages_.find(batch.context_token);
  if (found == pages_.end() || !ValidUpstreamBatch(batch)) return UpstreamReceive::kInvalid;
  auto& page = found->second;
  const auto route = UpstreamRoute(batch.kind);
  const auto count = batch.messages.size();
  const auto bytes = UpstreamBatchBytes(batch);
  const auto previous = page.received[route];
  if (batch.end.items <= previous.items) { Report(found->first, page); return UpstreamReceive::kAccepted; }
  if (count > std::numeric_limits<std::uint64_t>::max() - previous.items ||
      bytes > std::numeric_limits<std::uint64_t>::max() - previous.bytes ||
      batch.end.items != previous.items + count || batch.end.bytes != previous.bytes + bytes)
    return UpstreamReceive::kInvalid;
  if (page.sealed && (batch.end.items > page.submitted[route].items ||
                      batch.end.bytes > page.submitted[route].bytes)) return UpstreamReceive::kInvalid;
  if (page.active && PendingCount(page.received, page.consumed) + count > page.capacity) return UpstreamReceive::kInvalid;
  page.received[route] = batch.end;
  if (!page.active) {
    page.consumed[route] = batch.end;
    Report(found->first, page);
    CollectRetired();
    return UpstreamReceive::kAccepted;
  }
  if (batch.deadline <= now) {
    Retire(found->first);
    return UpstreamReceive::kExpired;
  }
  page.inbox[route].push_back({std::move(batch), now});
  if (!ConsumeInbox(page, now)) { Retire(found->first); return UpstreamReceive::kExpired; }
  Report(found->first, page);
  return UpstreamReceive::kAccepted;
}
std::size_t PageUpstreamQueue::QueueCharge(const Page& page) const {
  return std::max(kQueueBase, page.ordered.size() + page.latest.size());
}
bool PageUpstreamQueue::MoveBatch(Page& page, const Incoming& incoming) {
  std::size_t ordered = page.ordered.size();
  std::set<std::string> latest;
  for (const auto& entry : page.latest) latest.insert(entry.first);
  for (const auto& message : incoming.batch.messages) {
    if (message.kind == "ordered") {
      if (message.latency == LatencyPhase::kEnd) latest.erase(message.coalesce_key);
      ++ordered;
    } else latest.insert(message.coalesce_key);
  }
  const auto count = ordered + latest.size();
  const bool finish = incoming.batch.kind == "ordered" &&
      incoming.batch.messages.back().latency == LatencyPhase::kEnd;
  if (count > kQueuePageMax || (!finish && count == kQueuePageMax) || latest.size() > kLatestKeys)
    return false;
  std::size_t charged = (kUpstreamMaxPages - 1) * kQueueBase + std::max(kQueueBase, count);
  for (const auto& entry : pages_) {
    if (&entry.second != &page && entry.second.active) charged += QueueCharge(entry.second) - kQueueBase;
  }
  if (charged > kQueueProcessMax) return false;
  for (const auto& message : incoming.batch.messages) {
    if (message.kind == "ordered") {
      if (message.latency == LatencyPhase::kEnd) page.latest.erase(message.coalesce_key);
      page.ordered.push_back({message, incoming.at});
    } else {
      const auto previous = page.latest.find(message.coalesce_key);
      const auto at = previous == page.latest.end() ? incoming.at : previous->second.at;
      page.latest[message.coalesce_key] = {message, at};
    }
  }
  return true;
}
bool PageUpstreamQueue::ConsumeInbox(Page& page, std::int64_t now) {
  for (std::size_t route = 0; route < 2; ++route) {
    auto& inbox = page.inbox[route];
    while (!inbox.empty()) {
      if (inbox.front().batch.deadline <= now) return false;
      if (!MoveBatch(page, inbox.front())) break;
      page.consumed[route] = inbox.front().batch.end;
      inbox.pop_front();
    }
  }
  return true;
}
void PageUpstreamQueue::Retire(const std::string& token) {
  auto found = pages_.find(token);
  if (found == pages_.end()) return;
  auto& page = found->second;
  page.active = false;
  page.ordered.clear();
  page.latest.clear();
  page.inbox = {};
  page.consumed = page.received;  // Actual browser-owned payloads were discarded above.
  Report(token, page);
  CollectRetired();
}
bool PageUpstreamQueue::Seal(const std::string& token, const std::array<UpstreamPosition, 2>& submitted) {
  auto found = pages_.find(token);
  if (found == pages_.end()) return true;
  auto& page = found->second;
  if (page.sealed) return page.submitted == submitted;
  for (std::size_t route = 0; route < 2; ++route)
    if (submitted[route].items < page.received[route].items ||
        submitted[route].bytes < page.received[route].bytes) return false;
  std::size_t remaining = 0;
  std::size_t remaining_bytes = 0;
  for (std::size_t route = 0; route < 2; ++route) {
    const auto items = submitted[route].items - page.received[route].items;
    const auto bytes = submitted[route].bytes - page.received[route].bytes;
    if (items > page.capacity - remaining ||
        bytes > page.capacity * kUpstreamBatchBytes - remaining_bytes) return false;
    remaining += static_cast<std::size_t>(items);
    remaining_bytes += static_cast<std::size_t>(bytes);
  }
  page.submitted = submitted;
  page.sealed = true;
  Retire(token);
  return true;
}
void PageUpstreamQueue::CollectRetired() {
  for (auto item = pages_.begin(); item != pages_.end();) {
    const auto& page = item->second;
    if (!page.active && page.sealed && page.received == page.submitted) item = pages_.erase(item);
    else ++item;
  }
}
void PageUpstreamQueue::ForgetSurface(const std::string& surface) {
  std::vector<std::string> tokens;
  for (const auto& entry : pages_) if (entry.second.surface == surface) tokens.push_back(entry.first);
  for (const auto& token : tokens) Retire(token);
}
void PageUpstreamQueue::DestroySurface(const std::string& surface) {
  for (auto item = pages_.begin(); item != pages_.end();) {
    if (item->second.surface == surface) item = pages_.erase(item);
    else ++item;
  }
}
bool PageUpstreamQueue::Expired(const Page& page, std::int64_t now) {
  for (const auto& route : page.inbox)
    if (!route.empty() && now >= route.front().batch.deadline) return true;
  if (!page.ordered.empty() && now - page.ordered.front().at >= kUpstreamDeadlineMs) return true;
  for (const auto& entry : page.latest)
    if (now - entry.second.at >= kUpstreamDeadlineMs) return true;
  return false;
}
void PageUpstreamQueue::Flush(std::int64_t now, const Write& write, const Failed& failed) {
  std::size_t count = 0, bytes = 0;
  std::vector<std::string> tokens;
  auto begin = pages_.upper_bound(last_page_);
  for (auto item = begin; item != pages_.end(); ++item) tokens.push_back(item->first);
  for (auto item = pages_.begin(); item != begin; ++item) tokens.push_back(item->first);
  for (const auto& token : tokens) {
    auto found = pages_.find(token);
    if (found == pages_.end() || !found->second.active) continue;
    auto& page = found->second;
    if (Expired(page, now)) { Retire(token); failed(token, "webui_upstream_timeout"); continue; }
    // One item per page per pass; one blocked page cannot stop another page.
    auto latest = std::min_element(page.latest.begin(), page.latest.end(),
        [](const auto& left, const auto& right) { return left.second.at < right.second.at; });
    const bool use_ordered = !page.ordered.empty() &&
        (latest == page.latest.end() || page.ordered.front().at <= latest->second.at);
    const Item* next = use_ordered ? &page.ordered.front() :
        (latest != page.latest.end() ? &latest->second : nullptr);
    if (next) {
      const auto cost = next->message.encoded_payload.size();
      if (count == 16 || bytes + cost > 256 * 1024) break;
      const auto result = write(token, next->message);
      // The callback may terminate a page, but Retire deliberately retains its
      // unsealed record until the renderer's final submitted prefix arrives.
      found = pages_.find(token);
      if (found == pages_.end() || !found->second.active) continue;
      if (result == UpstreamWrite::kFailed) { Retire(token); failed(token, "webui_upstream_transmission_failed"); continue; }
      if (result == UpstreamWrite::kAccepted) {
        ++count;
        bytes += cost;
        last_page_ = token;
        if (use_ordered) page.ordered.pop_front();
        else page.latest.erase(latest);
      }
    }
    if (!ConsumeInbox(page, now)) { Retire(token); failed(token, "webui_upstream_timeout"); continue; }
    Report(token, page);
  }
}
bool PageUpstreamQueue::HasPending() const { return queued_items() || inbox_items(); }
std::size_t PageUpstreamQueue::queued_items() const {
  std::size_t count = 0;
  for (const auto& entry : pages_) count += entry.second.ordered.size() + entry.second.latest.size();
  return count;
}
std::size_t PageUpstreamQueue::inbox_items() const {
  std::size_t count = 0;
  for (const auto& entry : pages_)
    for (const auto& route : entry.second.inbox)
      for (const auto& incoming : route) count += incoming.batch.messages.size();
  return count;
}
}  // namespace nexus_web_helper
