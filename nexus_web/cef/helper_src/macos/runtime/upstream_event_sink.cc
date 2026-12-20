#include "runtime/upstream_event_sink.h"

#include <sys/mman.h>
#include <sys/stat.h>

#include <algorithm>
#include <atomic>
#include "common/surface/webui_upstream.h"
#include <cstdint>
#include <utility>

namespace {

void PublicationFence() {
  std::atomic_thread_fence(std::memory_order_release);
}

}  // namespace

UpstreamEventSink::UpstreamEventSink(UpstreamEventSinkConfig config)
    : surface_identity_(std::move(config.surface_identity)) {
  std::size_t required_size = 0;
  if (!config.fd.IsValid() ||
      !UpstreamEventWriter::RequiredSize(
          config.slot_count, config.payload_capacity, &required_size)) {
    return;
  }
  struct stat file_status = {};
  if (fstat(config.fd.get(), &file_status) != 0 || file_status.st_size < 0 ||
      static_cast<std::uintmax_t>(file_status.st_size) < required_size) {
    return;
  }
  void* mapped = mmap(nullptr, required_size, PROT_READ | PROT_WRITE,
                      MAP_SHARED, config.fd.get(), 0);
  if (mapped == MAP_FAILED) {
    return;
  }
  nexus_web_helper::ScopedMmapRegion candidate_mapping(mapped, required_size);
  if (!writer_.Initialize(static_cast<std::uint8_t*>(mapped), required_size,
                          config.slot_count, config.payload_capacity,
                          config.epoch)) {
    return;
  }
  mapping_ = std::move(candidate_mapping);
}

bool UpstreamEventSink::AppendWebUIEvent(const std::string& surface_id,
                                         const std::string& kind,
                                         const std::string& payload) {
  if (!NativeAvailable(surface_id, payload.size()) || !writer_.AppendWebUIEvent(surface_id, kind, payload, &PublicationFence)) return false;
  RecordNative(surface_id, payload.size());
  return true;
}

bool UpstreamEventSink::AppendBridgeEvent(const std::string& surface_id,
                                          const std::string& payload) {
  if (!NativeAvailable(surface_id, payload.size()) || !writer_.AppendBridgeEvent(surface_id, payload, &PublicationFence)) return false;
  RecordNative(surface_id, payload.size());
  return true;
}

bool UpstreamEventSink::NativeAvailable(const std::string& surface, std::size_t bytes) {
  std::size_t count=0;
  std::size_t page_bytes=bytes, total_bytes=bytes;
  for(const auto& flight:native_flights_) {
    total_bytes+=flight.bytes;
    if(flight.page.surface==surface) {
      ++count;
      page_bytes+=flight.bytes;
    }
  }
  quota_blocked_ = native_flights_.size() >= 32 || count >= 4 || page_bytes>256*1024 || total_bytes>2*1024*1024;
  return !quota_blocked_;
}
std::uint64_t UpstreamEventSink::AppendDeliveryProgress(const nexus_web_helper::RingPageIdentity& page, const std::string& payload) {
  if (!NativeAvailable(page.surface, payload.size()) ||
      !writer_.AppendWebUIEvent(page.surface, "page_data_progress", payload, &PublicationFence)) return 0;
  const auto sequence = writer_.published_sequence();
  native_flights_.push_back({sequence, page, nexus_web_helper::UpstreamNow(), payload.size()});
  return sequence;
}
void UpstreamEventSink::RecordNative(const std::string& surface, std::size_t bytes) {
  const auto now=nexus_web_helper::UpstreamNow();
  auto page=surface_identity_?surface_identity_(surface):nexus_web_helper::RingPageIdentity{surface,{}};
  page.native_event=true;
  native_flights_.push_back({writer_.published_sequence(),page,now,bytes});
}
nexus_web_helper::RingPageIdentity UpstreamEventSink::Consume(std::uint64_t sequence, bool native) {
  if (!native) return page_credits_.Consume(sequence);
  const auto found=std::find_if(native_flights_.begin(),native_flights_.end(),
      [sequence](const NativeFlight& f){return f.sequence==sequence;});
  if(found==native_flights_.end()) return {};
  const auto page=found->page;
  native_flights_.erase(found);
  return page;
}
std::vector<nexus_web_helper::RingPageIdentity> UpstreamEventSink::Expired(std::int64_t now) const {
  auto pages=page_credits_.Expired(now);
  for(const auto& flight:native_flights_) if(now-flight.at>=5000) pages.push_back(flight.page);
  return pages;
}

bool UpstreamEventSink::AppendPageEvent(const std::string& surface, const std::string& token,
    const std::string& kind, const std::string& payload, std::int64_t now, bool finish) {
  quota_blocked_ = !page_credits_.Available(token, finish);
  if (quota_blocked_ || !writer_.AppendWebUIEvent(surface, kind, payload, &PublicationFence)) return false;
  page_credits_.Submit(token, writer_.published_sequence(), now);
  return true;
}

void UpstreamEventSink::RecordDroppedLossy() {
  writer_.RecordDroppedLossy();
}

void UpstreamEventSink::RecordDroppedLossless() {
  writer_.RecordDroppedLossless();
}

void UpstreamEventSink::RecordCoalescedLossy() {
  writer_.RecordCoalescedLossy();
}

UpstreamCounters UpstreamEventSink::counters() const {
  return writer_.counters();
}
