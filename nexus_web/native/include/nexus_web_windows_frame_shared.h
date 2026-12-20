#ifndef NEXUS_WEB_WINDOWS_FRAME_SHARED_H_
#define NEXUS_WEB_WINDOWS_FRAME_SHARED_H_

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
  NEXUS_WEB_WINDOWS_FRAME_SHARED_MAGIC = 0x4E584653u,  /* NXFS */
  NEXUS_WEB_WINDOWS_FRAME_SHARED_VERSION = 2,
  NEXUS_WEB_WINDOWS_FRAME_SHARED_TEXT_CAPACITY = 4096,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_CAPACITY = 4,
  NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_EMPTY = 0,
  NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_WRITING = 1,
  NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_READY = 2,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_EMPTY = 0,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_PREPARED = 1,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_OFFERED = 2,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_CLAIMED = 3,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_CONSUMED = 4,
  NEXUS_WEB_WINDOWS_FRAME_TOKEN_REVOKED = 5,
};

/* One Helper-process source-handle offer. The descriptor text carries the same
   identity and authenticates it with the per-surface HMAC. The host compares
   every field before atomically claiming `state`; the numeric source handle is
   never a HANDLE in the host process. */
typedef struct NexusWebWindowsFrameHandleToken {
  volatile int32_t state;
  uint32_t helper_pid;
  uint32_t helper_session_id;
  uint32_t host_pid;
  uint32_t ring_slot;
  uint32_t reserved;
  uint64_t helper_creation_time;
  uint64_t generation;
  uint64_t token_sequence;
  uint64_t helper_handle;
} NexusWebWindowsFrameHandleToken;

typedef struct NexusWebWindowsFrameSharedMemory {
  uint32_t magic;
  uint32_t version;
  volatile uint32_t state;
  uint32_t text_length;
  volatile uint64_t sequence;
  NexusWebWindowsFrameHandleToken tokens[NEXUS_WEB_WINDOWS_FRAME_TOKEN_CAPACITY];
  uint8_t reserved[32];
  char text[NEXUS_WEB_WINDOWS_FRAME_SHARED_TEXT_CAPACITY];
} NexusWebWindowsFrameSharedMemory;

#ifdef __cplusplus
}  // extern "C"
#endif

#endif  // NEXUS_WEB_WINDOWS_FRAME_SHARED_H_
