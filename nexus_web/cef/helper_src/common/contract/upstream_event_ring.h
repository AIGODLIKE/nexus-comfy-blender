#ifndef NEXUS_WEB_HELPER_COMMON_CONTRACT_UPSTREAM_EVENT_RING_H_
#define NEXUS_WEB_HELPER_COMMON_CONTRACT_UPSTREAM_EVENT_RING_H_

#include <cstddef>
#include <cstdint>
#include <string>
#include "common/contract/page_faults.h"

struct UpstreamCounters {
  std::uint64_t high_watermark = 0;
  std::uint64_t dropped_lossy = 0;
  std::uint64_t dropped_lossless = 0;
  std::uint64_t oversized = 0;
  std::uint64_t coalesced_lossy = 0;
  std::uint64_t corrupted = 0;
};

class UpstreamEventWriter {
 public:
  using PublicationFence = void (*)();

  static bool RequiredSize(std::uint32_t slot_count,
                           std::uint32_t payload_capacity,
                           std::size_t* size);

  bool Initialize(std::uint8_t* data,
                  std::size_t size,
                  std::uint32_t slot_count,
                  std::uint32_t payload_capacity,
                  std::uint64_t epoch);
  void Reset();

  bool enabled() const { return data_ != nullptr; }
  std::uint64_t published_sequence() const { return next_sequence_ - 1; }
  bool last_append_blocked_by_backpressure() const {
    return last_append_blocked_by_backpressure_;
  }
  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& payload,
                        PublicationFence publication_fence);
  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& payload,
                         PublicationFence publication_fence);
  void RecordDroppedLossy();
  void RecordDroppedLossless();
  void RecordCoalescedLossy();
  UpstreamCounters counters() const;
  PageFaultStore& page_faults() { return page_faults_; }

 private:
  bool Append(std::uint8_t logical_channel,
              const std::string& surface_id,
              const std::string& kind,
              const std::string& payload,
              PublicationFence publication_fence);
  std::size_t SlotOffset(std::uint64_t sequence) const;
  void AddCounter(std::size_t offset, std::uint64_t amount);
  void StoreHeaderCounter(std::size_t offset, std::uint64_t value);
  std::uint64_t LoadHeaderCounter(std::size_t offset) const;

  std::uint8_t* data_ = nullptr;
  PageFaultStore page_faults_;
  std::size_t size_ = 0;
  std::uint32_t slot_count_ = 0;
  std::uint32_t payload_capacity_ = 0;
  std::uint32_t slot_stride_ = 0;
  std::uint64_t next_sequence_ = 1;
  bool last_append_blocked_by_backpressure_ = false;
};

#endif  // NEXUS_WEB_HELPER_COMMON_CONTRACT_UPSTREAM_EVENT_RING_H_
