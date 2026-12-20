#include "common/runtime/low_latency_demands.h"
#include <algorithm>
#include <cmath>

namespace nexus_web_helper {
bool LowLatencyDemands::Update(const std::string& owner, const std::string& key,
                               LatencyPhase phase, double now) {
  Expire(now);
  if (phase == LatencyPhase::kNone) return true;
  const auto identity = std::make_pair(owner, key);
  auto found = demands_.find(identity);
  if (phase == LatencyPhase::kEnd) { demands_.erase(identity); return true; }
  if (phase == LatencyPhase::kRenew) {
    if (found != demands_.end()) found->second = {now + 5000, now + 1000};
    return true;
  }
  if (found != demands_.end()) return true;
  std::size_t owned = 0;
  for (const auto& item : demands_) if (item.first.first == owner) ++owned;
  if (owned >= 32 || demands_.size() >= 128) return false;
  demands_.emplace(identity, Lease{now + 5000, 0});
  return true;
}
void LowLatencyDemands::ForgetOwner(const std::string& owner) {
  for (auto item = demands_.begin(); item != demands_.end();) {
    if (item->first.first == owner) item = demands_.erase(item);
    else ++item;
  }
}
void LowLatencyDemands::Expire(double now) {
  for (auto item = demands_.begin(); item != demands_.end();) {
    if (item->second.expires <= now) item = demands_.erase(item);
    else ++item;
  }
}
bool LowLatencyDemands::WantsPrecision(double now) const {
  for (const auto& item : demands_) if (item.second.precision_until > now) return true;
  return false;
}
int LowLatencyDemands::NextDelay(double now) const {
  double next = now + 5000;
  for (const auto& item : demands_) {
    next = std::min(next, item.second.expires);
    if (item.second.precision_until > now) next = std::min(next, item.second.precision_until);
  }
  return std::max(1, static_cast<int>(std::ceil(next - now)));
}
}  // namespace nexus_web_helper
