#include "runtime/status_json.h"

#include "runtime/helper_runtime.h"
#include "surface/cef_surface_client.h"

#include <unistd.h>

#include <cstdint>
#include <map>
#include <sstream>

namespace nexus_web_helper {
namespace {

std::string StatusJsonEscape(const std::string& value) {
  std::ostringstream out;
  for (const char ch : value) {
    switch (ch) {
      case '\\':
        out << "\\\\";
        break;
      case '"':
        out << "\\\"";
        break;
      case '\n':
        out << "\\n";
        break;
      case '\r':
        out << "\\r";
        break;
      case '\t':
        out << "\\t";
        break;
      default:
        out << (static_cast<unsigned char>(ch) < 0x20 ? ' ' : ch);
        break;
    }
  }
  return out.str();
}

}  // namespace

std::string BuildStatusJson(
    const HelperRuntimeConfig& config,
    const UpstreamCounters& upstream,
    bool upstream_enabled,
    const std::vector<StatusSurfaceSnapshot>& surfaces) {
  std::ostringstream out;
  out << "{";
  out << "\"pid\":" << getpid();
  out << ",\"host_pid\":" << config.host_pid;
  out << ",\"runtime_id\":\"" << StatusJsonEscape(config.runtime_id) << "\"";
  out << ",\"helper_key\":\"" << StatusJsonEscape(config.helper_key) << "\"";
  out << ",\"protocol\":" << config.helper_protocol;
  out << ",\"binary_protocol\":" << nexus_web_helper::kNexusWebUIBinaryProtocol;
  out << ",\"root_cache_path\":\"" << StatusJsonEscape(config.cef_root_dir)
      << "\"";
  out << ",\"upstream_enabled\":" << (upstream_enabled ? "true" : "false");
  out << ",\"upstream_high_watermark\":" << upstream.high_watermark;
  out << ",\"upstream_dropped_lossy\":" << upstream.dropped_lossy;
  out << ",\"upstream_dropped_lossless\":" << upstream.dropped_lossless;
  out << ",\"upstream_oversized\":" << upstream.oversized;
  out << ",\"upstream_coalesced_lossy\":" << upstream.coalesced_lossy;
  out << ",\"upstream_corrupted\":" << upstream.corrupted;
  out << ",\"surface_count\":" << surfaces.size();
  out << ",\"surface_ids\":[";
  bool first = true;
  for (const StatusSurfaceSnapshot& item : surfaces) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << "\"" << StatusJsonEscape(item.surface_id) << "\"";
  }
  out << "]";
  out << ",\"browser_state_keys\":[";
  first = true;
  for (const StatusSurfaceSnapshot& item : surfaces) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << "\"" << StatusJsonEscape(item.browser_state_key) << "\"";
  }
  out << "]";
  out << ",\"surface_frame_rates\":[";
  first = true;
  for (const StatusSurfaceSnapshot& item : surfaces) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << item.cef_target_fps;
  }
  out << "]";
  uint64_t frame_delivered = 0;
  uint64_t frame_replaced_pending = 0;
  uint64_t frame_send_timeouts = 0;
  uint64_t frame_route_failures = 0;
  uint64_t frame_retries = 0;
  for (const StatusSurfaceSnapshot& item : surfaces) {
    frame_delivered += item.frame_transport.delivered;
    frame_replaced_pending += item.frame_transport.replaced_pending;
    frame_send_timeouts += item.frame_transport.send_timeouts;
    frame_route_failures += item.frame_transport.route_failures;
    frame_retries += item.frame_transport.retries;
  }
  out << ",\"frame_delivered\":" << frame_delivered;
  out << ",\"frame_replaced_pending\":" << frame_replaced_pending;
  out << ",\"frame_send_timeouts\":" << frame_send_timeouts;
  out << ",\"frame_route_failures\":" << frame_route_failures;
  out << ",\"frame_retries\":" << frame_retries;
  std::string last_force_close_reason;
  std::map<std::string, std::uint64_t> force_close_reasons;
  for (const StatusSurfaceSnapshot& item : surfaces) {
    if (!item.webui.last_force_close_reason.empty()) {
      last_force_close_reason = item.webui.last_force_close_reason;
    }
    for (const auto& reason : item.webui.force_close_reasons) {
      force_close_reasons[reason.first] += reason.second;
    }
  }
  std::uint64_t force_close_total = 0;
  for (const auto& reason : force_close_reasons) {
    force_close_total += reason.second;
  }
  out << ",\"force_close_total\":" << force_close_total;
  out << ",\"force_close_last_reason\":\""
      << StatusJsonEscape(last_force_close_reason) << "\"";
  out << ",\"force_close_reasons\":{";
  bool first_reason = true;
  for (const auto& reason : force_close_reasons) {
    if (!first_reason) {
      out << ",";
    }
    first_reason = false;
    out << "\"" << StatusJsonEscape(reason.first) << "\":" << reason.second;
  }
  out << "}";
  out << ",\"healthy\":true}";
  return out.str();
}

}  // namespace nexus_web_helper

std::string HelperRuntime::StatusJson() const {
  std::vector<nexus_web_helper::StatusSurfaceSnapshot> surfaces;
  surfaces.reserve(surfaces_.size());
  for (const auto& item : surfaces_) {
    surfaces.push_back(nexus_web_helper::StatusSurfaceSnapshot{
        item.first,
        item.second.launch.browser_state_key,
        item.second.launch.cef_target_fps,
        item.second.handler ? item.second.handler->frame_transport_counters()
                            : FrameTransportCounters{},
        item.second.handler ? item.second.handler->webui_counters()
                            : SurfaceWebUICounters{},
    });
  }
  auto json = nexus_web_helper::BuildStatusJson(
      config_, event_sink_.upstream_counters(), event_sink_.upstream_enabled(), surfaces);
  json.pop_back();
  json += ",\"upstream_charged\":" + std::to_string(page_upstreams_->queue().charged_items());
  json += ",\"upstream_queued\":" + std::to_string(page_upstreams_->queue().queued_items());
  json += ",\"upstream_inbox\":" + std::to_string(page_upstreams_->queue().inbox_items());
  json += ",\"upstream_ring_charged\":" + std::to_string(event_sink_.upstream().page_credits().charged());
  json += ",\"upstream_ring_outstanding\":" + std::to_string(event_sink_.upstream().page_credits().outstanding());
  json += ",\"downstream_charged\":" + std::to_string(page_downstreams_->charged());
  return json + "}";
}
