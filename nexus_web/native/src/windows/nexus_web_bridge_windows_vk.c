#include "nexus_web_bridge_windows_vk_internal.h"
#include "nexus_web_bridge_windows_vk_state.h"

#include <stdint.h>
#include <string.h>

static int nexus_bridge_vk_format_blit_supported(VkPhysicalDevice physical_device,
                                                 VkFormat source_format,
                                                 VkFormat target_format) {
  VkFormatProperties source_properties;
  VkFormatProperties target_properties;
  memset(&source_properties, 0, sizeof(source_properties));
  memset(&target_properties, 0, sizeof(target_properties));
  vkGetPhysicalDeviceFormatProperties(physical_device, source_format, &source_properties);
  vkGetPhysicalDeviceFormatProperties(physical_device, target_format, &target_properties);
  return (source_properties.optimalTilingFeatures & VK_FORMAT_FEATURE_BLIT_SRC_BIT) != 0u &&
         (target_properties.optimalTilingFeatures & VK_FORMAT_FEATURE_BLIT_DST_BIT) != 0u;
}

static void nexus_bridge_vk_record_image_copy(
    VkCommandBuffer command_buffer,
    const NexusBridgeVkCopyRequest* request,
    int use_format_blit) {
  const VkImage source_image = (VkImage)(uintptr_t)request->source_image;
  const VkImage target_image = (VkImage)(uintptr_t)request->target_image;
  VkImageMemoryBarrier barriers[4];
  memset(&barriers, 0, sizeof(barriers));
  barriers[0].sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
  barriers[0].oldLayout = VK_IMAGE_LAYOUT_GENERAL;
  barriers[0].newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
  barriers[0].srcQueueFamilyIndex = VK_QUEUE_FAMILY_EXTERNAL;
  barriers[0].dstQueueFamilyIndex = request->queue_family;
  barriers[0].image = source_image;
  barriers[0].subresourceRange.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
  barriers[0].subresourceRange.levelCount = 1;
  barriers[0].subresourceRange.layerCount = 1;
  barriers[0].srcAccessMask = VK_ACCESS_MEMORY_WRITE_BIT;
  barriers[0].dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
  barriers[1].sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
  barriers[1].oldLayout = (VkImageLayout)request->target_old_layout;
  barriers[1].newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
  barriers[1].srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
  barriers[1].dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
  barriers[1].image = target_image;
  barriers[1].subresourceRange.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
  barriers[1].subresourceRange.levelCount = 1;
  barriers[1].subresourceRange.layerCount = 1;
  barriers[1].dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
  vkCmdPipelineBarrier(command_buffer,
                       VK_PIPELINE_STAGE_ALL_COMMANDS_BIT,
                       VK_PIPELINE_STAGE_TRANSFER_BIT,
                       0,
                       0,
                       NULL,
                       0,
                       NULL,
                       2,
                       barriers);
  if (use_format_blit) {
    VkImageBlit region;
    memset(&region, 0, sizeof(region));
    region.srcSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    region.srcSubresource.layerCount = 1;
    region.srcOffsets[1].x = (int32_t)request->width;
    region.srcOffsets[1].y = (int32_t)request->height;
    region.srcOffsets[1].z = 1;
    region.dstSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    region.dstSubresource.layerCount = 1;
    region.dstOffsets[1].x = (int32_t)request->width;
    region.dstOffsets[1].y = (int32_t)request->height;
    region.dstOffsets[1].z = 1;
    vkCmdBlitImage(command_buffer,
                   source_image,
                   VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                   target_image,
                   VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                   1,
                   &region,
                   VK_FILTER_NEAREST);
  }
  else {
    VkImageCopy region;
    memset(&region, 0, sizeof(region));
    region.srcSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    region.srcSubresource.layerCount = 1;
    region.dstSubresource.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
    region.dstSubresource.layerCount = 1;
    region.extent.width = request->width;
    region.extent.height = request->height;
    region.extent.depth = 1;
    vkCmdCopyImage(command_buffer,
                   source_image,
                   VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                   target_image,
                   VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                   1,
                   &region);
  }
  barriers[2].sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
  barriers[2].oldLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;
  barriers[2].newLayout = VK_IMAGE_LAYOUT_GENERAL;
  barriers[2].srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
  barriers[2].dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
  barriers[2].image = target_image;
  barriers[2].subresourceRange.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
  barriers[2].subresourceRange.levelCount = 1;
  barriers[2].subresourceRange.layerCount = 1;
  barriers[2].srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
  barriers[2].dstAccessMask = VK_ACCESS_SHADER_READ_BIT;
  vkCmdPipelineBarrier(command_buffer,
                       VK_PIPELINE_STAGE_TRANSFER_BIT,
                       VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT,
                       0,
                       0,
                       NULL,
                       0,
                       NULL,
                       1,
                       &barriers[2]);
  /* Return the imported image to the external D3D11 queue in GENERAL. This
     makes every reused frame's external acquire symmetric with the previous
     frame's release; the keyed mutex remains the content handoff. */
  barriers[3].sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
  barriers[3].oldLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
  barriers[3].newLayout = VK_IMAGE_LAYOUT_GENERAL;
  barriers[3].srcQueueFamilyIndex = request->queue_family;
  barriers[3].dstQueueFamilyIndex = VK_QUEUE_FAMILY_EXTERNAL;
  barriers[3].image = source_image;
  barriers[3].subresourceRange.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT;
  barriers[3].subresourceRange.levelCount = 1;
  barriers[3].subresourceRange.layerCount = 1;
  barriers[3].srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
  vkCmdPipelineBarrier(command_buffer,
                       VK_PIPELINE_STAGE_TRANSFER_BIT,
                       VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,
                       0,
                       0,
                       NULL,
                       0,
                       NULL,
                       1,
                       &barriers[3]);
}

static int nexus_bridge_vk_submit_image_copy(
    const NexusBridgeVkCopyRequest* request,
    NexusWindowsVkCopyWork* work,
    int32_t* out_vk_result) {
  const VkDeviceMemory memory = (VkDeviceMemory)(uintptr_t)request->source_memory;
  const VkCommandBuffer command_buffer =
      (VkCommandBuffer)(uintptr_t)work->command_buffer;
  const uint64_t acquire_key = 0;
  const uint64_t release_key = 0;
  const uint32_t acquire_timeout = 1000;
  VkSubmitInfo submit_info;
  VkWin32KeyedMutexAcquireReleaseInfoKHR keyed_mutex_info;
  VkResult result;
  memset(&submit_info, 0, sizeof(submit_info));
  submit_info.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO;
  submit_info.commandBufferCount = 1;
  submit_info.pCommandBuffers = &command_buffer;
  memset(&keyed_mutex_info, 0, sizeof(keyed_mutex_info));
  keyed_mutex_info.sType = VK_STRUCTURE_TYPE_WIN32_KEYED_MUTEX_ACQUIRE_RELEASE_INFO_KHR;
  keyed_mutex_info.acquireCount = 1;
  keyed_mutex_info.pAcquireSyncs = &memory;
  keyed_mutex_info.pAcquireKeys = &acquire_key;
  keyed_mutex_info.pAcquireTimeouts = &acquire_timeout;
  keyed_mutex_info.releaseCount = 1;
  keyed_mutex_info.pReleaseSyncs = &memory;
  keyed_mutex_info.pReleaseKeys = &release_key;
  submit_info.pNext = &keyed_mutex_info;
  /* Queue ordering exposes the copy to Blender's later draw on the same queue.
     The persistent fence is waited only before reuse or resource destruction. */
  result = (VkResult)nexus_bridge_submit_blender_queue(
      request->queue_mutex,
      request->queue,
      &submit_info,
      work->fence);
  nexus_bridge_record_vk_result(request->slot, (int32_t)result);
  *out_vk_result = (int32_t)result;
  if (result == VK_SUCCESS) {
    work->in_flight = 1u;
  }
  return result == VK_SUCCESS
             ? NEXUS_BRIDGE_VK_RESULT_READY
             : (result == VK_ERROR_DEVICE_LOST
                    ? NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST
                    : NEXUS_BRIDGE_VK_RESULT_ERROR);
}

int nexus_bridge_vk_copy_imported_image_to_texture(
    const NexusBridgeVkCopyRequest* request,
    int32_t* out_vk_result) {
  NexusWindowsVkCopyWork* work = NULL;
  VkCommandBuffer command_buffer;
  VkCommandBufferBeginInfo begin_info;
  VkResult result;
  int use_format_blit;
  int prepare_status;
  if (out_vk_result != NULL) {
    *out_vk_result = (int32_t)VK_ERROR_INITIALIZATION_FAILED;
  }
  if (request == NULL || request->slot == NULL || out_vk_result == NULL ||
      request->physical_device == 0u ||
      request->device == 0u || request->queue == 0u || request->queue_mutex == 0u ||
      request->source_memory == 0u || request->source_image == 0u ||
      request->target_image == 0u || request->width == 0u || request->height == 0u) {
    return NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  use_format_blit = request->source_format != request->target_format;
  if (use_format_blit && !nexus_bridge_vk_format_blit_supported(
                             (VkPhysicalDevice)(uintptr_t)request->physical_device,
                             (VkFormat)request->source_format,
                             (VkFormat)request->target_format)) {
    *out_vk_result = (int32_t)VK_ERROR_FORMAT_NOT_SUPPORTED;
    nexus_bridge_record_vk_result(request->slot, *out_vk_result);
    return NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  prepare_status = nexus_bridge_prepare_vk_copy_work(
      request->slot, request->device, request->queue_family, &work,
      out_vk_result);
  if (prepare_status != NEXUS_BRIDGE_VK_RESULT_READY ||
      work == NULL || work->command_buffer == 0u || work->fence == 0u) {
    return prepare_status;
  }
  command_buffer = (VkCommandBuffer)(uintptr_t)work->command_buffer;
  memset(&begin_info, 0, sizeof(begin_info));
  begin_info.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO;
  begin_info.flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT;
  result = vkBeginCommandBuffer(command_buffer, &begin_info);
  nexus_bridge_record_vk_result(request->slot, (int32_t)result);
  *out_vk_result = (int32_t)result;
  if (result != VK_SUCCESS) {
    return result == VK_ERROR_DEVICE_LOST
               ? NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST
               : NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  nexus_bridge_vk_record_image_copy(command_buffer, request, use_format_blit);
  result = vkEndCommandBuffer(command_buffer);
  nexus_bridge_record_vk_result(request->slot, (int32_t)result);
  *out_vk_result = (int32_t)result;
  if (result != VK_SUCCESS) {
    return result == VK_ERROR_DEVICE_LOST
               ? NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST
               : NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  return nexus_bridge_vk_submit_image_copy(request, work, out_vk_result);
}

int nexus_bridge_release_windows_cef_gpu_slot_ring(NexusWindowsCefGpuSlot* slot) {
  VkDevice device;
  uint32_t index;
  if (slot == NULL || slot->vk_device == 0u) {
    return 1;
  }
  device = (VkDevice)(uintptr_t)slot->vk_device;
  const int wait_status =
      nexus_bridge_wait_windows_cef_gpu_slot_vk_copy(slot);
  if (wait_status == NEXUS_BRIDGE_VK_RESULT_PENDING ||
      wait_status == NEXUS_BRIDGE_VK_RESULT_ERROR) {
    return 0;
  }
  for (index = 0; index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX; index++) {
    NexusWindowsRingImport* entry = &slot->ring[index];
    /* Copies are retired above. Destroy image before bound memory, then close
       the host-owned source handle retained for device-transition recovery. */
    if (entry->image != 0u) {
      vkDestroyImage(device, (VkImage)(uintptr_t)entry->image, NULL);
    }
    if (entry->memory != 0u) {
      vkFreeMemory(device, (VkDeviceMemory)(uintptr_t)entry->memory, NULL);
    }
    if (entry->source_handle != 0u) {
      CloseHandle((HANDLE)(uintptr_t)entry->source_handle);
    }
    memset(entry, 0, sizeof(*entry));
  }
  slot->imported_generation = 0u;
  return 1;
}
