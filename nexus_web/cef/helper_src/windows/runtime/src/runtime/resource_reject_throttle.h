#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_RESOURCE_REJECT_THROTTLE_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_RESOURCE_REJECT_THROTTLE_H_

#include <functional>
#include <string>

#include "common/runtime/resource_reject_policy.h"

namespace nexus_web_helper {

class ResourceRejectThrottle {
 public:
  using EmitEvent = std::function<bool(const std::string& surface_id,
                                       const std::string& kind,
                                       const std::string& encoded_payload)>;
  using PostDelayedFlush = std::function<void(const std::string& surface_id,
                                              const std::string& reason,
                                              unsigned int generation,
                                              int delay_ms)>;

  ResourceRejectThrottle(EmitEvent emit_event,
                         PostDelayedFlush post_delayed_flush);

  void ReportOnUI(const std::string& surface_id,
                  const std::string& reason,
                  const std::string& token_short_digest);
  void FlushOnUI(const std::string& surface_id,
                 const std::string& reason,
                 unsigned int generation);
  void ClearSurface(const std::string& surface_id);
  void Stop();

 private:
  EmitEvent emit_event_;
  PostDelayedFlush post_delayed_flush_;
  ResourceRejectPolicy policy_;
  bool stopped_ = false;
  unsigned int generation_ = 0;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_RESOURCE_REJECT_THROTTLE_H_
