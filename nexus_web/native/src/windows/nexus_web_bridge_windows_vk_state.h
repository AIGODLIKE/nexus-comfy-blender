#ifndef NEXUS_WEB_BRIDGE_WINDOWS_VK_STATE_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_VK_STATE_H_

#include <stddef.h>
#include <stdint.h>

enum NexusBridgeVkResultClass {
  NEXUS_BRIDGE_VK_RESULT_ERROR = -1,
  NEXUS_BRIDGE_VK_RESULT_PENDING = 0,
  NEXUS_BRIDGE_VK_RESULT_READY = 1,
  NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST = 2,
};

enum NexusBridgeVkFrameOrderDecision {
  NEXUS_BRIDGE_VK_FRAME_ORDER_STALE = -1,
  NEXUS_BRIDGE_VK_FRAME_ORDER_ALLOW = 0,
  NEXUS_BRIDGE_VK_FRAME_ORDER_CURRENT = 1,
};

typedef struct NexusBridgeVkDrawableState {
  uint64_t current_physical_device;
  uint64_t drawable_physical_device;
  uint64_t current_device;
  uint64_t drawable_device;
  uint64_t current_queue;
  uint64_t drawable_queue;
  uint64_t current_queue_mutex;
  uint64_t drawable_queue_mutex;
  uint64_t current_backend_identity;
  uint64_t drawable_backend_identity;
  uint32_t current_queue_family;
  uint32_t drawable_queue_family;
  uint64_t texture_generation;
  uint64_t imported_generation;
  uint64_t frame;
  uint32_t width;
  uint32_t height;
  uint32_t retiring;
  uint32_t source_token_terminal;
  uint32_t device_lost_terminal;
  uint32_t device_lifetime_unknown;
  uint32_t sync_terminal;
  uint32_t has_texture;
  uint32_t has_source_id;
} NexusBridgeVkDrawableState;

typedef struct NexusBridgeVkExternalSupportState {
  uint32_t query_succeeded;
  uint32_t external_memory_features;
  uint32_t compatible_handle_types;
  uint32_t required_external_memory_feature;
  uint32_t required_handle_type;
  uint32_t max_width;
  uint32_t max_height;
  uint32_t requested_width;
  uint32_t requested_height;
  uint32_t sample_counts;
  uint32_t required_sample_count;
  uint32_t max_depth;
  uint32_t max_mip_levels;
  uint32_t max_array_layers;
} NexusBridgeVkExternalSupportState;

typedef struct NexusBridgeVkMemorySupportState {
  uint32_t entry_available;
  uint32_t query_succeeded;
  uint32_t image_memory_types;
  uint32_t handle_memory_types;
} NexusBridgeVkMemorySupportState;

typedef struct NexusBridgeVkCommitState {
  uint32_t device_identity_matches;
  uint32_t resources_ready;
  uint32_t copy_succeeded;
  uint32_t target_texture_ready;
  uint32_t terminal;
} NexusBridgeVkCommitState;

typedef struct NexusBridgeVkCleanupState {
  uint32_t device_lost_terminal;
  uint32_t device_lifetime_unknown;
  uint32_t sync_terminal;
} NexusBridgeVkCleanupState;

typedef struct NexusBridgeVkCleanupOutcome {
  uint32_t may_release_device_children;
  uint32_t terminal;
} NexusBridgeVkCleanupOutcome;

static inline int nexus_bridge_vk_classify_result(
    int32_t result,
    int32_t success,
    int32_t not_ready,
    int32_t device_lost,
    int allow_not_ready) {
  if (result == success) {
    return NEXUS_BRIDGE_VK_RESULT_READY;
  }
  if (allow_not_ready != 0 && result == not_ready) {
    return NEXUS_BRIDGE_VK_RESULT_PENDING;
  }
  if (result == device_lost) {
    return NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST;
  }
  return NEXUS_BRIDGE_VK_RESULT_ERROR;
}

static inline int nexus_bridge_vk_copy_ring_transition_result(
    int release_succeeded,
    uint32_t device_lost_terminal,
    uint32_t sync_terminal,
    int32_t last_result,
    int32_t not_ready) {
  if (device_lost_terminal != 0u) {
    return NEXUS_BRIDGE_VK_RESULT_DEVICE_LOST;
  }
  if (sync_terminal != 0u) {
    return NEXUS_BRIDGE_VK_RESULT_ERROR;
  }
  if (release_succeeded != 0) {
    return NEXUS_BRIDGE_VK_RESULT_READY;
  }
  return last_result == not_ready ? NEXUS_BRIDGE_VK_RESULT_PENDING
                                  : NEXUS_BRIDGE_VK_RESULT_ERROR;
}

static inline int nexus_bridge_vk_frame_order_decision(
    uint64_t last_frame,
    uint64_t frame,
    int same_source,
    int device_changed,
    int has_texture) {
  if (last_frame != 0u && frame == last_frame && same_source != 0 &&
      device_changed == 0 && has_texture != 0) {
    return NEXUS_BRIDGE_VK_FRAME_ORDER_CURRENT;
  }
  if (last_frame != 0u &&
      (frame < last_frame || (frame == last_frame && same_source == 0))) {
    return NEXUS_BRIDGE_VK_FRAME_ORDER_STALE;
  }
  return NEXUS_BRIDGE_VK_FRAME_ORDER_ALLOW;
}

static inline int nexus_bridge_vk_drawable_state_allows(
    const NexusBridgeVkDrawableState* state) {
  return state != NULL && state->has_texture != 0u &&
         state->current_physical_device != 0u &&
         state->drawable_physical_device == state->current_physical_device &&
         state->current_device != 0u &&
         state->drawable_device == state->current_device &&
         state->current_queue != 0u &&
         state->drawable_queue == state->current_queue &&
         state->current_queue_mutex != 0u &&
         state->drawable_queue_mutex == state->current_queue_mutex &&
         state->current_backend_identity != 0u &&
         state->drawable_backend_identity == state->current_backend_identity &&
         state->drawable_queue_family == state->current_queue_family &&
         state->texture_generation != 0u &&
         state->texture_generation == state->imported_generation &&
         state->frame != 0u &&
         state->width != 0u && state->height != 0u &&
         state->has_source_id != 0u && state->retiring == 0u &&
         state->source_token_terminal == 0u &&
         state->device_lost_terminal == 0u &&
         state->device_lifetime_unknown == 0u &&
         state->sync_terminal == 0u;
}

static inline int nexus_bridge_vk_external_support_allows(
    const NexusBridgeVkExternalSupportState* state) {
  return state != NULL && state->query_succeeded != 0u &&
         state->required_external_memory_feature != 0u &&
         (state->external_memory_features &
          state->required_external_memory_feature) != 0u &&
         state->required_handle_type != 0u &&
         (state->compatible_handle_types & state->required_handle_type) != 0u &&
         state->requested_width != 0u && state->requested_height != 0u &&
         state->requested_width <= state->max_width &&
         state->requested_height <= state->max_height &&
         state->required_sample_count != 0u &&
         (state->sample_counts & state->required_sample_count) != 0u &&
         state->max_depth >= 1u && state->max_mip_levels >= 1u &&
         state->max_array_layers >= 1u;
}

static inline uint32_t nexus_bridge_vk_intersect_memory_types(
    uint32_t image_memory_types,
    uint32_t handle_memory_types) {
  return image_memory_types & handle_memory_types;
}

static inline int nexus_bridge_vk_memory_support_allows(
    const NexusBridgeVkMemorySupportState* state) {
  return state != NULL && state->entry_available != 0u &&
         state->query_succeeded != 0u && state->image_memory_types != 0u &&
         state->handle_memory_types != 0u &&
         nexus_bridge_vk_intersect_memory_types(
             state->image_memory_types, state->handle_memory_types) != 0u;
}

static inline int nexus_bridge_vk_ring_commit_allowed(
    const NexusBridgeVkCommitState* state) {
  return state != NULL && state->device_identity_matches != 0u &&
         state->resources_ready != 0u && state->terminal == 0u;
}

static inline int nexus_bridge_vk_frame_commit_allowed(
    const NexusBridgeVkCommitState* state) {
  return nexus_bridge_vk_ring_commit_allowed(state) != 0 &&
         state->copy_succeeded != 0u &&
         state->target_texture_ready != 0u;
}

static inline NexusBridgeVkCleanupOutcome nexus_bridge_vk_cleanup_outcome(
    const NexusBridgeVkCleanupState* state) {
  NexusBridgeVkCleanupOutcome outcome = {0u, 1u};
  if (state == NULL) {
    return outcome;
  }
  outcome.may_release_device_children =
      state->device_lifetime_unknown == 0u && state->sync_terminal == 0u;
  outcome.terminal = state->device_lost_terminal != 0u ||
                     state->device_lifetime_unknown != 0u ||
                     state->sync_terminal != 0u;
  return outcome;
}

#endif  /* NEXUS_WEB_BRIDGE_WINDOWS_VK_STATE_H_ */
