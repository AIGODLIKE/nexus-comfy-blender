#include "nexus_web_bridge_windows_vk_internal.h"
#include "nexus_web_bridge_windows_vk_external.h"
#include "nexus_web_bridge_windows_vk_state.h"
#include "nexus_web_bridge_windows_raii.h"

#include <cstdint>
#include <cstring>

namespace {

using nexus_web::windows::UniqueWinHandle;
using nexus_web::windows::ExternalImageSpec;

class ScopedVkImage {
 public:
  explicit ScopedVkImage(VkDevice device) : device_(device) {}
  ~ScopedVkImage() {
    if (image_ != VK_NULL_HANDLE) {
      vkDestroyImage(device_, image_, nullptr);
    }
  }
  ScopedVkImage(const ScopedVkImage&) = delete;
  ScopedVkImage& operator=(const ScopedVkImage&) = delete;
  VkImage* Out() { return &image_; }
  VkImage Get() const { return image_; }
  VkImage Release() {
    const VkImage image = image_;
    image_ = VK_NULL_HANDLE;
    return image;
  }

 private:
  VkDevice device_ = VK_NULL_HANDLE;  // borrowed
  VkImage image_ = VK_NULL_HANDLE;
};

class ScopedVkMemory {
 public:
  explicit ScopedVkMemory(VkDevice device) : device_(device) {}
  ~ScopedVkMemory() {
    if (memory_ != VK_NULL_HANDLE) {
      vkFreeMemory(device_, memory_, nullptr);
    }
  }
  ScopedVkMemory(const ScopedVkMemory&) = delete;
  ScopedVkMemory& operator=(const ScopedVkMemory&) = delete;
  VkDeviceMemory* Out() { return &memory_; }
  VkDeviceMemory Get() const { return memory_; }
  VkDeviceMemory Release() {
    const VkDeviceMemory memory = memory_;
    memory_ = VK_NULL_HANDLE;
    return memory;
  }

 private:
  VkDevice device_ = VK_NULL_HANDLE;  // borrowed
  VkDeviceMemory memory_ = VK_NULL_HANDLE;
};

class ScopedVkCommandPool {
 public:
  explicit ScopedVkCommandPool(VkDevice device) : device_(device) {}
  ~ScopedVkCommandPool() {
    if (pool_ != VK_NULL_HANDLE) {
      vkDestroyCommandPool(device_, pool_, nullptr);
    }
  }
  ScopedVkCommandPool(const ScopedVkCommandPool&) = delete;
  ScopedVkCommandPool& operator=(const ScopedVkCommandPool&) = delete;
  VkCommandPool* Out() { return &pool_; }
  VkCommandPool Get() const { return pool_; }
  VkCommandPool Release() {
    const VkCommandPool pool = pool_;
    pool_ = VK_NULL_HANDLE;
    return pool;
  }

 private:
  VkDevice device_ = VK_NULL_HANDLE;  // borrowed
  VkCommandPool pool_ = VK_NULL_HANDLE;
};

class ScopedVkFence {
 public:
  explicit ScopedVkFence(VkDevice device) : device_(device) {}
  ~ScopedVkFence() {
    if (fence_ != VK_NULL_HANDLE) {
      vkDestroyFence(device_, fence_, nullptr);
    }
  }
  ScopedVkFence(const ScopedVkFence&) = delete;
  ScopedVkFence& operator=(const ScopedVkFence&) = delete;
  VkFence* Out() { return &fence_; }
  VkFence Get() const { return fence_; }
  VkFence Release() {
    const VkFence fence = fence_;
    fence_ = VK_NULL_HANDLE;
    return fence;
  }

 private:
  VkDevice device_ = VK_NULL_HANDLE;  // borrowed
  VkFence fence_ = VK_NULL_HANDLE;
};

class ScopedBlenderTexture {
 public:
  ScopedBlenderTexture(void* texture, NexusGpuTextureFreeFn free_texture)
      : texture_(texture), free_texture_(free_texture) {}
  ~ScopedBlenderTexture() {
    if (texture_ != nullptr) {
      free_texture_(texture_);
    }
  }
  ScopedBlenderTexture(const ScopedBlenderTexture&) = delete;
  ScopedBlenderTexture& operator=(const ScopedBlenderTexture&) = delete;
  void* Get() const { return texture_; }
  void* Release() {
    void* texture = texture_;
    texture_ = nullptr;
    return texture;
  }

 private:
  void* texture_ = nullptr;
  NexusGpuTextureFreeFn free_texture_ = nullptr;  // borrowed
};

bool ChooseMemoryType(std::uint32_t bits,
                      const VkPhysicalDeviceMemoryProperties& properties,
                      std::uint32_t* out_index) {
  if (out_index == nullptr) {
    return false;
  }
  for (std::uint32_t index = 0; index < properties.memoryTypeCount; ++index) {
    if ((bits & (1u << index)) != 0u) {
      *out_index = index;
      return true;
    }
  }
  return false;
}

int ImportExternalImage(VkPhysicalDevice physical_device,
                        VkDevice device,
                        VkFormat format,
                        std::uint32_t width,
                        std::uint32_t height,
                        HANDLE local_handle,
                        NexusWindowsRingImport* out_import,
                        char* message,
                        std::uint32_t message_size,
                        std::int32_t* out_vk_result) {
  /* The C ABI transfers this duplicate on every call, including invalid-input
     and exception paths. Construct its owner before validating anything else. */
  UniqueWinHandle handle(local_handle);
  if (out_vk_result != nullptr) {
    *out_vk_result = static_cast<std::int32_t>(
        VK_ERROR_INITIALIZATION_FAILED);
  }
  ExternalImageSpec spec(format, width, height);
  if (physical_device == VK_NULL_HANDLE || device == VK_NULL_HANDLE ||
      !spec.IsValid() || local_handle == nullptr || out_import == nullptr ||
      out_vk_result == nullptr) {
    return 0;
  }
  out_import->image = 0;
  out_import->memory = 0;
  ScopedVkImage image(device);
  ScopedVkMemory memory(device);

  VkExternalMemoryImageCreateInfo external_info{};
  VkImageCreateInfo image_info{};
  spec.FillCreate(&external_info, &image_info);
  VkResult result = vkCreateImage(device, &image_info, nullptr, image.Out());
  *out_vk_result = static_cast<std::int32_t>(result);
  if (result != VK_SUCCESS || image.Get() == VK_NULL_HANDLE) {
    nexus_bridge_format_message(
        message, message_size,
        "windows CEF GPU import vkCreateImage failed result=%d", result);
    return 0;
  }

  VkMemoryRequirements requirements{};
  vkGetImageMemoryRequirements(device, image.Get(), &requirements);
  std::uint32_t memory_bits = requirements.memoryTypeBits;
  const auto get_handle_properties =
      reinterpret_cast<PFN_vkGetMemoryWin32HandlePropertiesKHR>(
          vkGetDeviceProcAddr(device, "vkGetMemoryWin32HandlePropertiesKHR"));
  if (get_handle_properties == nullptr) {
    *out_vk_result = static_cast<std::int32_t>(
        VK_ERROR_EXTENSION_NOT_PRESENT);
    nexus_bridge_copy_message(
        message, message_size,
        "handle_properties windows vkGetMemoryWin32HandlePropertiesKHR unavailable");
    return 0;
  }
  VkMemoryWin32HandlePropertiesKHR handle_properties{};
  handle_properties.sType =
      VK_STRUCTURE_TYPE_MEMORY_WIN32_HANDLE_PROPERTIES_KHR;
  result = get_handle_properties(
      device, ExternalImageSpec::HandleType(), handle.Get(),
      &handle_properties);
  *out_vk_result = static_cast<std::int32_t>(result);
  NexusBridgeVkMemorySupportState memory_support{};
  memory_support.entry_available = 1u;
  memory_support.query_succeeded = result == VK_SUCCESS ? 1u : 0u;
  memory_support.image_memory_types = requirements.memoryTypeBits;
  memory_support.handle_memory_types = handle_properties.memoryTypeBits;
  if (!nexus_bridge_vk_memory_support_allows(&memory_support)) {
    if (result != VK_SUCCESS || handle_properties.memoryTypeBits == 0u) {
      nexus_bridge_format_message(
          message, message_size,
          "handle_properties windows external handle memory query failed result=%d bits=0x%x",
          result, handle_properties.memoryTypeBits);
    }
    else {
      nexus_bridge_format_message(
          message, message_size,
          "handle_properties windows image/handle memory type intersection empty image=0x%x handle=0x%x",
          requirements.memoryTypeBits, handle_properties.memoryTypeBits);
    }
    return 0;
  }
  memory_bits = nexus_bridge_vk_intersect_memory_types(
      memory_bits, handle_properties.memoryTypeBits);
  VkPhysicalDeviceMemoryProperties memory_properties{};
  vkGetPhysicalDeviceMemoryProperties(physical_device, &memory_properties);
  std::uint32_t memory_index = 0;
  if (!ChooseMemoryType(memory_bits, memory_properties, &memory_index)) {
    nexus_bridge_format_message(
        message, message_size,
        "windows CEF GPU import memory type unavailable bits=0x%x",
        memory_bits);
    return 0;
  }

  VkMemoryDedicatedAllocateInfo dedicated_info{};
  dedicated_info.sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO;
  dedicated_info.image = image.Get();
  VkImportMemoryWin32HandleInfoKHR import_info{};
  import_info.sType =
      VK_STRUCTURE_TYPE_IMPORT_MEMORY_WIN32_HANDLE_INFO_KHR;
  import_info.pNext = &dedicated_info;
  import_info.handleType =
      ExternalImageSpec::HandleType();
  import_info.handle = handle.Get();
  VkMemoryAllocateInfo allocate_info{};
  allocate_info.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO;
  allocate_info.pNext = &import_info;
  allocate_info.allocationSize = requirements.size;
  allocate_info.memoryTypeIndex = memory_index;
  result = vkAllocateMemory(device, &allocate_info, nullptr, memory.Out());
  *out_vk_result = static_cast<std::int32_t>(result);
  if (result != VK_SUCCESS || memory.Get() == VK_NULL_HANDLE) {
    nexus_bridge_format_message(
        message, message_size,
        "handle_import windows CEF GPU vkAllocateMemory failed result=%d",
        result);
    return 0;
  }
  result = vkBindImageMemory(device, image.Get(), memory.Get(), 0);
  *out_vk_result = static_cast<std::int32_t>(result);
  if (result != VK_SUCCESS) {
    nexus_bridge_format_message(
        message, message_size,
        "windows CEF GPU import vkBindImageMemory failed result=%d", result);
    return 0;
  }
  out_import->image =
      static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(image.Release()));
  out_import->memory =
      static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(memory.Release()));
  return 1;
}

VkResult CreateCopyWork(VkDevice device,
                        std::uint32_t queue_family,
                        NexusWindowsVkCopyWork* out_work) {
  if (device == VK_NULL_HANDLE || out_work == nullptr) {
    return VK_ERROR_INITIALIZATION_FAILED;
  }
  std::memset(out_work, 0, sizeof(*out_work));
  ScopedVkCommandPool command_pool(device);
  ScopedVkFence fence(device);

  VkCommandPoolCreateInfo pool_info{};
  pool_info.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO;
  pool_info.flags = VK_COMMAND_POOL_CREATE_TRANSIENT_BIT;
  pool_info.queueFamilyIndex = queue_family;
  VkResult result =
      vkCreateCommandPool(device, &pool_info, nullptr, command_pool.Out());
  if (result != VK_SUCCESS || command_pool.Get() == VK_NULL_HANDLE) {
    return result != VK_SUCCESS ? result : VK_ERROR_INITIALIZATION_FAILED;
  }
  VkCommandBuffer command_buffer = VK_NULL_HANDLE;
  VkCommandBufferAllocateInfo allocate_info{};
  allocate_info.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO;
  allocate_info.commandPool = command_pool.Get();
  allocate_info.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
  allocate_info.commandBufferCount = 1;
  result = vkAllocateCommandBuffers(device, &allocate_info, &command_buffer);
  if (result != VK_SUCCESS || command_buffer == VK_NULL_HANDLE) {
    return result != VK_SUCCESS ? result : VK_ERROR_INITIALIZATION_FAILED;
  }
  VkFenceCreateInfo fence_info{};
  fence_info.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO;
  result = vkCreateFence(device, &fence_info, nullptr, fence.Out());
  if (result != VK_SUCCESS || fence.Get() == VK_NULL_HANDLE) {
    return result != VK_SUCCESS ? result : VK_ERROR_INITIALIZATION_FAILED;
  }
  out_work->command_pool = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(command_pool.Release()));
  out_work->command_buffer = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(command_buffer));
  out_work->fence = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(fence.Release()));
  return VK_SUCCESS;
}

int BuildAndCommitCandidateTexture(
    const NexusBlenderGpuSymbols* symbols,
    const NexusBlenderGpuOffsets* offsets,
    const NexusBlenderGpuConstants* constants,
    NexusWindowsCefGpuSlot* slot,
    std::uint64_t texture_generation,
    std::uint32_t width,
    std::uint32_t height,
    NexusBridgeVkCandidateCopyFn copy_fn,
    void* copy_context,
    char* message,
    std::uint32_t message_size) {
  if (symbols == nullptr || offsets == nullptr || constants == nullptr ||
      slot == nullptr || width == 0u || height == 0u || copy_fn == nullptr ||
      symbols->texture_create_2d == nullptr ||
      symbols->texture_filter_mode == nullptr || symbols->texture_free == nullptr) {
    return 0;
  }
  ScopedBlenderTexture candidate(
      symbols->texture_create_2d(
          "nexus_windows_cef_gpu_import", static_cast<int>(width),
          static_cast<int>(height), 1,
          constants->texture_format_unorm_8_8_8_8,
          constants->gpu_texture_usage_general, nullptr),
      symbols->texture_free);
  if (candidate.Get() == nullptr) {
    nexus_bridge_copy_message(
        message, message_size, "windows CEF GPU import texture alloc failed");
    return 0;
  }
  void* target_image_pointer = nullptr;
  std::memcpy(
      &target_image_pointer,
      static_cast<const std::uint8_t*>(candidate.Get()) +
          offsets->vk_texture_image,
      sizeof(target_image_pointer));
  if (target_image_pointer == nullptr) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows Blender Vulkan texture image unavailable");
    return 0;
  }
  const std::uint32_t blender_format = *(
      static_cast<const std::uint8_t*>(candidate.Get()) +
      offsets->vk_texture_device_format);
  if (static_cast<int>(blender_format) !=
      constants->texture_format_unorm_8_8_8_8) {
    nexus_bridge_format_message(
        message, message_size,
        "windows Blender Vulkan texture format unsupported blender_format=%u const_rgba8=%d",
        blender_format, constants->texture_format_unorm_8_8_8_8);
    return 0;
  }
  if (!copy_fn(
          copy_context,
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              target_image_pointer)),
          static_cast<int>(VK_FORMAT_R8G8B8A8_UNORM))) {
    nexus_bridge_copy_message(
        message, message_size,
        "vulkan_sync windows CEF GPU copy into candidate texture failed");
    return 0;
  }
  symbols->texture_filter_mode(candidate.Get(), 0);
  void* const old_texture = slot->texture;
  slot->texture = candidate.Release();
  slot->texture_generation = texture_generation;
  if (old_texture != nullptr) {
    symbols->texture_free(old_texture);
  }
  return 1;
}

int PrepareDeviceTransition(
    NexusWindowsCefGpuSlot* slot,
    std::uint64_t new_physical_device,
    std::uint64_t new_device,
    std::uint32_t new_queue_family,
    std::uint64_t new_queue,
    std::uint64_t new_queue_mutex,
    std::uint64_t new_backend_identity,
    char* message,
    std::uint32_t message_size) {
  if (slot == nullptr || new_physical_device == 0u || new_device == 0u ||
      new_queue == 0u || new_queue_mutex == 0u || new_backend_identity == 0u) {
    return 0;
  }
  if (slot->vk_device == 0u) {
    slot->vk_physical_device = new_physical_device;
    slot->vk_device = new_device;
    slot->vk_context_queue_family = new_queue_family;
    slot->vk_context_queue = new_queue;
    slot->vk_context_queue_mutex = new_queue_mutex;
    slot->vk_backend_identity = new_backend_identity;
    return 1;
  }
  if (slot->vk_physical_device == new_physical_device &&
      slot->vk_device == new_device &&
      slot->vk_context_queue_family == new_queue_family &&
      slot->vk_context_queue == new_queue &&
      slot->vk_context_queue_mutex == new_queue_mutex &&
      slot->vk_backend_identity == new_backend_identity) {
    return 1;
  }

  /* VkDevice is borrowed from Blender. A changed numeric handle does not prove
     the old parent is still alive (and may even be a reused handle value), so
     destroying its children here would be undefined. Fail closed and require a
     Blender/session rebuild with an ordered teardown hook before claiming
     logical-device recreation support. */
  slot->vk_device_lifetime_unknown = 1u;
  nexus_bridge_format_message(
      message, message_size,
      "device_lifetime_unknown windows CEF GPU context changed physical=%u logical=%u queue_family=%u queue=%u queue_mutex=%u backend=%u",
      slot->vk_physical_device != new_physical_device ? 1u : 0u,
      slot->vk_device != new_device ? 1u : 0u,
      slot->vk_context_queue_family != new_queue_family ? 1u : 0u,
      slot->vk_context_queue != new_queue ? 1u : 0u,
      slot->vk_context_queue_mutex != new_queue_mutex ? 1u : 0u,
      slot->vk_backend_identity != new_backend_identity ? 1u : 0u);
  return 0;
}

}  // namespace

extern "C" int nexus_bridge_vk_import_external_image(
    uint64_t physical_device,
    uint64_t device,
    int format,
    uint32_t width,
    uint32_t height,
    HANDLE local_handle,
    NexusWindowsRingImport* out_import,
    char* message,
    uint32_t message_size,
    int32_t* out_vk_result) {
  try {
    return ImportExternalImage(
        reinterpret_cast<VkPhysicalDevice>(
            static_cast<std::uintptr_t>(physical_device)),
        reinterpret_cast<VkDevice>(static_cast<std::uintptr_t>(device)),
        static_cast<VkFormat>(format), width, height, local_handle, out_import,
        message, message_size, out_vk_result);
  } catch (...) {
    if (out_import != nullptr) {
      out_import->image = 0;
      out_import->memory = 0;
    }
    if (out_vk_result != nullptr) {
      *out_vk_result = static_cast<int32_t>(VK_ERROR_UNKNOWN);
    }
    return 0;
  }
}

extern "C" int32_t nexus_bridge_vk_create_copy_work(
    uint64_t device,
    uint32_t queue_family,
    NexusWindowsVkCopyWork* out_work) {
  try {
    return static_cast<int32_t>(CreateCopyWork(
        reinterpret_cast<VkDevice>(static_cast<std::uintptr_t>(device)),
        queue_family, out_work));
  } catch (...) {
    if (out_work != nullptr) {
      std::memset(out_work, 0, sizeof(*out_work));
    }
    return static_cast<int32_t>(VK_ERROR_UNKNOWN);
  }
}

extern "C" void nexus_bridge_vk_destroy_copy_work(
    uint64_t device,
    NexusWindowsVkCopyWork* work) {
  try {
    const VkDevice vk_device =
        reinterpret_cast<VkDevice>(static_cast<std::uintptr_t>(device));
    if (vk_device != VK_NULL_HANDLE && work != nullptr) {
      if (work->fence != 0u) {
        vkDestroyFence(
            vk_device,
            reinterpret_cast<VkFence>(
                static_cast<std::uintptr_t>(work->fence)),
            nullptr);
      }
      if (work->command_pool != 0u) {
        vkDestroyCommandPool(
            vk_device,
            reinterpret_cast<VkCommandPool>(
                static_cast<std::uintptr_t>(work->command_pool)),
            nullptr);
      }
      std::memset(work, 0, sizeof(*work));
    }
  } catch (...) {
    /* C ABI firewall: destruction cannot report through this no-throw hook. */
  }
}

extern "C" int nexus_bridge_vk_build_and_commit_candidate_texture(
    const NexusBlenderGpuSymbols* symbols,
    const NexusBlenderGpuOffsets* offsets,
    const NexusBlenderGpuConstants* constants,
    NexusWindowsCefGpuSlot* slot,
    uint64_t texture_generation,
    uint32_t width,
    uint32_t height,
    NexusBridgeVkCandidateCopyFn copy_fn,
    void* copy_context,
    char* message,
    uint32_t message_size) {
  try {
    return BuildAndCommitCandidateTexture(
        symbols, offsets, constants, slot, texture_generation, width, height,
        copy_fn, copy_context, message, message_size);
  } catch (...) {
    return 0;
  }
}

extern "C" int nexus_bridge_vk_prepare_device_transition(
    NexusWindowsCefGpuSlot* slot,
    uint64_t new_physical_device,
    uint64_t new_device,
    uint32_t new_queue_family,
    uint64_t new_queue,
    uint64_t new_queue_mutex,
    uint64_t new_backend_identity,
    char* message,
    uint32_t message_size) {
  try {
    return PrepareDeviceTransition(
        slot, new_physical_device, new_device,
        new_queue_family, new_queue, new_queue_mutex, new_backend_identity,
        message, message_size);
  } catch (...) {
    return 0;
  }
}
