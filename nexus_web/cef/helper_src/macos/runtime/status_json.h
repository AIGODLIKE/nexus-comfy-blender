#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_STATUS_JSON_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_STATUS_JSON_H_

#include <string>
#include <vector>

#include "contract/helper_config.h"
#include "runtime/upstream_event_sink.h"
#include "surface/macos_frame_transport.h"
#include "surface/surface_client_context.h"

namespace nexus_web_helper {

struct StatusSurfaceSnapshot {
  std::string surface_id;
  std::string browser_state_key;
  int cef_target_fps = 120;
  FrameTransportCounters frame_transport;
  SurfaceWebUICounters webui;
};

std::string BuildStatusJson(const HelperRuntimeConfig& config,
                            const UpstreamCounters& upstream,
                            bool upstream_enabled,
                            const std::vector<StatusSurfaceSnapshot>& surfaces);

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_STATUS_JSON_H_
