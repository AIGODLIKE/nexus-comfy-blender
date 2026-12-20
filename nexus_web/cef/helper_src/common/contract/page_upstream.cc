#include "common/contract/page_upstream.h"
#include <limits>

namespace nexus_web_helper {
std::size_t UpstreamRoute(const std::string& kind) { return kind == "ordered" ? 0 : 1; }
std::size_t UpstreamBatchBytes(const PageUpstreamBatch& batch) {
  std::size_t bytes = 0;
  for (const auto& message : batch.messages) bytes += message.encoded_payload.size();
  return bytes;
}
bool ValidUpstreamBatch(const PageUpstreamBatch& batch) {
  if ((batch.kind != "ordered" && batch.kind != "latest") || batch.messages.empty() ||
      batch.messages.size() > kUpstreamBatchItems || UpstreamBatchBytes(batch) > kUpstreamBatchBytes)
    return false;
  for (const auto& message : batch.messages)
    if (message.context_token != batch.context_token || message.kind != batch.kind ||
        !ValidPageUpstreamMessage(message)) return false;
  return true;
}
bool PageUpstreamCredits::Submit(PageUpstreamBatch* batch, std::int64_t now) {
  if (!batch || !ValidUpstreamBatch(*batch)) return false;
  const auto count = batch->messages.size();
  const auto bytes = UpstreamBatchBytes(*batch);
  const bool finish = batch->kind == "ordered" && batch->messages.back().latency == LatencyPhase::kEnd;
  if (count > available() || bytes > available_bytes() ||
      (!finish && count == available())) return false;
  const auto route = UpstreamRoute(batch->kind);
  const auto previous = submitted_[route];
  if (count > std::numeric_limits<std::uint64_t>::max() - previous.items ||
      bytes > std::numeric_limits<std::uint64_t>::max() - previous.bytes) return false;
  batch->end = {previous.items + count, previous.bytes + bytes};
  batch->deadline = now + kUpstreamDeadlineMs;
  flights_[route].push_back({batch->end, count, bytes, now});
  submitted_[route] = batch->end;
  pending_items_ += count;
  pending_bytes_ += bytes;
  return true;
}
bool PageUpstreamCredits::Progress(const std::array<UpstreamPosition, 2>& consumed,
                                  std::size_t capacity) {
  if (capacity < kUpstreamPageBase || capacity > kUpstreamPageMax) return false;
  // Validate both routes before changing either ledger. Old feedback is a no-op;
  // a future or partially matching prefix cannot mint credit.
  for (std::size_t route = 0; route < 2; ++route) {
    const auto& target = consumed[route];
    if (target.items <= consumed_[route].items) {
      if (target.items == consumed_[route].items && target.bytes != consumed_[route].bytes) return false;
      continue;
    }
    bool found = false;
    for (const auto& flight : flights_[route]) if (flight.end == target) found = true;
    if (!found) return false;
  }
  if (capacity > capacity_) capacity_ = capacity;
  for (std::size_t route = 0; route < 2; ++route) {
    while (!flights_[route].empty() && flights_[route].front().end.items <= consumed[route].items) {
      const auto flight = flights_[route].front();
      flights_[route].pop_front();
      pending_items_ -= flight.items;
      pending_bytes_ -= flight.bytes;
      consumed_[route] = flight.end;
    }
  }
  return true;
}
bool PageUpstreamCredits::Expired(std::int64_t now) const {
  for (const auto& route : flights_)
    if (!route.empty() && now - route.front().at >= kUpstreamDeadlineMs) return true;
  return false;
}
}  // namespace nexus_web_helper
