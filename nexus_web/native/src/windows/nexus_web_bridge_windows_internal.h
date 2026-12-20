#ifndef NEXUS_WEB_BRIDGE_WINDOWS_INTERNAL_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_INTERNAL_H_

#include "../common/nexus_web_present_rect.h"
#include "../../include/nexus_web_bridge.h"
#include "../../include/nexus_web_bridge_contract.h"
#include "../../include/nexus_web_windows_frame_shared.h"

#include <stdint.h>
#include <wchar.h>

#include <windows.h>

#ifdef __cplusplus
extern "C" {
#endif

enum {
  NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS = 8,
  NEXUS_WEB_BRIDGE_STATUS_OK = 0,
  NEXUS_WEB_BRIDGE_STATUS_ERROR = 1,
  NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED = 2,
  /* HMAC-SHA256 frame key length. The host derives a per-slot-session key
     HMAC(frame_master_key, "<surface_id>:<epoch>") and hands it to the slot in
     process memory via the ABI frame_auth_token field; it is never written to
     disk or helper control messages. */
  NEXUS_WEB_BRIDGE_FRAME_KEY_SIZE = 32,
  /* Upper bound on the cross-process shared-texture ring the producer cycles
     through. The helper rings a smaller number (triple buffering); this only
     bounds the per-slot import cache array, so it must be >= the producer ring
     size. Each ring index is imported into Vulkan once per generation and then
     reused, replacing the previous per-frame import/free churn. */
  NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX = 4,
  NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX = 4,
  /* Capacity of the frame descriptor read buffer and the per-slot cached copy of
     the last imported descriptor. Shared by the stack read buffers and the slot
     cache so the two never drift apart. The descriptor is a few hundred bytes;
     this is an ample ceiling, and any shared-memory descriptor that reaches the
     ceiling is treated as over-long and rejected. */
  NEXUS_WEB_BRIDGE_WINDOWS_FRAME_TEXT_SIZE =
      NEXUS_WEB_WINDOWS_FRAME_SHARED_TEXT_CAPACITY,
};

/* Active GPU backend the bridge drives in this process. One Blender process has
   exactly one backend; the value gates which import/draw path runs and which
   per-slot resources the cleanup path must free. UNSET fails closed. */
enum {
  NEXUS_WINDOWS_BACKEND_UNSET = 0,
  NEXUS_WINDOWS_BACKEND_VULKAN = 1,
  NEXUS_WINDOWS_BACKEND_OPENGL = 2,
};

enum {
  NEXUS_BLENDER_CONSTANT_GPU_COMP_F32 = 1,
  NEXUS_BLENDER_CONSTANT_GPU_FETCH_FLOAT = 2,
  NEXUS_BLENDER_CONSTANT_GPU_BLEND_NONE = 3,
  NEXUS_BLENDER_CONSTANT_GPU_DEPTH_NONE = 4,
  NEXUS_BLENDER_CONSTANT_GPU_SHADER_3D_IMAGE = 5,
  NEXUS_BLENDER_CONSTANT_GPU_PRIM_TRIS = 6,
  NEXUS_BLENDER_CONSTANT_TEXTURE_FORMAT_UNORM_8_8_8_8 = 7,
  NEXUS_BLENDER_CONSTANT_GPU_TEXTURE_USAGE_GENERAL = 8,
  NEXUS_BLENDER_CONSTANT_GPU_BLEND_ALPHA_PREMULT = 9,
};

enum {
  NEXUS_BLENDER_OFFSET_VK_BACKEND_DEVICE = 1,
  NEXUS_BLENDER_OFFSET_VK_DEVICE_PHYSICAL_DEVICE = 2,
  NEXUS_BLENDER_OFFSET_VK_DEVICE_DEVICE = 3,
  NEXUS_BLENDER_OFFSET_VK_DEVICE_QUEUE_FAMILY = 4,
  NEXUS_BLENDER_OFFSET_VK_DEVICE_QUEUE = 5,
  NEXUS_BLENDER_OFFSET_VK_TEXTURE_DEVICE_FORMAT = 6,
  NEXUS_BLENDER_OFFSET_VK_TEXTURE_IMAGE = 7,
  NEXUS_BLENDER_OFFSET_VK_DEVICE_QUEUE_MUTEX = 8,
};

typedef struct NexusBlenderStringRef {
  const char* data;
  int64_t size;
} NexusBlenderStringRef;

typedef struct NexusBlenderGpuOffsets {
  uint32_t vk_backend_device;
  uint32_t vk_device_physical_device;
  uint32_t vk_device_device;
  uint32_t vk_device_queue_family;
  uint32_t vk_device_queue;
  uint32_t vk_device_queue_mutex;
  uint32_t vk_texture_device_format;
  uint32_t vk_texture_image;
} NexusBlenderGpuOffsets;

typedef struct NexusBlenderGpuConstants {
  int gpu_comp_f32;
  int gpu_fetch_float;
  int gpu_blend_none;
  int gpu_blend_alpha_premult;
  int gpu_depth_none;
  int gpu_shader_3d_image;
  int gpu_prim_tris;
  int texture_format_unorm_8_8_8_8;
  int gpu_texture_usage_general;
} NexusBlenderGpuConstants;

/* One reused import of a producer ring texture. The producer keeps a stable
   shared texture per ring index for the lifetime of a generation, so we import
   it into Vulkan once (vkCreateImage + vkAllocateMemory + vkBindImageMemory) and
   reuse the VkImage/VkDeviceMemory for every later frame that lands on the same
   index. Handles are stored opaquely (cast through uintptr_t in the .c) so this
   header stays free of the Vulkan include. image == 0 means the index is empty
   for the current generation and must be imported on first use. */
typedef struct NexusWindowsRingImport {
  uint64_t image;   /* VkImage */
  uint64_t memory;  /* VkDeviceMemory backing `image` */
  uint64_t source_handle; /* host-owned generation handle for safe re-import */
} NexusWindowsRingImport;

/* A Helper token is consumed exactly once, but importing the duplicated host
   handle may fail transiently. Keep that host-owned handle outside either GPU
   backend until a complete ring entry commits, so retry never depends on
   replaying a remote token. The full signed source identity prevents a local
   handle retained for one token from being reused for another generation or
   Helper incarnation. */
typedef struct NexusWindowsPendingFrameSource {
  uint64_t source_handle;
  uint64_t helper_creation_time;
  uint64_t generation;
  uint64_t token_sequence;
  uint64_t helper_source_handle;
  uint32_t helper_pid;
  uint32_t helper_session_id;
  uint32_t host_pid;
  uint32_t ring_slot;
} NexusWindowsPendingFrameSource;

typedef struct NexusWindowsVkCopyWork {
  uint64_t command_pool;    /* VkCommandPool */
  uint64_t command_buffer;  /* VkCommandBuffer */
  uint64_t fence;           /* VkFence signaled when this copy submit retires */
  uint32_t in_flight;       /* non-zero after a successful submit until waited */
} NexusWindowsVkCopyWork;

/* One reused import of a producer ring texture on the OpenGL path. Mirrors the
   Vulkan ring but holds GL/D3D handles instead. The shared D3D11 texture opened
   via OpenSharedResource1 and its keyed mutex are kept alive for the whole
   generation because the cross-process sync (key=0) runs through that mutex on
   every sample. `gl_texture` is the sampleable GL texture; exactly one of
   `gl_memory` (EXT_memory_object path) or `interop_object` (NV_DX_interop path)
   is non-zero, which also tells the cleanup path how to release it. All handles
   are stored opaquely so this header stays free of the D3D11/GL includes. An
   all-zero entry is empty for the current generation. */
typedef struct NexusWindowsGlRingImport {
  uint64_t source_handle;  /* host-owned generation handle */
  uint64_t d3d_texture;     /* ID3D11Texture2D* from OpenSharedResource1 */
  uint64_t keyed_mutex;     /* IDXGIKeyedMutex* (key 0) guarding cross-process access */
  uint64_t interop_device;  /* HANDLE from wglDXOpenDeviceNV, owned by this entry */
  uint64_t interop_object;  /* HANDLE from wglDXRegisterObjectNV (NV path) else 0 */
  uint64_t pending_sync;    /* GLsync fence guarding delayed keyed-mutex release */
  uint32_t gl_texture;      /* GLuint sampleable texture */
  uint32_t gl_memory;       /* GLuint memory object (EXT path) else 0 */
  uint64_t gl_context;      /* creating HGLRC identity */
  uint32_t keyed_mutex_held;
  uint32_t interop_locked;
  uint32_t poisoned;
} NexusWindowsGlRingImport;

typedef struct NexusWindowsCefGpuSlot {
  NexusPresentRect presentation;
  HANDLE frame_shared_mapping;
  NexusWebWindowsFrameSharedMemory* frame_shared_memory;
  void* texture;
  uint32_t width;
  uint32_t height;
  uint64_t frame;
  char source_id[1024];
  /* Per-surface frame key (raw bytes) used to verify each frame descriptor's
     frame_mac. Length 0 means no key was supplied; the import path then rejects
     every frame because a Windows frame slot cannot authenticate without it. */
  uint8_t frame_key[NEXUS_WEB_BRIDGE_FRAME_KEY_SIZE];
  uint32_t frame_key_len;
  /* Producer texture generation currently imported into `ring`. A new
     generation (producer rebuilt its ring on a size/format change) invalidates
     every cached import; 0 means nothing is imported yet. */
  uint64_t imported_generation;
  uint64_t texture_generation;
  /* Cached Blender VkDevice (opaque) used to free `ring` imports during teardown
     outside a draw, where the Blender GPU symbols are not available. */
  uint64_t vk_physical_device;
  uint64_t vk_device;
  uint64_t vk_context_queue;
  uint64_t vk_context_queue_mutex;
  uint64_t vk_backend_identity;
  uint32_t vk_context_queue_family;
  uint32_t vk_copy_queue_family;
  uint32_t vk_copy_queue_family_valid;
  uint32_t vk_copy_next;
  /* Terminal Vulkan states are explicit. `vk_last_result` is diagnostic only;
     it never decides whether a slot is drawable by itself. */
  uint32_t vk_device_lost_terminal;
  uint32_t vk_device_lifetime_unknown;
  uint32_t vk_sync_terminal;
  int32_t vk_last_result;
  NexusWindowsVkCopyWork vk_copy[NEXUS_WEB_BRIDGE_WINDOWS_VK_COPY_RING_MAX];
  NexusWindowsRingImport ring[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX];
  NexusWindowsPendingFrameSource
      pending_sources[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX];
  /* OpenGL backend state, mutually exclusive with the Vulkan `texture`/`ring`
     fields above and selected by `backend`. The raw GL path never allocates a
     Blender GPUTexture, so `texture` stays NULL and these hold the imported
     shared textures instead. Cleanup branches on `backend` so a GL handle is
     never freed as a GPUTexture or VkImage. `width`/`height`/`frame`/
     `imported_generation`/`source_id` above are shared with the GL path. */
  uint32_t backend;             /* NexusWindowsBackendMode */
  uint32_t retiring;            /* stop requested; cleanup may still be pending */
  uint32_t source_token_terminal;
  uint32_t gl_swizzle_bgra;     /* 1 when the source DXGI format is BGRA */
  uint32_t gl_decode_srgb;      /* 1 when the source DXGI format is *_SRGB (29/91) */
  int32_t gl_last_ring_slot;    /* ring index of the latest GL import, -1 if none */
  uint64_t gl_context;          /* HGLRC that owns this slot's GL names */
  NexusWindowsGlRingImport gl_ring[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX];
  /* Byte-for-byte copy of the last frame descriptor that passed verification and
     imported successfully, plus its exact length (0 = none). The draw path
     short-circuits the verify/parse/import work when a freshly read descriptor
     matches this exactly: identical bytes deterministically describe the same
     already-imported frame, so redoing the work would yield the same result. The
     compare is memcmp over the exact length, never strcmp, so an embedded NUL
     cannot truncate the comparison into a forged match. */
  char last_frame_text[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_TEXT_SIZE];
  uint32_t last_frame_text_len;
} NexusWindowsCefGpuSlot;

typedef void (*NexusBridgeGpuTextureFreeFn)(void* texture);

NexusWindowsCefGpuSlot* nexus_bridge_windows_gpu_slots(void);
NexusBridgeGpuTextureFreeFn nexus_bridge_windows_texture_free(void);
int nexus_bridge_current_process_is_blender(void);

void nexus_bridge_copy_message(char* target, uint32_t target_size, const char* message);
void nexus_bridge_format_message(char* target, uint32_t target_size, const char* format, ...);
const char* nexus_bridge_find_value(const char* text, const char* key);
void nexus_bridge_close_handle(HANDLE* handle);
int nexus_bridge_create_shared_frame_channel_candidate(
    const wchar_t* mapping_name,
    HANDLE* out_mapping,
    void** out_view);
int nexus_bridge_shared_frame_channel_from_slot_config(const NexusWebBridgeSlotStartConfig* config,
                                                       NexusWindowsCefGpuSlot* slot);
void nexus_bridge_initialize_shared_frame_channel(
    NexusWindowsCefGpuSlot* slot);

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
    uint32_t* payload_len_out);

/* Decode the hex per-surface frame key from config->frame_auth_token into
   key (capacity key_cap). On success sets *key_len and returns 1. Returns 0
   when the field is absent/empty or not a valid hex key of the expected size. */
int nexus_bridge_frame_key_from_slot_config(const NexusWebBridgeSlotStartConfig* config,
                                            uint8_t* key,
                                            uint32_t key_cap,
                                            uint32_t* key_len);

/* Verify the frame_mac line of a frame descriptor against the slot's frame key.
   Returns 1 when the key is present and HMAC(frame_key, body) matches the
   descriptor's frame_mac; 0 otherwise (missing key, missing/short field, or
   mismatch). body is every byte preceding the trailing "frame_mac=" line. */
int nexus_bridge_verify_frame_mac(const NexusWindowsCefGpuSlot* slot,
                                  const char* frame_text);

/* Read the slot's shared-memory frame descriptor into target (NUL-terminated).
   On success sets *out_len (may be NULL) to the exact byte count and returns 1.
   Fails closed when the writer is mid-publish, the shared header is invalid, or
   the descriptor is too large. */
int nexus_bridge_read_frame_descriptor(const NexusWindowsCefGpuSlot* slot,
                                       char* target,
                                       uint32_t target_size,
                                       uint32_t* out_len);

/* Static-frame short-circuit: returns 1 when frame_text (length frame_text_len)
   is byte-identical to the slot's cached last-imported descriptor. Uses memcmp
   over the exact length so an embedded NUL cannot forge a match. */
int nexus_bridge_frame_text_matches_cache(const NexusWindowsCefGpuSlot* slot,
                                          const char* frame_text,
                                          uint32_t frame_text_len);

/* Store frame_text (length frame_text_len) as the slot's last-imported
   descriptor, to be matched by the short-circuit above. An empty or over-long
   length drops the cache (length 0) so the next draw re-verifies rather than
   matching a truncated copy. */
void nexus_bridge_frame_cache_store(NexusWindowsCefGpuSlot* slot,
                                    const char* frame_text,
                                    uint32_t frame_text_len);
int nexus_bridge_widen_ascii(const char* source, wchar_t* target, uint32_t target_count);
uint64_t nexus_bridge_parse_u64(const char* value);
int nexus_bridge_parse_u32_auto(const char* value, uint32_t* target);

/* HMAC-SHA256 over [message, message+message_len) keyed by [key, key+key_len).
   Writes a 64-char lowercase hex digest plus a NUL into out_hex (needs >=65).
   Returns 1 on success, 0 on failure. Byte-identical with the helper writer. */
int nexus_bridge_hmac_sha256_hex(const uint8_t* key,
                                 uint32_t key_len,
                                 const char* message,
                                 uint32_t message_len,
                                 char* out_hex,
                                 uint32_t out_size);
int nexus_bridge_hmac_sha256_digest(void* algorithm,
                                    const uint8_t* key,
                                    uint32_t key_len,
                                    const char* message,
                                    uint32_t message_len,
                                    uint8_t* digest,
                                    uint32_t digest_size);
/* Claim one authenticated Helper source-handle token and duplicate it into this
   process. The token is always finalized as CONSUMED after the duplication
   attempt; on success out_handle is the caller's unique local HANDLE. */
int nexus_bridge_claim_frame_source_handle(NexusWindowsCefGpuSlot* slot,
                                           const char* frame_text,
                                           uint64_t generation,
                                           uint32_t ring_slot,
                                           HANDLE* out_handle,
                                           char* message,
                                           uint32_t message_size);
/* Complete the identity half of an OFFERED -> CLAIMED transaction. The helper
   cannot mutate a live CLAIMED token, so the post-CAS snapshot is authoritative.
   A mismatched token is returned to OFFERED when ownership is still ours. */
int nexus_bridge_finalize_claimed_frame_token(
    NexusWebWindowsFrameHandleToken* token,
    const NexusWebWindowsFrameHandleToken* expected,
    NexusWebWindowsFrameHandleToken* out_claimed,
    int* out_reoffered);
/* Ensure that this signed frame identity has one host-owned source handle in
   the slot's pending owner. adopted_handle, when non-NULL, transfers an already
   duplicated local handle (for example across a Vulkan device transition).
   out_handle is borrowed and remains owned by the pending entry. */
int nexus_bridge_prepare_pending_frame_source_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot,
    HANDLE adopted_handle,
    HANDLE* out_handle,
    char* message,
    uint32_t message_size);
/* Prepare the pending owner, then duplicate a borrowed handle for one GPU
   import attempt. adopted_handle always transfers to the pending owner. Returns
   a bridge status so terminal remote-token failure stays classified here. */
int nexus_bridge_open_pending_frame_import_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot,
    HANDLE adopted_handle,
    HANDLE* out_import_handle,
    char* message,
    uint32_t message_size);
/* Transfer the matching pending local handle into a fully built backend entry.
   Returns NULL if the signed identity no longer matches. */
HANDLE nexus_bridge_take_pending_frame_source_handle(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    uint64_t generation,
    uint32_t ring_slot);
void nexus_bridge_release_pending_frame_sources(
    NexusWindowsCefGpuSlot* slot);

/* Release the HMAC algorithm provider that nexus_bridge_hmac_sha256_hex opens
   lazily and caches (opening it is comparatively expensive, so it is reused
   across frames). Called at bridge shutdown; it reopens on next use. */
void nexus_bridge_hmac_release_provider(void);

/* Decode an ASCII hex string into out (capacity out_size). On success sets
   *out_len to the byte count and returns 1; returns 0 on malformed input. */
int nexus_bridge_decode_hex(const char* hex,
                            uint8_t* out,
                            uint32_t out_size,
                            uint32_t* out_len);

int nexus_bridge_release_windows_cef_gpu_slot_texture(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slot);
int nexus_bridge_clear_windows_cef_gpu_slot(NexusBridgeGpuTextureFreeFn texture_free,
                                             NexusWindowsCefGpuSlot* slot);
int nexus_bridge_clear_windows_cef_gpu_slot_status(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slot);
int nexus_bridge_prepare_windows_backend_reconfigure(
    NexusBridgeGpuTextureFreeFn texture_free,
    NexusWindowsCefGpuSlot* slots,
    uint32_t slot_count,
    char* message,
    uint32_t message_size);
int nexus_bridge_validate_windows_cef_gpu_slot_draw(
    const NexusWindowsCefGpuSlot* slot,
    uint32_t backend,
    NexusWebBridgeFrameResult* result);
int nexus_bridge_prepare_windows_cef_gpu_slot_candidate(
    const NexusWebBridgeSlotStartConfig* config,
    uint32_t backend,
    NexusWindowsCefGpuSlot* candidate,
    char* message,
    uint32_t message_size);

/* Free every cached ring import (VkImage/VkDeviceMemory) for this slot using the
   cached VkDevice and reset the import generation. Defined in the Vulkan
   translation unit; a no-op when nothing has been imported. Safe to call during
   teardown outside a draw. */
int nexus_bridge_release_windows_cef_gpu_slot_ring(NexusWindowsCefGpuSlot* slot);
int nexus_bridge_wait_windows_cef_gpu_slot_vk_copy(NexusWindowsCefGpuSlot* slot);
int nexus_bridge_release_windows_cef_gpu_slot_vk_copy_state(NexusWindowsCefGpuSlot* slot);
void nexus_bridge_record_vk_result(NexusWindowsCefGpuSlot* slot,
                                   int32_t result);
int nexus_bridge_prepare_vk_copy_work(
    NexusWindowsCefGpuSlot* slot,
    uint64_t device,
    uint32_t queue_family,
    NexusWindowsVkCopyWork** out_work,
    int32_t* out_vk_result);
int nexus_bridge_validate_vk_frame_order(
    const NexusWindowsCefGpuSlot* slot,
    uint64_t device,
    int context_changed,
    uint64_t frame,
    const char* source_id,
    const char* surface_id,
    char* message,
    uint32_t message_size,
    int* terminal_status);
int nexus_bridge_submit_blender_queue(uint64_t mutex,
                                      uint64_t queue,
                                      const void* submit_info,
                                      uint64_t fence);

/* One process-wide cursor lease may own one top-level Blender HWND at a time.
   Both HWND and HCURSOR are borrowed; the caller must release before destroying
   an owned custom cursor. These functions are restricted to the HWND thread. */
int nexus_bridge_windows_cursor_apply(uint64_t window_handle,
                                      uint64_t cursor_handle);
int nexus_bridge_windows_cursor_release(void);

/* OpenGL backend (raw GL zero-copy path). Defined in the GL translation unit.
   `nexus_bridge_gl_draw_slot` imports the current frame's shared texture by
   (generation, ring_slot) and draws it with a self-contained GL program; it
   fills the three stage statuses and returns the overall status. Identity and
   monotonicity checks reuse the backend-agnostic frame helpers. The release and
   shutdown entry points free GL/D3D resources, deferring to the next draw when
   no GL context is current (GL deletes are only legal on the draw thread). */
int nexus_bridge_fill_clipped_quad(float* vertices,
                                   const NexusWindowsCefGpuSlot* slot,
                                   int32_t x, int32_t y,
                                   int32_t width, int32_t height);
int nexus_bridge_gl_draw_slot(NexusWindowsCefGpuSlot* slot,
                              int32_t x,
                              int32_t y,
                              int32_t width,
                              int32_t height,
                              int* receive_status,
                              int* import_status,
                              int* draw_status,
                              char* message,
                              uint32_t message_size);
/* Return a NexusWebBridgeTeardownStatus. A full GL garbage owner means no later
   retry can make progress without first transferring the current slot, so that
   capacity failure is terminal rather than an unbounded pending teardown. */
int nexus_bridge_gl_release_slot(NexusWindowsCefGpuSlot* slot);
int nexus_bridge_gl_shutdown(void);
int nexus_bridge_gl_finish_shutdown(void);
int nexus_bridge_gl_waits_for_owner(void);
int nexus_bridge_gl_shutdown_pending(void);

#ifdef __cplusplus
}
#endif

#endif  /* NEXUS_WEB_BRIDGE_WINDOWS_INTERNAL_H_ */
