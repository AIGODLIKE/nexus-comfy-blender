#ifndef CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_EVENT_SINK_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_EVENT_SINK_H_

#include <string>

#include "runtime/upstream_event_sink.h"

struct ProbeSurfaceLaunch;

struct EventSinkConfig {
  std::string runtime_id;
  std::string helper_key;
  std::string control_ack_file;
  std::string timing_file;
  UpstreamEventSinkConfig upstream;
};

class EventSink {
 public:
  explicit EventSink(EventSinkConfig config);

  void AppendControlAck(unsigned int sequence,
                        const std::string& target,
                        const std::string& kind,
                        const std::string& code,
                        const std::string& message);
  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload);
  bool WriteBridgeEvent(const std::string& surface_id,
                        const std::string& encoded_payload);
  bool AppendTimingEvent(const ProbeSurfaceLaunch& launch,
                         const std::string& event,
                         double elapsed_ms,
                         const std::string& detail_json);
  UpstreamEventSink& upstream() { return upstream_; }
  const UpstreamEventSink& upstream() const { return upstream_; }
  bool upstream_enabled() const { return upstream_.enabled(); }
  PageFaultStore& page_faults() { return upstream_.page_faults(); }
  UpstreamCounters upstream_counters() const { return upstream_.counters(); }
  bool last_upstream_append_blocked_by_backpressure() const {
    return upstream_.last_append_blocked_by_backpressure();
  }
  void RecordDroppedLossy() { upstream_.RecordDroppedLossy(); }
  void RecordDroppedLossless() { upstream_.RecordDroppedLossless(); }
  void RecordCoalescedLossy() { upstream_.RecordCoalescedLossy(); }

 private:
  EventSinkConfig config_;
  UpstreamEventSink upstream_;
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_RUNTIME_EVENT_SINK_H_
