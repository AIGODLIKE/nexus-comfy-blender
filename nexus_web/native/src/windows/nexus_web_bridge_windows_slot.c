#include "nexus_web_bridge_windows_internal.h"
#include "nexus_web_bridge_windows_vk_state.h"

#include <string.h>

static int nexus_bridge_pending_source_identity(
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot,
    NexusWindowsPendingFrameSource* identity) {
  uint32_t helper_pid = 0u;
  uint32_t helper_session_id = 0u;
  uint32_t host_pid = 0u;
  if (frame_text == NULL || identity == NULL || generation == 0u ||
      ring_slot >= (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "helper_pid"), &helper_pid) ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "helper_session_id"),
          &helper_session_id) ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "host_pid"), &host_pid)) {
    return 0;
  }
  memset(identity, 0, sizeof(*identity));
  identity->helper_pid = helper_pid;
  identity->helper_session_id = helper_session_id;
  identity->host_pid = host_pid;
  identity->helper_creation_time = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "helper_creation_time"));
  identity->generation = generation;
  identity->token_sequence = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "token_sequence"));
  identity->helper_source_handle = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "helper_source_handle"));
  identity->ring_slot = ring_slot;
  return identity->helper_pid != 0u && identity->helper_creation_time != 0u &&
         identity->token_sequence != 0u &&
         identity->helper_source_handle != 0u &&
         identity->host_pid == GetCurrentProcessId();
}

static int nexus_bridge_pending_source_matches(
    const NexusWindowsPendingFrameSource* entry,
    const NexusWindowsPendingFrameSource* identity) {
  return entry != NULL && identity != NULL && entry->source_handle != 0u &&
         entry->helper_creation_time == identity->helper_creation_time &&
         entry->generation == identity->generation &&
         entry->token_sequence == identity->token_sequence &&
         entry->helper_source_handle == identity->helper_source_handle &&
         entry->helper_pid == identity->helper_pid &&
         entry->helper_session_id == identity->helper_session_id &&
         entry->host_pid == identity->host_pid &&
         entry->ring_slot == identity->ring_slot;
}

int nexus_bridge_prepare_pending_frame_source_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot,
    HANDLE adopted_handle,
    HANDLE* out_handle,
    char* message,
    uint32_t message_size) {
  NexusWindowsPendingFrameSource identity;
  NexusWindowsPendingFrameSource* entry;
  HANDLE claimed_handle = NULL;
  if (out_handle == NULL) {
    if (adopted_handle != NULL) {
      CloseHandle(adopted_handle);
    }
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  *out_handle = NULL;
  if (slot == NULL ||
      !nexus_bridge_pending_source_identity(
          frame_text, generation, ring_slot, &identity)) {
    if (adopted_handle != NULL) {
      CloseHandle(adopted_handle);
    }
    nexus_bridge_copy_message(
        message, message_size,
        "windows frame pending source identity invalid");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  entry = &slot->pending_sources[ring_slot];
  if (nexus_bridge_pending_source_matches(entry, &identity)) {
    if (adopted_handle != NULL) {
      CloseHandle(adopted_handle);
    }
    *out_handle = (HANDLE)(uintptr_t)entry->source_handle;
    return NEXUS_WEB_BRIDGE_STATUS_OK;
  }
  if (entry->source_handle != 0u) {
    CloseHandle((HANDLE)(uintptr_t)entry->source_handle);
  }
  memset(entry, 0, sizeof(*entry));
  if (adopted_handle != NULL) {
    claimed_handle = adopted_handle;
  }
  else {
    const int claim_status = nexus_bridge_claim_frame_source_handle(
        slot, frame_text, generation, ring_slot, &claimed_handle,
        message, message_size);
    if (claim_status != NEXUS_WEB_BRIDGE_STATUS_OK) {
      return claim_status;
    }
  }
  identity.source_handle = (uint64_t)(uintptr_t)claimed_handle;
  *entry = identity;
  *out_handle = claimed_handle;
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

int nexus_bridge_open_pending_frame_import_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot,
    HANDLE adopted_handle,
    HANDLE* out_import_handle,
    char* message,
    uint32_t message_size) {
  HANDLE source_handle = NULL;
  if (out_import_handle == NULL) {
    if (adopted_handle != NULL) {
      CloseHandle(adopted_handle);
    }
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  *out_import_handle = NULL;
  const int source_status = nexus_bridge_prepare_pending_frame_source_handle(
      slot, frame_text, generation, ring_slot, adopted_handle,
      &source_handle, message, message_size);
  if (source_status != NEXUS_WEB_BRIDGE_STATUS_OK) {
    return slot != NULL && slot->source_token_terminal != 0u
               ? NEXUS_WEB_WINDOWS_IMPORT_STATUS_SOURCE_TOKEN_TERMINAL
               : source_status;
  }
  if (!DuplicateHandle(
          GetCurrentProcess(), source_handle, GetCurrentProcess(),
          out_import_handle, 0, FALSE, DUPLICATE_SAME_ACCESS)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU local import handle duplication failed");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

HANDLE nexus_bridge_take_pending_frame_source_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot) {
  NexusWindowsPendingFrameSource identity;
  NexusWindowsPendingFrameSource* entry;
  HANDLE handle;
  if (slot == NULL ||
      !nexus_bridge_pending_source_identity(
          frame_text, generation, ring_slot, &identity)) {
    return NULL;
  }
  entry = &slot->pending_sources[ring_slot];
  if (!nexus_bridge_pending_source_matches(entry, &identity)) {
    return NULL;
  }
  handle = (HANDLE)(uintptr_t)entry->source_handle;
  memset(entry, 0, sizeof(*entry));
  return handle;
}

void nexus_bridge_release_pending_frame_sources(
    NexusWindowsCefGpuSlot* slot) {
  uint32_t index;
  if (slot == NULL) {
    return;
  }
  for (index = 0u;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX; ++index) {
    NexusWindowsPendingFrameSource* entry = &slot->pending_sources[index];
    if (entry->source_handle != 0u) {
      CloseHandle((HANDLE)(uintptr_t)entry->source_handle);
    }
    memset(entry, 0, sizeof(*entry));
  }
}

int nexus_bridge_prepare_windows_cef_gpu_slot_candidate(
    const NexusWebBridgeSlotStartConfig* config,
    uint32_t backend,
    NexusWindowsCefGpuSlot* candidate,
    char* message,
    uint32_t message_size) {
  if (candidate == NULL) {
    return 0;
  }
  memset(candidate, 0, sizeof(*candidate));
  candidate->backend = backend;
  if (backend == NEXUS_WINDOWS_BACKEND_OPENGL) {
    candidate->gl_last_ring_slot = -1;
  }
  if (!nexus_bridge_shared_frame_channel_from_slot_config(config, candidate)) {
    nexus_bridge_copy_message(message, message_size,
                              "windows shared frame channel missing");
    return 0;
  }
  if (!nexus_bridge_frame_key_from_slot_config(
          config, candidate->frame_key,
          (uint32_t)sizeof(candidate->frame_key),
          &candidate->frame_key_len) ||
      candidate->frame_key_len != NEXUS_WEB_BRIDGE_FRAME_KEY_SIZE) {
    (void)nexus_bridge_clear_windows_cef_gpu_slot(NULL, candidate);
    nexus_bridge_copy_message(
        message, message_size,
        "frame_mac windows frame auth key missing or invalid");
    return 0;
  }
  return 1;
}

int nexus_bridge_release_windows_cef_gpu_slot_texture(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slot) {
  if (slot == NULL) {
    return 1;
  }
  const int wait_status =
      nexus_bridge_wait_windows_cef_gpu_slot_vk_copy(slot);
  if (wait_status == NEXUS_BRIDGE_VK_RESULT_PENDING ||
      wait_status == NEXUS_BRIDGE_VK_RESULT_ERROR) {
    return 0;
  }
  if (slot->texture != NULL && texture_free == NULL) {
    return 0;
  }
  if (slot->texture != NULL) {
    texture_free(slot->texture);
  }
  slot->texture = NULL;
  slot->texture_generation = 0;
  slot->width = 0;
  slot->height = 0;
  /* Invalidate the static-frame byte cache together with the drawable it
     described, so the cache invariant stays local to this release rather than
     relying only on the draw-time texture-validity guard in another file. */
  slot->last_frame_text_len = 0;
  return 1;
}

int nexus_bridge_clear_windows_cef_gpu_slot_status(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slot) {
  if (slot == NULL) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
  }
  int terminal = 0;
  /* Release backend-specific GPU resources through the matching path. A GL slot
     holds GL/D3D handles in `gl_ring`, never a Blender GPUTexture or VkImage, so
     releasing it through the texture/ring path instead would treat a GL handle
     as a GPUTexture and crash. Backend UNSET means the slot was never started
     and both paths are no-ops on its zeroed fields. */
  if (slot->backend == NEXUS_WINDOWS_BACKEND_OPENGL) {
    const int gl_status = nexus_bridge_gl_release_slot(slot);
    if (gl_status != NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE) {
      return gl_status;
    }
  }
  else {
    NexusBridgeVkCleanupState cleanup_state;
    NexusBridgeVkCleanupOutcome cleanup;
    cleanup_state.device_lost_terminal = slot->vk_device_lost_terminal;
    cleanup_state.device_lifetime_unknown = slot->vk_device_lifetime_unknown;
    cleanup_state.sync_terminal = slot->vk_sync_terminal;
    cleanup = nexus_bridge_vk_cleanup_outcome(&cleanup_state);
    terminal = cleanup.terminal != 0u;
    if (cleanup.may_release_device_children != 0u) {
      if (!nexus_bridge_release_windows_cef_gpu_slot_texture(
              texture_free, slot) ||
          !nexus_bridge_release_windows_cef_gpu_slot_ring(slot) ||
          !nexus_bridge_release_windows_cef_gpu_slot_vk_copy_state(slot)) {
        if (slot->vk_sync_terminal == 0u &&
            slot->vk_device_lost_terminal == 0u) {
          return NEXUS_WEB_BRIDGE_TEARDOWN_PENDING;
        }
        terminal = 1;
      }
      if (slot->vk_device_lost_terminal != 0u) {
        terminal = 1;
      }
    }
    else {
      /* No proof remains that calls through the cached parent device are legal.
         Quarantine those opaque GPU owners until process exit, but continue all
         independent CPU/Win32 cleanup below. */
      terminal = 1;
    }
    /* A fence-status call above can discover a sync terminal after the initial
       policy snapshot. Re-evaluate before clearing the borrowed device
       identity; otherwise a partial cleanup could orphan opaque GPU owners. */
    cleanup_state.device_lost_terminal = slot->vk_device_lost_terminal;
    cleanup_state.device_lifetime_unknown = slot->vk_device_lifetime_unknown;
    cleanup_state.sync_terminal = slot->vk_sync_terminal;
    cleanup = nexus_bridge_vk_cleanup_outcome(&cleanup_state);
    if (cleanup.terminal != 0u) {
      terminal = 1;
    }
    if (cleanup.may_release_device_children != 0u) {
      slot->vk_physical_device = 0u;
      slot->vk_device = 0u;
      slot->vk_context_queue = 0u;
      slot->vk_context_queue_mutex = 0u;
      slot->vk_backend_identity = 0u;
      slot->vk_context_queue_family = 0u;
      slot->frame = 0u;
      slot->source_id[0] = '\0';
    }
    else {
      /* Retained source handles are independent NT owners even when their
         Vulkan image/memory parents must be quarantined. */
      uint32_t index;
      for (index = 0u;
           index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX;
           ++index) {
        if (slot->ring[index].source_handle != 0u) {
          CloseHandle((HANDLE)(uintptr_t)slot->ring[index].source_handle);
          slot->ring[index].source_handle = 0u;
        }
      }
    }
  }
  nexus_bridge_release_pending_frame_sources(slot);
  if (slot->frame_shared_memory != NULL) {
    UnmapViewOfFile(slot->frame_shared_memory);
    slot->frame_shared_memory = NULL;
  }
  nexus_bridge_close_handle(&slot->frame_shared_mapping);
  /* Drop the per-surface frame key with the rest of the slot identity so a
     freed slot cannot authenticate a stale descriptor if reused. */
  SecureZeroMemory(slot->frame_key, sizeof(slot->frame_key));
  slot->frame_key_len = 0;
  /* Invalidate the static-frame cache so a reused slot never matches the previous
     surface's descriptor bytes. */
  slot->last_frame_text_len = 0;
  if (terminal != 0) {
    slot->retiring = 1u;
    return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
  }
  slot->source_token_terminal = 0u;
  slot->vk_device_lost_terminal = 0u;
  slot->vk_device_lifetime_unknown = 0u;
  slot->vk_sync_terminal = 0u;
  slot->vk_last_result = 0;
  slot->retiring = 0u;
  slot->backend = NEXUS_WINDOWS_BACKEND_UNSET;
  return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
}

int nexus_bridge_clear_windows_cef_gpu_slot(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slot) {
  return nexus_bridge_clear_windows_cef_gpu_slot_status(texture_free, slot) ==
         NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
}

int nexus_bridge_prepare_windows_backend_reconfigure(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slots,
    uint32_t slot_count,
    char* message,
    uint32_t message_size) {
  uint32_t index;
  if (slots == NULL) {
    return slot_count == 0u;
  }
  for (index = 0; index < slot_count; ++index) {
    NexusWindowsCefGpuSlot* slot = &slots[index];
    if (slot->retiring != 0u &&
        slot->backend != (uint32_t)NEXUS_WINDOWS_BACKEND_UNSET) {
      (void)nexus_bridge_clear_windows_cef_gpu_slot(texture_free, slot);
    }
    if (slot->backend != (uint32_t)NEXUS_WINDOWS_BACKEND_UNSET) {
      nexus_bridge_copy_message(
          message, message_size,
          "windows GPU backend configuration requires all slots stopped");
      return 0;
    }
  }
  return 1;
}

int nexus_bridge_validate_windows_cef_gpu_slot_draw(
    const NexusWindowsCefGpuSlot* slot,
    uint32_t backend,
    NexusWebBridgeFrameResult* result) {
  const char* message = NULL;
  int status = NEXUS_WEB_BRIDGE_STATUS_ERROR;
  if (slot == NULL || result == NULL) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (slot->retiring != 0u) {
    status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    message = "windows GPU slot cleanup is still pending";
  }
  else if (slot->backend != backend) {
    message = "windows GPU slot backend does not match configured backend";
  }
  else {
    return NEXUS_WEB_BRIDGE_STATUS_OK;
  }
  result->status = status;
  result->receive_status = status;
  result->import_status = status;
  result->draw_status = status;
  nexus_bridge_copy_message(
      result->message, NEXUS_WEB_BRIDGE_MESSAGE_SIZE, message);
  return status;
}
