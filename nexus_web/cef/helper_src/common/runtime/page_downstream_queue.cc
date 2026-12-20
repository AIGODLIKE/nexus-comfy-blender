#include "common/runtime/page_downstream_queue.h"
#include <algorithm>

namespace nexus_web_helper {
namespace {
bool ValidDelivery(const PageDataEnvelope& data, std::int64_t now) {
  if (data.context_token.empty() || data.messages.empty() || data.messages.size() > kPageDataMaxItems ||
      data.deadline <= now || data.deadline > now + 5000) return false;
  std::size_t bytes = 0;
  for (const auto& message : data.messages) {
    if (!ValidPageDataMessage(message)) return false;
    bytes += message.payload.size();
  }
  return bytes <= kPageDataMaxBytes;
}
}
std::size_t PageDownstreamQueue::charged() const {
  std::size_t charge = 0;
  for (const auto& item : pages_)
    charge += item.second.active ? std::max<std::size_t>(2, item.second.flights.size())
                                 : item.second.flights.size();
  return charge;
}
bool PageDownstreamQueue::CanReserve(std::size_t pending) const {
  const auto active = std::count_if(pages_.begin(), pages_.end(), [](const auto& item) { return item.second.active; });
  return pending <= 12 - static_cast<std::size_t>(active) && pages_.size() + pending <= 76 && charged() + pending * 2 <= 64;
}
bool PageDownstreamQueue::Admit(const std::string& surface, const PageDataEnvelope& identity) {
  if (surface.empty() || identity.context_token.empty() || pages_.count(identity.context_token) || !CanReserve(1)) return false;
  Page page;
  page.surface = surface;
  page.identity = identity;
  page.identity.messages.clear();
  pages_.emplace(identity.context_token, std::move(page));
  return true;
}
bool PageDownstreamQueue::Submit(const std::string& surface, const PageDataEnvelope& data, std::int64_t now) {
  if (surface.empty() || !ValidDelivery(data, now)) return false;
  auto found = pages_.find(data.context_token);
  if (found == pages_.end()) {
    if (data.delivery_end != data.messages.size()) return false;
    if (!Admit(surface, data)) return false;
    found = pages_.find(data.context_token);
  }
  auto& page = found->second;
  const auto active = std::count_if(pages_.begin(), pages_.end(), [](const auto& item) { return item.second.active; });
  if (!page.active || page.surface != surface || page.identity.creation_sequence != data.creation_sequence ||
      page.identity.helper_epoch != data.helper_epoch || page.identity.page_generation != data.page_generation ||
      page.identity.document_id != data.document_id || data.delivery_end < data.messages.size() ||
      data.delivery_end - data.messages.size() != page.submitted || page.flights.size() >= 8 ||
      (page.flights.size() >= 2 && charged() + (12 - active) * 2 + 1 > 64)) return false;
  page.flights.push_back({data, page.submitted});
  page.submitted = data.delivery_end;
  return true;
}
const PageDataEnvelope* PageDownstreamQueue::Pending(const std::string& token) const {
  const auto found = pages_.find(token);
  if (found == pages_.end() || !found->second.active) return nullptr;
  for (const auto& flight : found->second.flights)
    if (!flight.sent && !flight.consumed) return &flight.data;
  return nullptr;
}
std::string PageDownstreamQueue::Next() const {
  for (auto item = pages_.upper_bound(last_); item != pages_.end(); ++item)
    if (Pending(item->first)) return item->first;
  for (const auto& item : pages_) if (Pending(item.first)) return item.first;
  return {};
}
void PageDownstreamQueue::Sent(const std::string& token) {
  for (auto& flight : pages_.at(token).flights) {
    if (!flight.sent && !flight.consumed) {
      flight.sent = true;
      flight.data.messages.clear();
      last_ = token;
      return;
    }
  }
}
void PageDownstreamQueue::Advance(Page& page) {
  while (!page.flights.empty() && page.flights.front().consumed) {
    const auto& flight = page.flights.front();
    if (flight.status == 0 && page.dispatched == flight.begin) page.dispatched = flight.data.delivery_end;
    page.consumed = flight.data.delivery_end;
    page.flights.pop_front();
  }
}
bool PageDownstreamQueue::Consume(const std::string& token, std::uint64_t end, int status) {
  auto found = pages_.find(token);
  if (found == pages_.end() || status < 0 || status > 2) return false;
  auto& page = found->second;
  auto flight = std::find_if(page.flights.begin(), page.flights.end(),
      [end](const Flight& value) { return value.data.delivery_end == end && value.sent; });
  if (flight == page.flights.end() || flight->consumed) return false;
  flight->consumed = true;
  flight->status = status;
  if (status == 1 || (status == 2 && page.terminal == 0)) page.terminal = status;
  Advance(page);
  return true;
}
void PageDownstreamQueue::RetireSurface(const std::string& surface) {
  std::vector<std::string> tokens;
  for (const auto& item : pages_) if (item.second.surface == surface && item.second.active) tokens.push_back(item.first);
  for (const auto& token : tokens) Retire(token);
}
void PageDownstreamQueue::DestroySurface(const std::string& surface) {
  for (auto& item : pages_) {
    auto& page = item.second;
    if (page.surface != surface) continue;
    page.active = false;
    if (!page.terminal) page.terminal = 2;
    for (auto& flight : page.flights) {
      if (!flight.consumed) { flight.consumed = true; flight.status = 2; flight.data.messages.clear(); }
    }
    Advance(page);
  }
  Collect();
}
void PageDownstreamQueue::Retire(const std::string& token) {
  const auto found = pages_.find(token);
  if (found == pages_.end() || !found->second.active) return;
  auto& page = found->second;
  page.active = false;
  if (!page.terminal) page.terminal = 2;
  for (auto& flight : page.flights) {
    if (!flight.sent) { flight.consumed = true; flight.status = 2; flight.data.messages.clear(); }
  }
  Advance(page);
  Collect();
}
void PageDownstreamQueue::FeedbackPublished(const std::string& token, std::uint64_t sequence) {
  auto& page = pages_.at(token);
  page.published = page.consumed;
  page.published_terminal = page.terminal;
  page.feedback_sequence = sequence;
}
void PageDownstreamQueue::FeedbackConsumed(std::uint64_t sequence) {
  for (auto& item : pages_)
    if (item.second.feedback_sequence == sequence) item.second.feedback_sequence = 0;
  Collect();
}
void PageDownstreamQueue::Collect() {
  for (auto item = pages_.begin(); item != pages_.end();) {
    const auto& page = item->second;
    if (!page.active && page.flights.empty() && !page.feedback_sequence && page.consumed == page.published &&
        (!page.consumed || page.terminal == page.published_terminal)) item = pages_.erase(item);
    else ++item;
  }
}
std::vector<std::string> PageDownstreamQueue::Expired(std::int64_t now) const {
  std::vector<std::string> expired;
  for (const auto& item : pages_) if (item.second.active &&
      std::any_of(item.second.flights.begin(), item.second.flights.end(),
          [now](const Flight& flight) { return !flight.consumed && flight.data.deadline <= now; }))
    expired.push_back(item.first);
  return expired;
}
}
