#ifndef NEXUS_WEB_BRIDGE_WINDOWS_VK_INTERNAL_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_VK_INTERNAL_H_

#ifndef VK_USE_PLATFORM_WIN32_KHR
#define VK_USE_PLATFORM_WIN32_KHR
#endif

#include "nexus_web_bridge_windows_internal.h"

#include <vulkan/vulkan.h>

typedef void* (*NexusGpuContextActiveGetFn)(void);
typedef void* (*NexusGpuFramebufferActiveGetFn)(void);
typedef void (*NexusGpuBlendFn)(int blend);
typedef void* (*NexusImmVertexFormatFn)(void);
typedef uint32_t (*NexusGpuVertformatAttrAddLegacyFn)(
    void* format, NexusBlenderStringRef name, int comp_type, uint32_t comp_len, int fetch_mode);
typedef void (*NexusImmBindBuiltinProgramFn)(int shader_id);
typedef void (*NexusImmUnbindProgramFn)(void);
typedef void* (*NexusGpuTextureCreate2dFn)(const char* name,
                                           int width,
                                           int height,
                                           int mip_len,
                                           int texture_format,
                                           int usage,
                                           const float* data);
typedef void (*NexusGpuTextureFilterModeFn)(void* texture, int use_filter);
typedef void (*NexusGpuTextureUnbindFn)(void* texture);
typedef void (*NexusGpuTextureFreeFn)(void* texture);
typedef void (*NexusImmBindTextureFn)(const char* name, void* texture);
typedef void (*NexusImmAttr2fFn)(uint32_t attr_id, float x, float y);
typedef void (*NexusImmBeginFn)(int primitive_type, uint32_t vertex_len);
typedef void (*NexusImmVertex3fFn)(uint32_t attr_id, float x, float y, float z);
typedef void (*NexusImmEndFn)(void);
typedef void (*NexusGpuDepthTestFn)(int depth_test);
typedef int (*NexusGpuDepthTestGetFn)(void);
typedef void* (*NexusGpuBackendGetFn)(void);
/* Not invoked at runtime; its RVA is the disassembly anchor the PDB extractor
   traces to resolve the VKTexture image/format offsets. Kept in the contract so
   the extracted set stays symmetric with the resolver's required anchor. */
typedef void (*NexusVkTextureInitSwapchainFn)(void* texture, VkImage image, int texture_format);

enum {
  NEXUS_BLENDER_SYMBOL_GPU_CONTEXT_ACTIVE_GET = 1,
  NEXUS_BLENDER_SYMBOL_GPU_FRAMEBUFFER_ACTIVE_GET = 2,
  NEXUS_BLENDER_SYMBOL_GPU_BLEND = 3,
  NEXUS_BLENDER_SYMBOL_IMM_VERTEX_FORMAT = 4,
  NEXUS_BLENDER_SYMBOL_GPU_VERTFORMAT_ATTR_ADD_LEGACY = 5,
  NEXUS_BLENDER_SYMBOL_IMM_BIND_BUILTIN_PROGRAM = 6,
  NEXUS_BLENDER_SYMBOL_IMM_UNBIND_PROGRAM = 7,
  NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_CREATE_2D = 8,
  NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_FILTER_MODE = 9,
  NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_UNBIND = 10,
  NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_FREE = 11,
  NEXUS_BLENDER_SYMBOL_IMM_BIND_TEXTURE = 12,
  NEXUS_BLENDER_SYMBOL_IMM_ATTR_2F = 13,
  NEXUS_BLENDER_SYMBOL_IMM_BEGIN = 14,
  NEXUS_BLENDER_SYMBOL_IMM_VERTEX_3F = 15,
  NEXUS_BLENDER_SYMBOL_IMM_END = 16,
  NEXUS_BLENDER_SYMBOL_GPU_DEPTH_TEST = 17,
  NEXUS_BLENDER_SYMBOL_GPU_DEPTH_TEST_GET = 18,
  NEXUS_BLENDER_SYMBOL_GPU_BACKEND_GET = 19,
  NEXUS_BLENDER_SYMBOL_VK_TEXTURE_INIT_SWAPCHAIN = 20,
};

typedef struct NexusBlenderGpuSymbols {
  int available;
  NexusGpuContextActiveGetFn context_active_get;
  NexusGpuFramebufferActiveGetFn framebuffer_active_get;
  NexusGpuBlendFn blend;
  NexusImmVertexFormatFn imm_vertex_format;
  NexusGpuVertformatAttrAddLegacyFn vertformat_attr_add_legacy;
  NexusImmBindBuiltinProgramFn imm_bind_builtin_program;
  NexusImmUnbindProgramFn imm_unbind_program;
  NexusGpuTextureCreate2dFn texture_create_2d;
  NexusGpuTextureFilterModeFn texture_filter_mode;
  NexusGpuTextureUnbindFn texture_unbind;
  NexusGpuTextureFreeFn texture_free;
  NexusImmBindTextureFn imm_bind_texture;
  NexusImmAttr2fFn imm_attr_2f;
  NexusImmBeginFn imm_begin;
  NexusImmVertex3fFn imm_vertex_3f;
  NexusImmEndFn imm_end;
  NexusGpuDepthTestFn depth_test;
  NexusGpuDepthTestGetFn depth_test_get;
  NexusGpuBackendGetFn gpu_backend_get;
  NexusVkTextureInitSwapchainFn vk_texture_init_swapchain;
} NexusBlenderGpuSymbols;

typedef struct NexusWindowsBlenderConfigState {
  NexusBlenderGpuSymbols* symbols;
  NexusBlenderGpuOffsets* offsets;
  NexusBlenderGpuConstants* constants;
  int* symbols_configured;
  int* backend_mode;
  NexusWindowsCefGpuSlot* slots;
  uint32_t slot_count;
} NexusWindowsBlenderConfigState;

typedef struct NexusBridgeVkCopyRequest {
  uint64_t physical_device;
  uint64_t device;
  NexusWindowsCefGpuSlot* slot;
  uint32_t queue_family;
  uint64_t queue;
  uint64_t queue_mutex;
  uint64_t source_memory;
  uint64_t source_image;
  int source_format;
  uint64_t target_image;
  int target_format;
  int target_old_layout;
  uint32_t width;
  uint32_t height;
} NexusBridgeVkCopyRequest;

#ifdef __cplusplus
extern "C" {
#endif

int nexus_bridge_apply_blender_symbol_config(
    NexusWindowsBlenderConfigState* state,
    const NexusWebBridgeBlenderSymbolsConfig* config,
    char* message,
    uint32_t message_size);

int nexus_bridge_import_d3d11_frame_to_vk_texture(
    const NexusBlenderGpuSymbols* symbols,
    const NexusBlenderGpuOffsets* offsets,
    const NexusBlenderGpuConstants* constants,
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    char* message,
    uint32_t message_size);

int nexus_bridge_vk_can_draw_committed_texture(
    const NexusBlenderGpuSymbols* symbols,
    const NexusBlenderGpuOffsets* offsets,
    const NexusWindowsCefGpuSlot* slot);

int nexus_bridge_vk_copy_imported_image_to_texture(
    const NexusBridgeVkCopyRequest* request,
    int32_t* out_vk_result);

int nexus_bridge_vk_validate_external_image_support(
    uint64_t physical_device,
    int format,
    uint32_t width,
    uint32_t height,
    char* message,
    uint32_t message_size);

int nexus_bridge_vk_import_external_image(uint64_t physical_device,
                                          uint64_t device,
                                          int format,
                                          uint32_t width,
                                          uint32_t height,
                                          HANDLE local_handle,
                                          NexusWindowsRingImport* out_import,
                                          char* message,
                                          uint32_t message_size,
                                          int32_t* out_vk_result);

int32_t nexus_bridge_vk_create_copy_work(uint64_t device,
                                         uint32_t queue_family,
                                         NexusWindowsVkCopyWork* out_work);

void nexus_bridge_vk_destroy_copy_work(uint64_t device,
                                       NexusWindowsVkCopyWork* work);

typedef int (*NexusBridgeVkCandidateCopyFn)(void* context,
                                            uint64_t target_image,
                                            int target_format);

int nexus_bridge_vk_build_and_commit_candidate_texture(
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
    uint32_t message_size);

int nexus_bridge_vk_prepare_device_transition(
    NexusWindowsCefGpuSlot* slot,
    uint64_t new_physical_device,
    uint64_t new_device,
    uint32_t new_queue_family,
    uint64_t new_queue,
    uint64_t new_queue_mutex,
    uint64_t new_backend_identity,
    char* message,
    uint32_t message_size);

#ifdef __cplusplus
}
#endif

#endif  /* NEXUS_WEB_BRIDGE_WINDOWS_VK_INTERNAL_H_ */
