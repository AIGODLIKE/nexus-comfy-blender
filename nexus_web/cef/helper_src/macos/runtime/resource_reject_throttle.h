#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_RESOURCE_REJECT_THROTTLE_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_RESOURCE_REJECT_THROTTLE_H_

#include <functional>
#include <string>

#include "common/runtime/resource_reject_policy.h"

namespace nexus_web_helper {

class ResourceRejectThrottle {
 public:
  using EmitEvent = std::function<bool(const std::string& surface_id,
                                       const std::string& kind,
                                       const std::string& encoded_payload,
                                       const std::string& coalesce_key)>;
  using PostDelayedFlush = std::function<void(const std::string& surface_id,
                                              const std::string& reason,
                                              int delay_ms)>;

  ResourceRejectThrottle(EmitEvent emit_event,
                         PostDelayedFlush post_delayed_flush);

  void ReportOnUI(const std::string& surface_id,
                  const std::string& reason,
                  const std::string& token_short_digest);
  void FlushOnUI(const std::string& surface_id, const std::string& reason);
  void ClearSurface(const std::string& surface_id);

 private:
  EmitEvent emit_event_;
  PostDelayedFlush post_delayed_flush_;
  ResourceRejectPolicy policy_;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_RESOURCE_REJECT_THROTTLE_H_
