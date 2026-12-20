#include "nexus_web_bridge_windows_internal.h"

#include <vulkan/vulkan.h>

#include <mutex>

extern "C" int nexus_bridge_submit_blender_queue(
    uint64_t mutex,
    uint64_t queue,
    const void* submit_info,
    uint64_t fence) {
  if (mutex == 0u || queue == 0u || submit_info == nullptr) {
    return static_cast<int>(VK_ERROR_INITIALIZATION_FAILED);
  }
  try {
    std::lock_guard<std::mutex> lock(
        *reinterpret_cast<std::mutex*>(static_cast<uintptr_t>(mutex)));
    return static_cast<int>(vkQueueSubmit(
        reinterpret_cast<VkQueue>(static_cast<uintptr_t>(queue)),
        1,
        static_cast<const VkSubmitInfo*>(submit_info),
        reinterpret_cast<VkFence>(static_cast<uintptr_t>(fence))));
  } catch (...) {
    return static_cast<int>(VK_ERROR_UNKNOWN);
  }
}
