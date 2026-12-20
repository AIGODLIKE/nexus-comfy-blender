#ifndef NEXUS_WEB_UI_RUNTIME_UPSTREAM_EVENT_SINK_H_
#define NEXUS_WEB_UI_RUNTIME_UPSTREAM_EVENT_SINK_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <cstdint>
#include <string>
#include <functional>

#include "common/contract/upstream_event_ring.h"
#include "common/runtime/page_ring_credits.h"
#include "win/scoped_resources.h"

struct UpstreamEventSinkConfig {
  std::uintptr_t mapping_handle = 0;
  std::uint32_t slot_count = 0;
  std::uint32_t payload_capacity = 0;
  std::uint64_t epoch = 0;
  std::function<nexus_web_helper::RingPageIdentity(const std::string&)> surface_identity;
};

class UpstreamEventSink {
 public:
  explicit UpstreamEventSink(const UpstreamEventSinkConfig& config);
  ~UpstreamEventSink();

  bool enabled() const { return writer_.enabled(); }
  PageFaultStore& page_faults() { return writer_.page_faults(); }
  bool last_append_blocked_by_backpressure() const {
    return quota_blocked_ || writer_.last_append_blocked_by_backpressure();
  }
  nexus_web_helper::PageRingCredits& page_credits() { return page_credits_; }
  const nexus_web_helper::PageRingCredits& page_credits() const { return page_credits_; }
  nexus_web_helper::RingPageIdentity Consume(std::uint64_t sequence, bool native);
  std::vector<nexus_web_helper::RingPageIdentity> Expired(std::int64_t now) const;
  bool AppendPageEvent(const std::string& surface, const std::string& token,
                       const std::string& kind, const std::string& payload, std::int64_t now, bool finish);
  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& payload);
  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& payload);
  std::uint64_t AppendDeliveryProgress(const nexus_web_helper::RingPageIdentity& page, const std::string& payload);
  void RecordDroppedLossy();
  void RecordDroppedLossless();
  void RecordCoalescedLossy();
  UpstreamCounters counters() const;

 private:
  bool NativeAvailable(const std::string& surface, std::size_t bytes);
  void RecordNative(const std::string& surface, std::size_t bytes);
  nexus_web_helper::ScopedMappedView mapped_view_;
  UpstreamEventWriter writer_;
  nexus_web_helper::PageRingCredits page_credits_;
  struct NativeFlight { std::uint64_t sequence; nexus_web_helper::RingPageIdentity page; std::int64_t at; std::size_t bytes; };
  std::deque<NativeFlight> native_flights_;
  bool quota_blocked_ = false;
  std::function<nexus_web_helper::RingPageIdentity(const std::string&)> surface_identity_;
};

#endif  // NEXUS_WEB_UI_RUNTIME_UPSTREAM_EVENT_SINK_H_
