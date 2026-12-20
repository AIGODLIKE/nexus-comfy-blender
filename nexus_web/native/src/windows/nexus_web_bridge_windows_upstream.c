#include "nexus_web_bridge_windows_internal.h"

#include <stdint.h>
#include <string.h>

enum {
  NEXUS_UPSTREAM_PAYLOAD_OFFSET = 128,
  NEXUS_UPSTREAM_MAX_SURFACE_ID_BYTES = 64,
  NEXUS_UPSTREAM_MAX_KIND_BYTES = 32,
  NEXUS_UPSTREAM_STATE_READY = 2,
  NEXUS_UPSTREAM_STATE_CONSUMED = 3,
  NEXUS_UPSTREAM_CHANNEL_WEBUI = 1,
  NEXUS_UPSTREAM_CHANNEL_BRIDGE = 2,
  NEXUS_UPSTREAM_STATE_OFFSET = 0,
  NEXUS_UPSTREAM_CHANNEL_OFFSET = 1,
  NEXUS_UPSTREAM_KIND_LEN_OFFSET = 2,
  NEXUS_UPSTREAM_SURFACE_LEN_OFFSET = 3,
  NEXUS_UPSTREAM_SEQUENCE_OFFSET = 8,
  NEXUS_UPSTREAM_PAYLOAD_LEN_OFFSET = 16,
  NEXUS_UPSTREAM_SURFACE_OFFSET = 24,
  NEXUS_UPSTREAM_KIND_OFFSET = 88
};

static uint32_t nexus_upstream_load32(const uint8_t* slot, uint32_t offset) {
  uint32_t value = 0;
  memcpy(&value, slot + offset, sizeof(value));
  return value;
}

static uint64_t nexus_upstream_load64(const uint8_t* slot, uint32_t offset) {
  uint64_t value = 0;
  memcpy(&value, slot + offset, sizeof(value));
  return value;
}

static uint8_t nexus_upstream_load_state_acquire(const uint8_t* slot) {
  const uint8_t state = *((volatile const uint8_t*)(slot + NEXUS_UPSTREAM_STATE_OFFSET));
  MemoryBarrier();
  return state;
}

static void nexus_upstream_store_state_release(uint8_t* slot, uint8_t state) {
  MemoryBarrier();
  *((volatile uint8_t*)(slot + NEXUS_UPSTREAM_STATE_OFFSET)) = state;
}

int nexus_bridge_upstream_copy_ready_and_consume(
    void* raw_slot,
    uint64_t expected_sequence,
    uint32_t payload_capacity,
    uint8_t* logical_channel_out,
    char* surface_out,
    uint32_t surface_capacity,
    uint32_t* surface_len_out,
    char* kind_out,
    uint32_t kind_capacity,
    uint32_t* kind_len_out,
    uint8_t* payload_out,
    uint32_t payload_out_capacity,
    uint32_t* payload_len_out) {
  uint8_t* slot;
  uint64_t sequence;
  uint8_t logical_channel;
  uint8_t kind_len;
  uint8_t surface_len;
  uint32_t payload_len;
  uint64_t sequence_after;
  if (raw_slot == NULL || logical_channel_out == NULL || surface_out == NULL ||
      surface_len_out == NULL || kind_out == NULL || kind_len_out == NULL ||
      payload_out == NULL || payload_len_out == NULL ||
      surface_capacity < NEXUS_UPSTREAM_MAX_SURFACE_ID_BYTES ||
      kind_capacity < NEXUS_UPSTREAM_MAX_KIND_BYTES ||
      payload_out_capacity < payload_capacity) {
    return -1;
  }
  slot = (uint8_t*)raw_slot;
  if (nexus_upstream_load_state_acquire(slot) != NEXUS_UPSTREAM_STATE_READY) {
    return 0;
  }
  sequence = nexus_upstream_load64(slot, NEXUS_UPSTREAM_SEQUENCE_OFFSET);
  if (sequence != expected_sequence) {
    return 0;
  }
  logical_channel = slot[NEXUS_UPSTREAM_CHANNEL_OFFSET];
  kind_len = slot[NEXUS_UPSTREAM_KIND_LEN_OFFSET];
  surface_len = slot[NEXUS_UPSTREAM_SURFACE_LEN_OFFSET];
  payload_len = nexus_upstream_load32(slot, NEXUS_UPSTREAM_PAYLOAD_LEN_OFFSET);
  if ((logical_channel != NEXUS_UPSTREAM_CHANNEL_WEBUI &&
       logical_channel != NEXUS_UPSTREAM_CHANNEL_BRIDGE) ||
      surface_len == 0 || surface_len > NEXUS_UPSTREAM_MAX_SURFACE_ID_BYTES ||
      kind_len == 0 || kind_len > NEXUS_UPSTREAM_MAX_KIND_BYTES ||
      payload_len == 0 || payload_len > payload_capacity) {
    nexus_upstream_store_state_release(slot, NEXUS_UPSTREAM_STATE_CONSUMED);
    return -1;
  }
  memcpy(surface_out, slot + NEXUS_UPSTREAM_SURFACE_OFFSET, surface_len);
  memcpy(kind_out, slot + NEXUS_UPSTREAM_KIND_OFFSET, kind_len);
  memcpy(payload_out, slot + NEXUS_UPSTREAM_PAYLOAD_OFFSET, payload_len);
  sequence_after = nexus_upstream_load64(slot, NEXUS_UPSTREAM_SEQUENCE_OFFSET);
  if (sequence_after != expected_sequence ||
      nexus_upstream_load_state_acquire(slot) != NEXUS_UPSTREAM_STATE_READY) {
    nexus_upstream_store_state_release(slot, NEXUS_UPSTREAM_STATE_CONSUMED);
    return -1;
  }
  *logical_channel_out = logical_channel;
  *surface_len_out = surface_len;
  *kind_len_out = kind_len;
  *payload_len_out = payload_len;
  nexus_upstream_store_state_release(slot, NEXUS_UPSTREAM_STATE_CONSUMED);
  return 1;
}
