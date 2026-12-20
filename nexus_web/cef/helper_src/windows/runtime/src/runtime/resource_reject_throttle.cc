#include "runtime/resource_reject_throttle.h"

#include <chrono>
#include <utility>

#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

double MonotonicNowMs() {
  return std::chrono::duration<double, std::milli>(
             std::chrono::steady_clock::now().time_since_epoch())
      .count();
}

}  // namespace

ResourceRejectThrottle::ResourceRejectThrottle(
    EmitEvent emit_event,
    PostDelayedFlush post_delayed_flush)
    : emit_event_(std::move(emit_event)),
      post_delayed_flush_(std::move(post_delayed_flush)) {}

void ResourceRejectThrottle::ReportOnUI(
    const std::string& surface_id,
    const std::string& reason,
    const std::string& token_short_digest) {
  CEF_REQUIRE_UI_THREAD();
  if (stopped_ || surface_id.empty() || reason.empty()) {
    return;
  }
  const double now_ms = MonotonicNowMs();
  const ResourceRejectAction action =
      policy_.Report(surface_id, reason, token_short_digest, now_ms);
  if (action.schedule_flush) {
    post_delayed_flush_(surface_id, reason, generation_, action.delay_ms);
  }
  if (action.flush_now) {
    FlushOnUI(surface_id, reason, generation_);
  }
}

void ResourceRejectThrottle::FlushOnUI(const std::string& surface_id,
                                       const std::string& reason,
                                       unsigned int generation) {
  CEF_REQUIRE_UI_THREAD();
  if (generation != generation_ || stopped_ || surface_id.empty() ||
      reason.empty()) {
    return;
  }
  ResourceRejectBatch batch;
  if (!policy_.Flush(surface_id, reason, MonotonicNowMs(), &batch)) {
    return;
  }
  emit_event_(surface_id, "resource_reject",
              EncodeBase64String(ResourceRejectJson(
                  reason, batch.count, batch.token_short_digest)));
}

void ResourceRejectThrottle::ClearSurface(const std::string& surface_id) {
  CEF_REQUIRE_UI_THREAD();
  if (surface_id.empty()) {
    return;
  }
  policy_.ClearSurface(surface_id);
}

void ResourceRejectThrottle::Stop() {
  if (stopped_) {
    return;
  }
  stopped_ = true;
  generation_ += 1;
  policy_.Clear();
}

}  // namespace nexus_web_helper
