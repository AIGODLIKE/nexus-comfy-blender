#include "nexus_web_bridge_windows_vk_external.h"
#include "nexus_web_bridge_windows_vk_state.h"

namespace nexus_web::windows {

bool DxgiFormatToVkFormat(std::uint32_t dxgi_format, VkFormat* vk_format) {
  enum : std::uint32_t {
    kRgba8Unorm = 28,
    kRgba8Srgb = 29,
    kBgra8Unorm = 87,
    kBgra8Srgb = 91,
  };
  if (vk_format == nullptr) {
    return false;
  }
  switch (dxgi_format) {
    case kRgba8Unorm:
      *vk_format = VK_FORMAT_R8G8B8A8_UNORM;
      return true;
    case kRgba8Srgb:
      *vk_format = VK_FORMAT_R8G8B8A8_SRGB;
      return true;
    case kBgra8Unorm:
      *vk_format = VK_FORMAT_B8G8R8A8_UNORM;
      return true;
    case kBgra8Srgb:
      *vk_format = VK_FORMAT_B8G8R8A8_SRGB;
      return true;
    default:
      return false;
  }
}

bool ValidateExternalImageSupport(VkPhysicalDevice physical_device,
                                  const ExternalImageSpec& spec,
                                  char* message,
                                  std::uint32_t message_size) {
  if (physical_device == VK_NULL_HANDLE || !spec.IsValid()) {
    nexus_bridge_copy_message(
        message, message_size,
        "vulkan_capability windows external image spec invalid");
    return false;
  }
  VkPhysicalDeviceProperties adapter{};
  vkGetPhysicalDeviceProperties(physical_device, &adapter);
  VkPhysicalDeviceExternalImageFormatInfo external_query{};
  VkPhysicalDeviceImageFormatInfo2 query{};
  spec.FillQuery(&external_query, &query);
  VkExternalImageFormatProperties external_properties{};
  external_properties.sType =
      VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES;
  VkImageFormatProperties2 properties{};
  properties.sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2;
  properties.pNext = &external_properties;
  const VkResult result = vkGetPhysicalDeviceImageFormatProperties2(
      physical_device, &query, &properties);
  if (result != VK_SUCCESS) {
    nexus_bridge_format_message(
        message, message_size,
        "vulkan_capability windows external image query failed result=%d vendor=0x%x device=0x%x",
        result, adapter.vendorID, adapter.deviceID);
    return false;
  }
  const VkExternalMemoryProperties& memory =
      external_properties.externalMemoryProperties;
  const VkImageFormatProperties& image = properties.imageFormatProperties;
  NexusBridgeVkExternalSupportState support{};
  support.query_succeeded = 1u;
  support.external_memory_features = memory.externalMemoryFeatures;
  support.compatible_handle_types = memory.compatibleHandleTypes;
  support.required_external_memory_feature =
      VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT;
  support.required_handle_type = ExternalImageSpec::HandleType();
  support.max_width = image.maxExtent.width;
  support.max_height = image.maxExtent.height;
  support.requested_width = spec.width();
  support.requested_height = spec.height();
  support.sample_counts = image.sampleCounts;
  support.required_sample_count = VK_SAMPLE_COUNT_1_BIT;
  support.max_depth = image.maxExtent.depth;
  support.max_mip_levels = image.maxMipLevels;
  support.max_array_layers = image.maxArrayLayers;
  if (!nexus_bridge_vk_external_support_allows(&support)) {
    nexus_bridge_format_message(
        message, message_size,
        "vulkan_capability windows D3D11 texture import unsupported vendor=0x%x device=0x%x features=0x%x compatible=0x%x size=%ux%u max=%ux%u samples=0x%x",
        adapter.vendorID, adapter.deviceID, memory.externalMemoryFeatures,
        memory.compatibleHandleTypes, spec.width(), spec.height(),
        image.maxExtent.width, image.maxExtent.height, image.sampleCounts);
    return false;
  }
  return true;
}

}  // namespace nexus_web::windows

extern "C" int nexus_bridge_vk_validate_external_image_support(
    std::uint64_t physical_device,
    std::int32_t format,
    std::uint32_t width,
    std::uint32_t height,
    char* message,
    std::uint32_t message_size) {
  try {
    const nexus_web::windows::ExternalImageSpec spec(
        static_cast<VkFormat>(format), width, height);
    return nexus_web::windows::ValidateExternalImageSupport(
               reinterpret_cast<VkPhysicalDevice>(
                   static_cast<std::uintptr_t>(physical_device)),
               spec, message, message_size)
               ? 1
               : 0;
  } catch (...) {
    nexus_bridge_copy_message(
        message, message_size,
        "vulkan_capability windows external image query failed");
    return 0;
  }
}
