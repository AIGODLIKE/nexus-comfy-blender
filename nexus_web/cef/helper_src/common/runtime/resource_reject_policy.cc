#include "common/runtime/resource_reject_policy.h"

#include <algorithm>

namespace nexus_web_helper {
namespace {

std::string RejectKey(const std::string& surface_id,
                      const std::string& reason) {
  return surface_id + '\0' + reason;
}

}  // namespace

ResourceRejectAction ResourceRejectPolicy::Report(
    const std::string& surface_id,
    const std::string& reason,
    const std::string& token_short_digest,
    double now_ms) {
  ResourceRejectAction action;
  if (surface_id.empty() || reason.empty()) {
    return action;
  }
  const std::string key = RejectKey(surface_id, reason);
  const double last_ms = last_flush_ms_[key];
  counts_[key] += 1;
  if (!token_short_digest.empty()) {
    last_token_[key] = token_short_digest;
  }
  if (last_ms > 0.0 && now_ms - last_ms < 1000.0) {
    if (!flush_scheduled_[key]) {
      flush_scheduled_[key] = true;
      action.schedule_flush = true;
      action.delay_ms =
          std::max(1, static_cast<int>(1000.0 - (now_ms - last_ms)));
    }
    return action;
  }
  action.flush_now = true;
  return action;
}

bool ResourceRejectPolicy::Flush(const std::string& surface_id,
                                 const std::string& reason,
                                 double now_ms,
                                 ResourceRejectBatch* batch) {
  if (surface_id.empty() || reason.empty() || batch == nullptr) {
    return false;
  }
  const std::string key = RejectKey(surface_id, reason);
  const int count = counts_[key];
  if (count <= 0) {
    counts_.erase(key);
    flush_scheduled_.erase(key);
    last_token_.erase(key);
    return false;
  }
  batch->count = count;
  batch->token_short_digest = last_token_[key];
  counts_.erase(key);
  flush_scheduled_.erase(key);
  last_token_.erase(key);
  last_flush_ms_[key] = now_ms;
  return true;
}

void ResourceRejectPolicy::ClearSurface(const std::string& surface_id) {
  if (surface_id.empty()) {
    return;
  }
  const std::string prefix = surface_id + '\0';
  auto clear_surface_keys = [&prefix](auto* values) {
    for (auto item = values->begin(); item != values->end();) {
      if (item->first.compare(0, prefix.size(), prefix) == 0) {
        item = values->erase(item);
      } else {
        ++item;
      }
    }
  };
  clear_surface_keys(&last_flush_ms_);
  clear_surface_keys(&counts_);
  clear_surface_keys(&flush_scheduled_);
  clear_surface_keys(&last_token_);
}

void ResourceRejectPolicy::Clear() {
  last_flush_ms_.clear();
  counts_.clear();
  flush_scheduled_.clear();
  last_token_.clear();
}

}  // namespace nexus_web_helper
