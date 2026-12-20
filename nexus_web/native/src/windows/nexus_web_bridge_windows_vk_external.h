#ifndef NEXUS_WEB_BRIDGE_WINDOWS_VK_EXTERNAL_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_VK_EXTERNAL_H_

#include "nexus_web_bridge_windows_vk_internal.h"

#include <cstdint>

namespace nexus_web::windows {

bool DxgiFormatToVkFormat(std::uint32_t dxgi_format, VkFormat* vk_format);

class ExternalImageSpec {
 public:
  ExternalImageSpec(VkFormat format,
                    std::uint32_t width,
                    std::uint32_t height)
      : format_(format), width_(width), height_(height) {}

  [[nodiscard]] bool IsValid() const {
    return format_ != VK_FORMAT_UNDEFINED && width_ != 0u && height_ != 0u;
  }

  void FillQuery(VkPhysicalDeviceExternalImageFormatInfo* external,
                 VkPhysicalDeviceImageFormatInfo2* query) const {
    *external = {};
    external->sType =
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO;
    external->handleType = HandleType();
    *query = {};
    query->sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2;
    query->pNext = external;
    query->format = format_;
    query->type = VK_IMAGE_TYPE_2D;
    query->tiling = VK_IMAGE_TILING_OPTIMAL;
    query->usage = Usage();
    query->flags = 0u;
  }

  void FillCreate(VkExternalMemoryImageCreateInfo* external,
                  VkImageCreateInfo* image) const {
    *external = {};
    external->sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO;
    external->handleTypes = HandleType();
    *image = {};
    image->sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO;
    image->pNext = external;
    image->imageType = VK_IMAGE_TYPE_2D;
    image->format = format_;
    image->extent = {width_, height_, 1u};
    image->mipLevels = 1u;
    image->arrayLayers = 1u;
    image->samples = VK_SAMPLE_COUNT_1_BIT;
    image->tiling = VK_IMAGE_TILING_OPTIMAL;
    image->usage = Usage();
    image->sharingMode = VK_SHARING_MODE_EXCLUSIVE;
    image->initialLayout = VK_IMAGE_LAYOUT_UNDEFINED;
  }

  [[nodiscard]] std::uint32_t width() const { return width_; }
  [[nodiscard]] std::uint32_t height() const { return height_; }
  [[nodiscard]] static VkExternalMemoryHandleTypeFlagBits HandleType() {
    return VK_EXTERNAL_MEMORY_HANDLE_TYPE_D3D11_TEXTURE_BIT;
  }

 private:
  [[nodiscard]] static VkImageUsageFlags Usage() {
    return VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
  }

  VkFormat format_ = VK_FORMAT_UNDEFINED;
  std::uint32_t width_ = 0u;
  std::uint32_t height_ = 0u;
};

bool ValidateExternalImageSupport(VkPhysicalDevice physical_device,
                                  const ExternalImageSpec& spec,
                                  char* message,
                                  std::uint32_t message_size);

}  // namespace nexus_web::windows

#endif  // NEXUS_WEB_BRIDGE_WINDOWS_VK_EXTERNAL_H_
