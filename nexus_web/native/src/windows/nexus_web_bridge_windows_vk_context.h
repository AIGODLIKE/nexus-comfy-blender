#ifndef NEXUS_WEB_BRIDGE_WINDOWS_VK_CONTEXT_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_VK_CONTEXT_H_

#include "nexus_web_bridge_windows_vk_internal.h"

#include <cstdint>

namespace nexus_web::windows {

struct BorrowedBlenderVkContext {
  VkPhysicalDevice physical_device = VK_NULL_HANDLE;
  VkDevice device = VK_NULL_HANDLE;
  std::uint32_t queue_family = 0u;
  VkQueue queue = VK_NULL_HANDLE;
  std::uint64_t queue_mutex = 0u;
  std::uint64_t backend_identity = 0u;
};

bool GetBorrowedBlenderVkContext(const NexusBlenderGpuSymbols* symbols,
                                 const NexusBlenderGpuOffsets* offsets,
                                 BorrowedBlenderVkContext* context);

bool BorrowedBlenderVkContextMatchesSlot(
    const BorrowedBlenderVkContext& context,
    const NexusWindowsCefGpuSlot* slot);

}  // namespace nexus_web::windows

#endif  // NEXUS_WEB_BRIDGE_WINDOWS_VK_CONTEXT_H_
