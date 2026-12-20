#include "runtime/event_sink.h"

#include <fstream>
#include <iomanip>
#include <utility>

#include "common/contract/standard_output_encoding.h"
#include "contract/event_protocol.h"
#include "contract/helper_config.h"

EventSink::EventSink(EventSinkConfig config)
    : config_(std::move(config)), upstream_(std::move(config_.upstream)) {}

void EventSink::AppendControlAck(unsigned int sequence,
                                 const std::string& target,
                                 const std::string& kind,
                                 const std::string& code,
                                 const std::string& message) {
  if (sequence == 0 || config_.control_ack_file.empty()) {
    return;
  }
  const std::string safe_target = target.empty() ? "-" : target;
  // Empty messages ride the wire as "-" (the v2 empty-field sentinel); base64
  // of "" would vanish as a trailing field and break round-trip parsing.
  const std::string encoded = message.empty() ? "-" : EncodeBase64String(message);
  std::ofstream out(config_.control_ack_file, std::ios::binary | std::ios::app);
  if (!out) {
    return;
  }
  out << "v2_ack " << sequence << " " << safe_target << " " << kind << " "
      << code << " " << encoded << "\n";
}

bool EventSink::AppendWebUIEvent(const std::string& surface_id,
                                 const std::string& kind,
                                 const std::string& encoded_payload) {
  return upstream_.AppendWebUIEvent(surface_id, kind, encoded_payload);
}

bool EventSink::WriteBridgeEvent(const std::string& surface_id,
                                 const std::string& encoded_payload) {
  return upstream_.AppendBridgeEvent(surface_id, encoded_payload);
}

bool EventSink::AppendTimingEvent(const ProbeSurfaceLaunch& launch,
                                  const std::string& event,
                                  double elapsed_ms,
                                  const std::string& detail_json) {
  if (config_.timing_file.empty() || event.empty() || launch.surface_id.empty()) {
    return false;
  }

  std::ofstream out(config_.timing_file, std::ios::binary | std::ios::app);
  if (!out) {
    return false;
  }
  out << std::fixed << std::setprecision(3);
  out << "{\"browser_state_key\":\"" << JsonEscape(launch.browser_state_key)
      << "\",\"detail\":" << (detail_json.empty() ? "{}" : detail_json)
      << ",\"elapsed_ms\":" << elapsed_ms << ",\"event\":\""
      << JsonEscape(event) << "\",\"helper_key\":\""
      << JsonEscape(config_.helper_key) << "\",\"monotonic_ms\":"
      << SteadyNowMs() << ",\"runtime_id\":\""
      << JsonEscape(config_.runtime_id) << "\",\"session_id\":\""
      << JsonEscape(launch.surface_id) << "\",\"source_kind\":\""
      << SourceKindForSurfaceUrl(launch.url)
      << "\",\"wall_time_ms\":" << WallNowMs() << "}\n";
  out.close();
  if (!out) {
    return false;
  }
  // Success stays silent: timing.jsonl above is the durable record.
  return true;
}
