#include "nexus_web_bridge_windows_vk_internal.h"
#include "nexus_web_bridge_windows_vk_state.h"

#include <string.h>

void nexus_bridge_record_vk_result(
    NexusWindowsCefGpuSlot* slot,
    int32_t result) {
  if (slot == NULL) {
    return;
  }
  slot->vk_last_result = result;
  if ((VkResult)result == VK_ERROR_DEVICE_LOST) {
    slot->vk_device_lost_terminal = 1u;
  }
}

static int nexus_bridge_wait_vk_copy_work(
    NexusWindowsCefGpuSlot* slot,
    VkDevice device,
    NexusWindowsVkCopyWork* work) {
  VkResult result;
  int classification;
  if (device == VK_NULL_HANDLE || work == NULL || work->fence == 0u ||
      work->in_flight == 0u) {
    return NEXUS_BRIDGE_VK_RESULT_READY;
  }
  result = vkGetFenceStatus(device, (VkFence)(uintptr_t)work->fence);
  classification = nexus_bridge_vk_classify_result(
      (int32_t)result, (int32_t)VK_SUCCESS, (int32_t)VK_NOT_READY,
      (int32_t)VK_ERROR_DEVICE_LOST, 1);
  nexus_bridge_record_vk_result(slot, (int32_t)result);
  if (classification == NEXUS_BRIDGE_VK_RESULT_READY ||
      classification == NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST) {
    /* Vulkan defines DEVICE_LOST as equivalent to success for determining
       whether command buffers are pending and resources remain in use. */
    work->in_flight = 0u;
  }
  else if (classification == NEXUS_BRIDGE_VK_RESULT_ERROR) {
    slot->vk_sync_terminal = 1u;
  }
  return classification;
}

int nexus_bridge_wait_windows_cef_gpu_slot_vk_copy(
    NexusWindowsCefGpuSlot* slot) {
  uint32_t index;
  int overall = NEXUS_BRIDGE_VK_RESULT_READY;
  if (slot == NULL || slot->vk_device == 0u) {
    return NEXUS_BRIDGE_VK_RESULT_READY;
  }
  if (slot->vk_device_lost_terminal != 0u) {
    for (index = 0;
         index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX;
         ++index) {
      slot->vk_copy[index].in_flight = 0u;
    }
    return NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST;
  }
  const VkDevice device = (VkDevice)(uintptr_t)slot->vk_device;
  for (index = 0;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX;
       ++index) {
    const int status =
        nexus_bridge_wait_vk_copy_work(slot, device, &slot->vk_copy[index]);
    if (status == NEXUS_BRIDGE_VK_RESULT_ERROR) {
      return status;
    }
    if (status == NEXUS_BRIDGE_VK_RESULT_PENDING) {
      overall = status;
    }
    else if (status == NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST) {
      uint32_t remaining;
      for (remaining = 0u;
           remaining < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX;
           ++remaining) {
        slot->vk_copy[remaining].in_flight = 0u;
      }
      return status;
    }
  }
  return overall;
}

static int nexus_bridge_destroy_vk_copy_work(
    NexusWindowsCefGpuSlot* slot,
    VkDevice device,
    NexusWindowsVkCopyWork* work) {
  const int status = nexus_bridge_wait_vk_copy_work(slot, device, work);
  if (status == NEXUS_BRIDGE_VK_RESULT_PENDING ||
      status == NEXUS_BRIDGE_VK_RESULT_ERROR) {
    return status;
  }
  nexus_bridge_vk_destroy_copy_work((uint64_t)(uintptr_t)device, work);
  return status;
}

int nexus_bridge_release_windows_cef_gpu_slot_vk_copy_state(
    NexusWindowsCefGpuSlot* slot) {
  uint32_t index;
  int lost = 0;
  if (slot == NULL) {
    return 1;
  }
  if (slot->vk_device_lifetime_unknown != 0u ||
      slot->vk_sync_terminal != 0u) {
    return 0;
  }
  if (slot->vk_device == 0u) {
    memset(slot->vk_copy, 0, sizeof(slot->vk_copy));
    slot->vk_copy_queue_family = 0u;
    slot->vk_copy_queue_family_valid = 0u;
    slot->vk_copy_next = 0u;
    return 1;
  }
  const VkDevice device = (VkDevice)(uintptr_t)slot->vk_device;
  for (index = 0;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX;
       ++index) {
    const int status =
        nexus_bridge_destroy_vk_copy_work(slot, device, &slot->vk_copy[index]);
    if (status == NEXUS_BRIDGE_VK_RESULT_ERROR) {
      return 0;
    }
    if (status == NEXUS_BRIDGE_VK_RESULT_PENDING) {
      return 0;
    }
    if (status == NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST) {
      lost = 1;
    }
  }
  slot->vk_copy_queue_family = 0u;
  slot->vk_copy_queue_family_valid = 0u;
  slot->vk_copy_next = 0u;
  if (lost != 0) {
    slot->vk_device_lost_terminal = 1u;
  }
  return 1;
}

int nexus_bridge_prepare_vk_copy_work(
    NexusWindowsCefGpuSlot* slot,
    uint64_t device_value,
    uint32_t queue_family,
    NexusWindowsVkCopyWork** out_work,
    int32_t* out_vk_result) {
  VkResult result;
  int wait_status;
  if (out_vk_result != NULL) {
    *out_vk_result = (int32_t)VK_ERROR_INITIALIZATION_FAILED;
  }
  if (slot == NULL || device_value == 0u || out_work == NULL ||
      out_vk_result == NULL || slot->vk_device_lost_terminal != 0u ||
      slot->vk_device_lifetime_unknown != 0u ||
      slot->vk_sync_terminal != 0u) {
    return NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  const VkDevice device = (VkDevice)(uintptr_t)device_value;
  *out_work = NULL;
  if (slot->vk_copy_queue_family_valid != 0u &&
      slot->vk_copy_queue_family != queue_family) {
    const int released =
        nexus_bridge_release_windows_cef_gpu_slot_vk_copy_state(slot);
    const int transition_status = nexus_bridge_vk_copy_ring_transition_result(
        released, slot->vk_device_lost_terminal, slot->vk_sync_terminal,
        slot->vk_last_result, (int32_t)VK_NOT_READY);
    *out_vk_result = slot->vk_last_result;
    if (transition_status != NEXUS_BRIDGE_VK_RESULT_READY) {
      return transition_status;
    }
  }
  if (slot->vk_copy_queue_family_valid == 0u) {
    slot->vk_copy_queue_family = queue_family;
    slot->vk_copy_queue_family_valid = 1u;
  }
  const uint32_t index =
      slot->vk_copy_next % (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX;
  slot->vk_copy_next =
      (index + 1u) % (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX;
  NexusWindowsVkCopyWork* work = &slot->vk_copy[index];
  if (work->command_pool == 0u) {
    result = (VkResult)nexus_bridge_vk_create_copy_work(
        (uint64_t)(uintptr_t)device, queue_family, work);
    nexus_bridge_record_vk_result(slot, (int32_t)result);
    *out_vk_result = (int32_t)result;
    if (result != VK_SUCCESS) {
      return result == VK_ERROR_DEVICE_LOST
                 ? NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST
                 : NEXUS_BRIDGE_VK_RESULT_ERROR;
    }
  }
  wait_status = nexus_bridge_wait_vk_copy_work(slot, device, work);
  *out_vk_result = slot->vk_last_result;
  if (wait_status != NEXUS_BRIDGE_VK_RESULT_READY) {
    return wait_status;
  }
  if (work->fence != 0u) {
    const VkFence fence = (VkFence)(uintptr_t)work->fence;
    result = vkResetFences(device, 1, &fence);
    nexus_bridge_record_vk_result(slot, (int32_t)result);
    *out_vk_result = (int32_t)result;
    if (result != VK_SUCCESS) {
      return result == VK_ERROR_DEVICE_LOST
                 ? NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST
                 : NEXUS_BRIDGE_VK_RESULT_ERROR;
    }
  }
  result = vkResetCommandPool(
      device, (VkCommandPool)(uintptr_t)work->command_pool, 0);
  nexus_bridge_record_vk_result(slot, (int32_t)result);
  *out_vk_result = (int32_t)result;
  if (result != VK_SUCCESS) {
    return result == VK_ERROR_DEVICE_LOST
               ? NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST
               : NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  *out_work = work;
  return NEXUS_BRIDGE_VK_RESULT_READY;
}

int nexus_bridge_validate_vk_frame_order(
    const NexusWindowsCefGpuSlot* slot,
    uint64_t device,
    int context_changed,
    uint64_t frame,
    const char* source_id,
    const char* surface_id,
    char* message,
    uint32_t message_size,
    int* terminal_status) {
  if (slot == NULL || source_id == NULL || surface_id == NULL ||
      terminal_status == NULL) {
    return 0;
  }
  const int device_changed = context_changed != 0 ||
      (slot->vk_device != 0u && slot->vk_device != device);
  const int same_frame = slot->frame != 0u && frame == slot->frame &&
                         strcmp(slot->source_id, source_id) == 0;
  const int decision = nexus_bridge_vk_frame_order_decision(
      slot->frame, frame, same_frame, device_changed, slot->texture != NULL);
  if (decision == NEXUS_BRIDGE_VK_FRAME_ORDER_CURRENT) {
    nexus_bridge_copy_message(
        message, message_size, "windows CEF GPU frame already current");
    *terminal_status = NEXUS_WEB_BRIDGE_STATUS_OK;
    return 0;
  }
  if (decision == NEXUS_BRIDGE_VK_FRAME_ORDER_STALE) {
    nexus_bridge_format_message(
        message, message_size,
        "stale_frame windows CEF GPU frame not strictly newer frame=%llu last=%llu surface=%s",
        (unsigned long long)frame, (unsigned long long)slot->frame,
        surface_id);
    *terminal_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    return 0;
  }
  return 1;
}
