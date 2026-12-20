#include "runtime/resource_reject_throttle.h"

#include <utility>

#include "common/contract/standard_output_encoding.h"
#include "contract/event_protocol.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {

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
  if (surface_id.empty() || reason.empty()) {
    return;
  }
  const double now_ms = SteadyNowMs();
  const ResourceRejectAction action =
      policy_.Report(surface_id, reason, token_short_digest, now_ms);
  if (action.schedule_flush) {
    post_delayed_flush_(surface_id, reason, action.delay_ms);
  }
  if (action.flush_now) {
    FlushOnUI(surface_id, reason);
  }
}

void ResourceRejectThrottle::FlushOnUI(const std::string& surface_id,
                                       const std::string& reason) {
  CEF_REQUIRE_UI_THREAD();
  if (surface_id.empty() || reason.empty()) {
    return;
  }
  ResourceRejectBatch batch;
  if (!policy_.Flush(surface_id, reason, SteadyNowMs(), &batch)) {
    return;
  }
  const std::string text =
      ResourceRejectJson(reason, batch.count, batch.token_short_digest);
  emit_event_(surface_id, "resource_reject",
              EncodeBase64String(text),
              std::string());
}

void ResourceRejectThrottle::ClearSurface(const std::string& surface_id) {
  if (surface_id.empty()) {
    return;
  }
  policy_.ClearSurface(surface_id);
}

}  // namespace nexus_web_helper
