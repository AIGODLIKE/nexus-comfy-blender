#include "common/contract/upstream_event_ring.h"

#include <algorithm>
#include <cstring>
#include <limits>

namespace {

constexpr char kMagic[] = {'N', 'X', 'U', 'P'};
constexpr std::uint16_t kVersion = 2;
constexpr std::size_t kFaultAreaSize = NEXUS_PAGE_FAULT_COUNT * NEXUS_PAGE_FAULT_SIZE;
constexpr std::uint32_t kHeaderSize = 128;
constexpr std::uint32_t kSlotHeaderSize = 128;
constexpr std::uint32_t kMaxSurfaceIdBytes = 64;
constexpr std::uint32_t kMaxKindBytes = 32;

constexpr std::size_t kHeaderMagicOffset = 0;
constexpr std::size_t kHeaderVersionOffset = 4;
constexpr std::size_t kHeaderHeaderSizeOffset = 6;
constexpr std::size_t kHeaderSlotCountOffset = 8;
constexpr std::size_t kHeaderPayloadCapacityOffset = 12;
constexpr std::size_t kHeaderSlotStrideOffset = 16;
constexpr std::size_t kHeaderEpochOffset = 24;
constexpr std::size_t kHeaderHeadSequenceOffset = 32;
constexpr std::size_t kHeaderTailSequenceOffset = 40;
constexpr std::size_t kHeaderHighWatermarkOffset = 48;
constexpr std::size_t kHeaderDroppedLossyOffset = 56;
constexpr std::size_t kHeaderDroppedLosslessOffset = 64;
constexpr std::size_t kHeaderOversizedOffset = 72;
constexpr std::size_t kHeaderCoalescedLossyOffset = 80;
constexpr std::size_t kHeaderCorruptedOffset = 88;

constexpr std::size_t kSlotStateOffset = 0;
constexpr std::size_t kSlotChannelOffset = 1;
constexpr std::size_t kSlotKindLenOffset = 2;
constexpr std::size_t kSlotSurfaceLenOffset = 3;
constexpr std::size_t kSlotSequenceOffset = 8;
constexpr std::size_t kSlotPayloadLenOffset = 16;
constexpr std::size_t kSlotSurfaceOffset = 24;
constexpr std::size_t kSlotKindOffset = 88;
constexpr std::size_t kSlotPayloadOffset = 128;

constexpr std::uint8_t kStateEmpty = 0;
constexpr std::uint8_t kStateWriting = 1;
constexpr std::uint8_t kStateReady = 2;
constexpr std::uint8_t kStateConsumed = 3;

constexpr std::uint8_t kChannelWebUI = 1;
constexpr std::uint8_t kChannelBridge = 2;

template <typename T>
T Load(const std::uint8_t* base, std::size_t offset) {
  T value{};
  std::memcpy(&value, base + offset, sizeof(T));
  return value;
}

template <typename T>
void Store(std::uint8_t* base, std::size_t offset, T value) {
  std::memcpy(base + offset, &value, sizeof(T));
}

bool SlotIsFree(std::uint8_t state) {
  return state == kStateEmpty || state == kStateConsumed;
}

}  // namespace

bool UpstreamEventWriter::RequiredSize(std::uint32_t slot_count,
                                       std::uint32_t payload_capacity,
                                       std::size_t* size) {
  if (size == nullptr || slot_count == 0 || payload_capacity == 0 ||
      payload_capacity >
          std::numeric_limits<std::uint32_t>::max() - kSlotHeaderSize) {
    return false;
  }
  const std::uint32_t slot_stride = kSlotHeaderSize + payload_capacity;
  if (slot_count >
      (std::numeric_limits<std::size_t>::max() - kHeaderSize - kFaultAreaSize - 7) / slot_stride) {
    return false;
  }
  const std::size_t ring_size = kHeaderSize + static_cast<std::size_t>(slot_count) * slot_stride;
  *size = ((ring_size + 7) & ~std::size_t(7)) + kFaultAreaSize;
  return true;
}

bool UpstreamEventWriter::Initialize(std::uint8_t* data,
                                     std::size_t size,
                                     std::uint32_t slot_count,
                                     std::uint32_t payload_capacity,
                                     std::uint64_t epoch) {
  Reset();
  std::size_t required_size = 0;
  if (data == nullptr ||
      !RequiredSize(slot_count, payload_capacity, &required_size) ||
      size < required_size) {
    return false;
  }
  const std::uint32_t slot_stride = kSlotHeaderSize + payload_capacity;
  const bool header_ok =
      std::memcmp(data + kHeaderMagicOffset, kMagic, sizeof(kMagic)) == 0 &&
      Load<std::uint16_t>(data, kHeaderVersionOffset) == kVersion &&
      Load<std::uint16_t>(data, kHeaderHeaderSizeOffset) == kHeaderSize &&
      Load<std::uint32_t>(data, kHeaderSlotCountOffset) == slot_count &&
      Load<std::uint32_t>(data, kHeaderPayloadCapacityOffset) ==
          payload_capacity &&
      Load<std::uint32_t>(data, kHeaderSlotStrideOffset) == slot_stride &&
      Load<std::uint64_t>(data, kHeaderEpochOffset) == epoch;
  if (!header_ok) {
    return false;
  }
  data_ = data;
  size_ = required_size;
  slot_count_ = slot_count;
  payload_capacity_ = payload_capacity;
  slot_stride_ = slot_stride;
  page_faults_.Initialize(data_ + required_size - kFaultAreaSize, epoch);
  return true;
}

void UpstreamEventWriter::Reset() {
  page_faults_.Initialize(nullptr, 0);
  data_ = nullptr;
  size_ = 0;
  slot_count_ = 0;
  payload_capacity_ = 0;
  slot_stride_ = 0;
  next_sequence_ = 1;
  last_append_blocked_by_backpressure_ = false;
}

bool UpstreamEventWriter::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& payload,
    PublicationFence publication_fence) {
  return Append(kChannelWebUI, surface_id, kind, payload, publication_fence);
}

bool UpstreamEventWriter::AppendBridgeEvent(
    const std::string& surface_id,
    const std::string& payload,
    PublicationFence publication_fence) {
  return Append(kChannelBridge, surface_id, "ime_viewport_rect", payload,
                publication_fence);
}

bool UpstreamEventWriter::Append(std::uint8_t logical_channel,
                                 const std::string& surface_id,
                                 const std::string& kind,
                                 const std::string& payload,
                                 PublicationFence publication_fence) {
  last_append_blocked_by_backpressure_ = false;
  if (data_ == nullptr || publication_fence == nullptr || surface_id.empty() ||
      kind.empty() || payload.empty()) {
    return false;
  }
  if (surface_id.size() > kMaxSurfaceIdBytes || kind.size() > kMaxKindBytes ||
      payload.size() > payload_capacity_) {
    AddCounter(kHeaderOversizedOffset, 1);
    return false;
  }
  const std::uint64_t sequence = next_sequence_;
  std::uint8_t* slot = data_ + SlotOffset(sequence);
  if (!SlotIsFree(slot[kSlotStateOffset])) {
    last_append_blocked_by_backpressure_ = true;
    const std::uint64_t head = LoadHeaderCounter(kHeaderHeadSequenceOffset);
    const std::uint64_t tail = LoadHeaderCounter(kHeaderTailSequenceOffset);
    const std::uint64_t backlog = head > tail ? head - tail : 0;
    StoreHeaderCounter(kHeaderHighWatermarkOffset,
                       std::max(LoadHeaderCounter(kHeaderHighWatermarkOffset),
                                backlog));
    return false;
  }
  slot[kSlotStateOffset] = kStateWriting;
  publication_fence();
  std::memset(slot + kSlotChannelOffset, 0,
              kSlotHeaderSize - kSlotChannelOffset);
  slot[kSlotChannelOffset] = logical_channel;
  slot[kSlotKindLenOffset] = static_cast<std::uint8_t>(kind.size());
  slot[kSlotSurfaceLenOffset] = static_cast<std::uint8_t>(surface_id.size());
  Store<std::uint64_t>(slot, kSlotSequenceOffset, sequence);
  Store<std::uint32_t>(slot, kSlotPayloadLenOffset,
                       static_cast<std::uint32_t>(payload.size()));
  std::memcpy(slot + kSlotSurfaceOffset, surface_id.data(), surface_id.size());
  std::memcpy(slot + kSlotKindOffset, kind.data(), kind.size());
  std::memcpy(slot + kSlotPayloadOffset, payload.data(), payload.size());
  publication_fence();
  slot[kSlotStateOffset] = kStateReady;
  StoreHeaderCounter(kHeaderHeadSequenceOffset, sequence);
  next_sequence_ = sequence + 1;
  return true;
}

void UpstreamEventWriter::RecordDroppedLossy() {
  AddCounter(kHeaderDroppedLossyOffset, 1);
}


void UpstreamEventWriter::RecordDroppedLossless() {
  AddCounter(kHeaderDroppedLosslessOffset, 1);
}

void UpstreamEventWriter::RecordCoalescedLossy() {
  AddCounter(kHeaderCoalescedLossyOffset, 1);
}

UpstreamCounters UpstreamEventWriter::counters() const {
  return UpstreamCounters{
      LoadHeaderCounter(kHeaderHighWatermarkOffset),
      LoadHeaderCounter(kHeaderDroppedLossyOffset),
      LoadHeaderCounter(kHeaderDroppedLosslessOffset),
      LoadHeaderCounter(kHeaderOversizedOffset),
      LoadHeaderCounter(kHeaderCoalescedLossyOffset),
      LoadHeaderCounter(kHeaderCorruptedOffset),
  };
}

std::size_t UpstreamEventWriter::SlotOffset(std::uint64_t sequence) const {
  return kHeaderSize +
         static_cast<std::size_t>(sequence % slot_count_) * slot_stride_;
}

void UpstreamEventWriter::AddCounter(std::size_t offset,
                                     std::uint64_t amount) {
  StoreHeaderCounter(offset, LoadHeaderCounter(offset) + amount);
}

void UpstreamEventWriter::StoreHeaderCounter(std::size_t offset,
                                             std::uint64_t value) {
  if (data_ != nullptr && offset <= size_ - sizeof(value)) {
    Store<std::uint64_t>(data_, offset, value);
  }
}

std::uint64_t UpstreamEventWriter::LoadHeaderCounter(
    std::size_t offset) const {
  if (data_ == nullptr || offset > size_ - sizeof(std::uint64_t)) {
    return 0;
  }
  return Load<std::uint64_t>(data_, offset);
}
