#include "common/contract/page_faults.h"

#include <cstring>
#include <limits>

static_assert(sizeof(NexusWebPageFault) == NEXUS_PAGE_FAULT_SIZE);
static_assert(offsetof(NexusWebPageFault, surface) == 40);
static_assert(offsetof(NexusWebPageFault, document) == 104);
static_assert(offsetof(NexusWebPageFault, reason) == 232);
static_assert(offsetof(NexusWebPageFault, surface_sequence) == 488);
static_assert(offsetof(NexusWebPageFault, page_generation) == 496);

namespace {
bool Matches(const NexusWebPageFault& slot, const std::string& surface,
             const std::string& document) {
  return slot.surface_length == surface.size() &&
         slot.document_length == document.size() &&
         std::memcmp(slot.surface, surface.data(), surface.size()) == 0 &&
         std::memcmp(slot.document, document.data(), document.size()) == 0;
}
}

void PageFaultStore::Initialize(void* data, std::uint64_t epoch) {
  slots_ = static_cast<NexusWebPageFault*>(data);
  epoch_ = epoch;
  next_sequence_ = 1;
}

bool PageFaultStore::Reserve(const std::string& surface, const std::string& document,
                            std::uint64_t surface_sequence, std::uint64_t page_generation) {
  if (!slots_ || !epoch_ || surface.empty() || surface.size() > 64 ||
      document.empty() || document.size() > 128 || !surface_sequence || !page_generation) return false;
  NexusWebPageFault* free = nullptr;
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    auto& slot = slots_[i];
    const auto state = nexus_page_fault_state(&slot);
    if (state == NEXUS_PAGE_FAULT_FREE) {
      if (!free) free = &slot;
    } else if (Matches(slot, surface, document)) {
      return state == NEXUS_PAGE_FAULT_RESERVED && slot.surface_sequence == surface_sequence &&
             slot.page_generation == page_generation;
    }
  }
  if (!free) return false;
  nexus_page_fault_publish(free, NEXUS_PAGE_FAULT_WRITING);
  std::memset(reinterpret_cast<std::uint8_t*>(free) + 1, 0, sizeof(*free) - 1);
  free->epoch = epoch_;
  free->surface_sequence = surface_sequence;
  free->page_generation = page_generation;
  free->surface_length = static_cast<std::uint32_t>(surface.size());
  free->document_length = static_cast<std::uint32_t>(document.size());
  std::memcpy(free->surface, surface.data(), surface.size());
  std::memcpy(free->document, document.data(), document.size());
  nexus_page_fault_publish(free, NEXUS_PAGE_FAULT_RESERVED);
  return true;
}

bool PageFaultStore::Bind(const std::string& surface, const std::string& pending,
                         const std::string& document) {
  if (!slots_ || document.empty() || document.size() > 128) return false;
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    auto& slot = slots_[i];
    if (nexus_page_fault_state(&slot) != NEXUS_PAGE_FAULT_RESERVED || !Matches(slot, surface, pending)) continue;
    nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_WRITING);
    slot.document_length = static_cast<std::uint32_t>(document.size());
    std::memset(slot.document, 0, sizeof(slot.document));
    std::memcpy(slot.document, document.data(), document.size());
    nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_RESERVED);
    return true;
  }
  return false;
}

bool PageFaultStore::Terminate(const std::string& surface, const std::string& document,
                               const std::string& reason) {
  if (!slots_ || reason.empty() || reason.size() > 256 ||
      next_sequence_ == std::numeric_limits<std::uint64_t>::max()) return false;
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    auto& slot = slots_[i];
    const auto state = nexus_page_fault_state(&slot);
    if (state == NEXUS_PAGE_FAULT_FREE || !Matches(slot, surface, document)) continue;
    if (state == NEXUS_PAGE_FAULT_READY || state == NEXUS_PAGE_FAULT_READING) return true;
    if (state != NEXUS_PAGE_FAULT_RESERVED) return false;
    nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_WRITING);
    slot.sequence = next_sequence_++;
    slot.reason_length = static_cast<std::uint32_t>(reason.size());
    std::memcpy(slot.reason, reason.data(), reason.size());
    nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_READY);
    return true;
  }
  return false;
}

void PageFaultStore::Release(const std::string& surface, const std::string& document) {
  if (!slots_) return;
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    auto& slot = slots_[i];
    if (nexus_page_fault_state(&slot) == NEXUS_PAGE_FAULT_RESERVED &&
        slot.surface_length == surface.size() &&
        std::memcmp(slot.surface, surface.data(), surface.size()) == 0 &&
        (document.empty() || Matches(slot, surface, document))) {
      nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_FREE);
    }
  }
}

bool PageFaultStore::Acknowledge(std::uint64_t epoch, const std::string& surface,
                                 const std::string& document, std::uint64_t sequence) {
  if (!slots_ || epoch != epoch_ || !sequence) return false;
  for (int i = 0; i < NEXUS_PAGE_FAULT_COUNT; ++i) {
    auto& slot = slots_[i];
    if (nexus_page_fault_state(&slot) != NEXUS_PAGE_FAULT_READY ||
        slot.sequence != sequence || !Matches(slot, surface, document)) continue;
    if (!nexus_page_fault_claim(&slot, NEXUS_PAGE_FAULT_WRITING)) return false;
    nexus_page_fault_publish(&slot, NEXUS_PAGE_FAULT_FREE);
    return true;
  }
  return false;
}
