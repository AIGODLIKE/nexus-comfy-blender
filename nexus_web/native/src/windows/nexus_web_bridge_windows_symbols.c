#include "nexus_web_bridge_windows_vk_internal.h"

#include <stdint.h>
#include <string.h>

static void* nexus_bridge_blender_symbol_from_rva(uintptr_t rva) {
  const HMODULE module = GetModuleHandleW(NULL);
  if (module == NULL) {
    return NULL;
  }
  return (void*)((uintptr_t)module + rva);
}

static int nexus_bridge_config_mask_contains(uint32_t mask, uint32_t id) {
  return id != 0u && id <= 31u && (mask & (1u << id)) != 0u;
}

static int nexus_bridge_configure_draw_symbol(NexusBlenderGpuSymbols* symbols,
                                              uint32_t id,
                                              void* address) {
  switch (id) {
    case NEXUS_BLENDER_SYMBOL_GPU_CONTEXT_ACTIVE_GET:
      symbols->context_active_get = (NexusGpuContextActiveGetFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_FRAMEBUFFER_ACTIVE_GET:
      symbols->framebuffer_active_get = (NexusGpuFramebufferActiveGetFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_BLEND:
      symbols->blend = (NexusGpuBlendFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_VERTEX_FORMAT:
      symbols->imm_vertex_format = (NexusImmVertexFormatFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_VERTFORMAT_ATTR_ADD_LEGACY:
      symbols->vertformat_attr_add_legacy = (NexusGpuVertformatAttrAddLegacyFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_BIND_BUILTIN_PROGRAM:
      symbols->imm_bind_builtin_program = (NexusImmBindBuiltinProgramFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_UNBIND_PROGRAM:
      symbols->imm_unbind_program = (NexusImmUnbindProgramFn)address;
      return 1;
    default:
      return 0;
  }
}

static int nexus_bridge_configure_texture_symbol(NexusBlenderGpuSymbols* symbols,
                                                 uint32_t id,
                                                 void* address) {
  switch (id) {
    case NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_CREATE_2D:
      symbols->texture_create_2d = (NexusGpuTextureCreate2dFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_FILTER_MODE:
      symbols->texture_filter_mode = (NexusGpuTextureFilterModeFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_UNBIND:
      symbols->texture_unbind = (NexusGpuTextureUnbindFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_TEXTURE_FREE:
      symbols->texture_free = (NexusGpuTextureFreeFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_BIND_TEXTURE:
      symbols->imm_bind_texture = (NexusImmBindTextureFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_ATTR_2F:
      symbols->imm_attr_2f = (NexusImmAttr2fFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_BEGIN:
      symbols->imm_begin = (NexusImmBeginFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_VERTEX_3F:
      symbols->imm_vertex_3f = (NexusImmVertex3fFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_IMM_END:
      symbols->imm_end = (NexusImmEndFn)address;
      return 1;
    default:
      return 0;
  }
}

static int nexus_bridge_configure_backend_symbol(NexusBlenderGpuSymbols* symbols,
                                                 uint32_t id,
                                                 void* address) {
  switch (id) {
    case NEXUS_BLENDER_SYMBOL_GPU_DEPTH_TEST:
      symbols->depth_test = (NexusGpuDepthTestFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_DEPTH_TEST_GET:
      symbols->depth_test_get = (NexusGpuDepthTestGetFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_GPU_BACKEND_GET:
      symbols->gpu_backend_get = (NexusGpuBackendGetFn)address;
      return 1;
    case NEXUS_BLENDER_SYMBOL_VK_TEXTURE_INIT_SWAPCHAIN:
      symbols->vk_texture_init_swapchain = (NexusVkTextureInitSwapchainFn)address;
      return 1;
    default:
      return 0;
  }
}

static int nexus_bridge_configure_symbol_entry(
    NexusBlenderGpuSymbols* symbols,
    const NexusWebBridgeBlenderSymbolEntry* entry) {
  void* address;
  if (symbols == NULL || entry == NULL || entry->rva == 0u) {
    return 0;
  }
  address = nexus_bridge_blender_symbol_from_rva((uintptr_t)entry->rva);
  if (address == NULL) {
    return 0;
  }
  return nexus_bridge_configure_draw_symbol(symbols, entry->id, address) ||
         nexus_bridge_configure_texture_symbol(symbols, entry->id, address) ||
         nexus_bridge_configure_backend_symbol(symbols, entry->id, address);
}

static int nexus_bridge_configure_offset_entry(
    NexusBlenderGpuOffsets* offsets,
    const NexusWebBridgeBlenderOffsetEntry* entry) {
  if (offsets == NULL || entry == NULL) {
    return 0;
  }
  switch (entry->id) {
    case NEXUS_BLENDER_OFFSET_VK_BACKEND_DEVICE:
      offsets->vk_backend_device = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_DEVICE_PHYSICAL_DEVICE:
      offsets->vk_device_physical_device = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_DEVICE_DEVICE:
      offsets->vk_device_device = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_DEVICE_QUEUE_FAMILY:
      offsets->vk_device_queue_family = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_DEVICE_QUEUE:
      offsets->vk_device_queue = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_DEVICE_QUEUE_MUTEX:
      offsets->vk_device_queue_mutex = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_TEXTURE_DEVICE_FORMAT:
      offsets->vk_texture_device_format = entry->offset;
      return 1;
    case NEXUS_BLENDER_OFFSET_VK_TEXTURE_IMAGE:
      offsets->vk_texture_image = entry->offset;
      return 1;
    default:
      return 0;
  }
}

static int nexus_bridge_configure_constant_entry(
    NexusBlenderGpuConstants* constants,
    const NexusWebBridgeBlenderConstantEntry* entry) {
  if (constants == NULL || entry == NULL || entry->value < 0) {
    return 0;
  }
  switch (entry->id) {
    case NEXUS_BLENDER_CONSTANT_GPU_COMP_F32:
      constants->gpu_comp_f32 = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_FETCH_FLOAT:
      constants->gpu_fetch_float = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_BLEND_NONE:
      constants->gpu_blend_none = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_BLEND_ALPHA_PREMULT:
      constants->gpu_blend_alpha_premult = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_DEPTH_NONE:
      constants->gpu_depth_none = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_SHADER_3D_IMAGE:
      constants->gpu_shader_3d_image = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_PRIM_TRIS:
      constants->gpu_prim_tris = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_TEXTURE_FORMAT_UNORM_8_8_8_8:
      constants->texture_format_unorm_8_8_8_8 = entry->value;
      return 1;
    case NEXUS_BLENDER_CONSTANT_GPU_TEXTURE_USAGE_GENERAL:
      constants->gpu_texture_usage_general = entry->value;
      return 1;
    default:
      return 0;
  }
}

static int nexus_bridge_blender_symbols_complete(
    const NexusBlenderGpuSymbols* symbols) {
  return symbols != NULL && symbols->context_active_get != NULL &&
         symbols->framebuffer_active_get != NULL && symbols->blend != NULL &&
         symbols->imm_vertex_format != NULL &&
         symbols->vertformat_attr_add_legacy != NULL &&
         symbols->imm_bind_builtin_program != NULL &&
         symbols->imm_unbind_program != NULL &&
         symbols->texture_create_2d != NULL &&
         symbols->texture_filter_mode != NULL && symbols->texture_unbind != NULL &&
         symbols->texture_free != NULL && symbols->imm_bind_texture != NULL &&
         symbols->imm_attr_2f != NULL && symbols->imm_begin != NULL &&
         symbols->imm_vertex_3f != NULL && symbols->imm_end != NULL &&
         symbols->depth_test != NULL && symbols->depth_test_get != NULL &&
         symbols->gpu_backend_get != NULL &&
         symbols->vk_texture_init_swapchain != NULL;
}

static int nexus_bridge_blender_config_contract_valid(
    const NexusWebBridgeBlenderSymbolsConfig* config) {
  return config->struct_size == sizeof(NexusWebBridgeBlenderSymbolsConfig) &&
         config->schema_version == NEXUS_WEB_BRIDGE_BLENDER_SYMBOL_SCHEMA_VERSION &&
         config->target_set_id == NEXUS_WEB_BRIDGE_BLENDER_TARGET_SET_ID &&
         config->required_symbol_count == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_SYMBOL_COUNT &&
         config->required_offset_count == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_OFFSET_COUNT &&
         config->required_constant_count == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_CONSTANT_COUNT &&
         config->required_set_hash == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_SET_HASH &&
         config->symbol_count == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_SYMBOL_COUNT &&
         config->offset_count == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_OFFSET_COUNT &&
         config->constant_count == NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_CONSTANT_COUNT &&
         config->symbols != NULL && config->offsets != NULL &&
         config->constants != NULL;
}

static int nexus_bridge_config_masks_complete(uint32_t mask, uint32_t count) {
  uint32_t index;
  for (index = 1; index <= count; ++index) {
    if (!nexus_bridge_config_mask_contains(mask, index)) {
      return 0;
    }
  }
  return 1;
}

static int nexus_bridge_build_symbols(
    const NexusWebBridgeBlenderSymbolsConfig* config,
    NexusBlenderGpuSymbols* symbols,
    char* message,
    uint32_t message_size) {
  uint32_t mask = 0u;
  uint32_t index;
  memset(symbols, 0, sizeof(*symbols));
  for (index = 0; index < config->symbol_count; ++index) {
    const NexusWebBridgeBlenderSymbolEntry* entry = &config->symbols[index];
    if (entry->id == 0u || entry->id > NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_SYMBOL_COUNT ||
        nexus_bridge_config_mask_contains(mask, entry->id) ||
        !nexus_bridge_configure_symbol_entry(symbols, entry)) {
      nexus_bridge_copy_message(message, message_size,
                                "windows Blender symbol entry invalid");
      return 0;
    }
    mask |= 1u << entry->id;
  }
  if (!nexus_bridge_config_masks_complete(
          mask, NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_SYMBOL_COUNT)) {
    nexus_bridge_copy_message(message, message_size,
                              "windows Blender symbol entry missing");
    return 0;
  }
  symbols->available = nexus_bridge_blender_symbols_complete(symbols);
  if (!symbols->available) {
    nexus_bridge_copy_message(message, message_size,
                              "windows Blender symbols incomplete");
    return 0;
  }
  return 1;
}

static int nexus_bridge_build_offsets(
    const NexusWebBridgeBlenderSymbolsConfig* config,
    NexusBlenderGpuOffsets* offsets,
    char* message,
    uint32_t message_size) {
  uint32_t mask = 0u;
  uint32_t index;
  memset(offsets, 0, sizeof(*offsets));
  for (index = 0; index < config->offset_count; ++index) {
    const NexusWebBridgeBlenderOffsetEntry* entry = &config->offsets[index];
    if (entry->id == 0u || entry->id > NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_OFFSET_COUNT ||
        nexus_bridge_config_mask_contains(mask, entry->id) ||
        !nexus_bridge_configure_offset_entry(offsets, entry)) {
      nexus_bridge_copy_message(message, message_size,
                                "windows Blender offset entry invalid");
      return 0;
    }
    mask |= 1u << entry->id;
  }
  if (!nexus_bridge_config_masks_complete(
          mask, NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_OFFSET_COUNT)) {
    nexus_bridge_copy_message(message, message_size,
                              "windows Blender offset entry missing");
    return 0;
  }
  return 1;
}

static int nexus_bridge_build_constants(
    const NexusWebBridgeBlenderSymbolsConfig* config,
    NexusBlenderGpuConstants* constants,
    char* message,
    uint32_t message_size) {
  uint32_t mask = 0u;
  uint32_t index;
  memset(constants, 0, sizeof(*constants));
  for (index = 0; index < config->constant_count; ++index) {
    const NexusWebBridgeBlenderConstantEntry* entry = &config->constants[index];
    if (entry->id == 0u || entry->id > NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_CONSTANT_COUNT ||
        nexus_bridge_config_mask_contains(mask, entry->id) ||
        !nexus_bridge_configure_constant_entry(constants, entry)) {
      nexus_bridge_copy_message(message, message_size,
                                "windows Blender constant entry invalid");
      return 0;
    }
    mask |= 1u << entry->id;
  }
  if (!nexus_bridge_config_masks_complete(
          mask, NEXUS_WEB_BRIDGE_BLENDER_REQUIRED_CONSTANT_COUNT)) {
    nexus_bridge_copy_message(message, message_size,
                              "windows Blender constant entry missing");
    return 0;
  }
  return 1;
}

int nexus_bridge_apply_blender_symbol_config(
    NexusWindowsBlenderConfigState* state,
    const NexusWebBridgeBlenderSymbolsConfig* config,
    char* message,
    uint32_t message_size) {
  NexusBlenderGpuSymbols symbols;
  NexusBlenderGpuOffsets offsets;
  NexusBlenderGpuConstants constants;
  if (config == NULL) {
    nexus_bridge_copy_message(message, message_size,
                              "windows Blender symbol config missing");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (state == NULL || state->symbols == NULL || state->offsets == NULL ||
      state->constants == NULL || state->symbols_configured == NULL ||
      state->backend_mode == NULL || state->slots == NULL) {
    nexus_bridge_copy_message(message, message_size,
                              "windows Blender symbol state unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (!nexus_bridge_current_process_is_blender()) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows Blender symbols require blender.exe process");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (!nexus_bridge_blender_config_contract_valid(config)) {
    nexus_bridge_copy_message(
        message, message_size, "windows Blender symbol config contract mismatch");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (!nexus_bridge_build_symbols(config, &symbols, message, message_size) ||
      !nexus_bridge_build_offsets(config, &offsets, message, message_size) ||
      !nexus_bridge_build_constants(config, &constants, message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (!nexus_bridge_prepare_windows_backend_reconfigure(
          state->symbols->texture_free, state->slots, state->slot_count,
          message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (*state->backend_mode == NEXUS_WINDOWS_BACKEND_OPENGL) {
    if (nexus_bridge_gl_shutdown_pending()) {
      nexus_bridge_copy_message(message, message_size, "windows GL viewport cleanup pending");
      return NEXUS_WEB_BRIDGE_STATUS_ERROR;
    }
    (void)nexus_bridge_gl_finish_shutdown();
  }
  *state->symbols = symbols;
  *state->offsets = offsets;
  *state->constants = constants;
  *state->symbols_configured = 1;
  *state->backend_mode = NEXUS_WINDOWS_BACKEND_VULKAN;
  nexus_bridge_copy_message(message, message_size,
                            "windows Blender symbols configured");
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}
