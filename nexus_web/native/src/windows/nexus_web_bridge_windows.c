#if defined(_WIN32)
#define NEXUS_WEB_BRIDGE_API __declspec(dllexport)
#else
#define NEXUS_WEB_BRIDGE_API
#endif

#include "nexus_web_bridge_windows_vk_internal.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

static NexusBlenderGpuSymbols g_blender_gpu_symbols;
static NexusBlenderGpuOffsets g_blender_gpu_offsets;
static NexusBlenderGpuConstants g_blender_gpu_constants;
static int g_blender_gpu_symbols_configured = 0;
/* Active GPU backend selected by Python at load time. Vulkan is configured
   implicitly by a successful Blender symbol config; OpenGL is configured
   explicitly and needs no Blender symbols (the GL path is raw GL). UNSET fails
   closed so probe/slot operations refuse until a backend is chosen. */
static int g_windows_backend_mode = NEXUS_WINDOWS_BACKEND_UNSET;
static NexusWindowsCefGpuSlot g_windows_cef_gpu_slots[NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS];

NexusWindowsCefGpuSlot* nexus_bridge_windows_gpu_slots(void) {
  return g_windows_cef_gpu_slots;
}
NexusBridgeGpuTextureFreeFn nexus_bridge_windows_texture_free(void) {
  return g_blender_gpu_symbols.texture_free;
}

static int nexus_bridge_backend_ready(void) {
#if defined(_WIN32)
  if (g_windows_backend_mode == NEXUS_WINDOWS_BACKEND_VULKAN) {
    return g_blender_gpu_symbols_configured && g_blender_gpu_symbols.available;
  }
  if (g_windows_backend_mode == NEXUS_WINDOWS_BACKEND_OPENGL) {
    return 1;
  }
#endif
  return 0;
}

static int nexus_bridge_draw_existing_gpu_texture(const NexusBlenderGpuSymbols* symbols,
                                                  const NexusWindowsCefGpuSlot* slot,
                                                  int32_t x,
                                                  int32_t y,
                                                  int32_t width,
                                                  int32_t height,
                                                  char* message,
                                                  uint32_t message_size);
static int nexus_bridge_draw_cached_cef_gpu_texture(const NexusBlenderGpuSymbols* symbols,
                                                    NexusWindowsCefGpuSlot* slot,
                                                    const char* reason,
                                                    int32_t x,
                                                    int32_t y,
                                                    int32_t width,
                                                    int32_t height,
                                                    char* message,
                                                    uint32_t message_size);

static int nexus_bridge_vk_slot_drawable(
    const NexusWindowsCefGpuSlot* slot) {
  return nexus_bridge_vk_can_draw_committed_texture(
      &g_blender_gpu_symbols, &g_blender_gpu_offsets, slot);
}

static int nexus_bridge_draw_cef_gpu_import_texture(int32_t x,
                                                    int32_t y,
                                                    int32_t width,
                                                    int32_t height,
                                                    NexusWindowsCefGpuSlot* slot,
                                                    int* receive_status,
                                                    int* import_status_out,
                                                    int* draw_status_out,
                                                    char* message,
                                                    uint32_t message_size) {
  const NexusBlenderGpuSymbols* symbols = &g_blender_gpu_symbols;
  char frame_text[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_TEXT_SIZE];
  uint32_t frame_text_len = 0;
  int import_status;
  /* Each stage reports its own status so callers can distinguish a receive
     failure from an import failure from a draw failure. A drop that still
     paints the cached texture keeps the screen stable but must surface the
     real failure as the overall status instead of masking it as OK. */
  *receive_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  *import_status_out = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  *draw_status_out = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  if (!symbols->available) {
    nexus_bridge_copy_message(message, message_size, "windows internal GPU symbols unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (symbols->context_active_get() == NULL || symbols->framebuffer_active_get() == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows internal GPU context unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (slot == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows CEF GPU slot unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!nexus_bridge_read_frame_descriptor(slot, frame_text, (uint32_t)sizeof(frame_text), &frame_text_len)) {
    if (nexus_bridge_vk_slot_drawable(slot)) {
      *draw_status_out = nexus_bridge_draw_cached_cef_gpu_texture(
          symbols,
          slot,
          "windows CEF frame descriptor unavailable; drew cached GPU texture",
          x,
          y,
          width,
          height,
          message,
          message_size);
      return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
    nexus_bridge_copy_message(message, message_size, "windows CEF frame descriptor unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  *receive_status = NEXUS_WEB_BRIDGE_STATUS_OK;
  /* Static-frame short-circuit: a descriptor byte-identical to the last imported
     one is the same already-verified frame, so skip re-verify/parse/import and
     redraw the cached Blender texture. Sound by determinism, not by trusting the
     bytes: identical input through the same pipeline yields the same result, and
     this exact descriptor was already authenticated and imported. */
  if (nexus_bridge_vk_slot_drawable(slot) &&
      nexus_bridge_frame_text_matches_cache(slot, frame_text, frame_text_len)) {
    *import_status_out = NEXUS_WEB_BRIDGE_STATUS_OK;
    *draw_status_out = nexus_bridge_draw_existing_gpu_texture(
        symbols, slot, x, y, width, height, message, message_size);
    return *draw_status_out;
  }
  import_status = nexus_bridge_import_d3d11_frame_to_vk_texture(
      symbols,
      &g_blender_gpu_offsets,
      &g_blender_gpu_constants,
      slot,
      frame_text,
      message,
      message_size);
  *import_status_out = import_status;
  if (import_status != NEXUS_WEB_BRIDGE_STATUS_OK) {
    if (nexus_bridge_vk_slot_drawable(slot)) {
      char fallback_reason[NEXUS_WEB_BRIDGE_MESSAGE_SIZE];
      nexus_bridge_format_message(
          fallback_reason, sizeof(fallback_reason), "%s; drew cached GPU texture",
          message == NULL ? "windows CEF frame import incomplete" : message);
      *draw_status_out = nexus_bridge_draw_cached_cef_gpu_texture(
          symbols,
          slot,
          fallback_reason,
          x,
          y,
          width,
          height,
          message,
          message_size);
      if (import_status == NEXUS_WEB_WINDOWS_IMPORT_STATUS_GPU_COPY_PENDING &&
          *draw_status_out != NEXUS_WEB_BRIDGE_STATUS_OK) {
        return *draw_status_out;
      }
    }
    return import_status;
  }
  if (!nexus_bridge_vk_slot_drawable(slot)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU committed texture is not drawable on current device");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  /* Cache only a descriptor whose committed texture passed the same final
     drawability gate used by the fallback and static-frame paths. */
  nexus_bridge_frame_cache_store(slot, frame_text, frame_text_len);
  *draw_status_out = nexus_bridge_draw_existing_gpu_texture(
      symbols,
      slot,
      x,
      y,
      width,
      height,
      message,
      message_size);
  return *draw_status_out;
}

static int nexus_bridge_draw_existing_gpu_texture(const NexusBlenderGpuSymbols* symbols,
                                                  const NexusWindowsCefGpuSlot* slot,
                                                  int32_t x,
                                                  int32_t y,
                                                  int32_t width,
                                                  int32_t height,
                                                  char* message,
                                                  uint32_t message_size) {
  void* texture = slot->texture;
  if (texture == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows GPU texture is missing");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  float vertices[24];
  if (!nexus_bridge_fill_clipped_quad(vertices, slot, x, y, width, height)) {
    nexus_bridge_copy_message(message, message_size, "windows GPU draw rectangle empty");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  void* format = symbols->imm_vertex_format();
  if (format == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows internal GPU vertex format unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  const char pos_name[] = "pos";
  const char tex_name[] = "texCoord";
  const NexusBlenderStringRef pos_ref = {pos_name, 3};
  const NexusBlenderStringRef tex_ref = {tex_name, 8};
  const uint32_t pos = symbols->vertformat_attr_add_legacy(
      format,
      pos_ref,
      g_blender_gpu_constants.gpu_comp_f32,
      3,
      g_blender_gpu_constants.gpu_fetch_float);
  const uint32_t tex_coord = symbols->vertformat_attr_add_legacy(
      format,
      tex_ref,
      g_blender_gpu_constants.gpu_comp_f32,
      2,
      g_blender_gpu_constants.gpu_fetch_float);
  const int old_depth_test = symbols->depth_test_get();
  char draw_message[NEXUS_WEB_BRIDGE_MESSAGE_SIZE];

  symbols->blend(g_blender_gpu_constants.gpu_blend_alpha_premult);
  symbols->depth_test(g_blender_gpu_constants.gpu_depth_none);
  symbols->imm_bind_builtin_program(g_blender_gpu_constants.gpu_shader_3d_image);
  symbols->imm_bind_texture("image", texture);
  symbols->imm_begin(g_blender_gpu_constants.gpu_prim_tris, 6);

  for (int i = 0; i < 24; i += 4) {
    symbols->imm_attr_2f(tex_coord, vertices[i + 2], vertices[i + 3]);
    symbols->imm_vertex_3f(pos, vertices[i], vertices[i + 1], 0.0f);
  }

  symbols->imm_end();
  symbols->imm_unbind_program();
  symbols->texture_unbind(texture);
  symbols->depth_test(old_depth_test);
  symbols->blend(g_blender_gpu_constants.gpu_blend_none);
  snprintf(
      draw_message,
      sizeof(draw_message),
      "windows GPU texture drawn shader=%d texture=%p rect=%d,%d %dx%d attr=%u/%u",
      g_blender_gpu_constants.gpu_shader_3d_image,
      texture,
      x,
      y,
      width,
      height,
      pos,
      tex_coord);
  nexus_bridge_copy_message(message, message_size, draw_message);
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

static int nexus_bridge_draw_cached_cef_gpu_texture(const NexusBlenderGpuSymbols* symbols,
                                                    NexusWindowsCefGpuSlot* slot,
                                                    const char* reason,
                                                    int32_t x,
                                                    int32_t y,
                                                    int32_t width,
                                                    int32_t height,
                                                    char* message,
                                                    uint32_t message_size) {
  if (slot == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows CEF GPU slot unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  const int draw_status = nexus_bridge_draw_existing_gpu_texture(
      symbols,
      slot,
      x,
      y,
      width,
      height,
      message,
      message_size);
  if (draw_status == NEXUS_WEB_BRIDGE_STATUS_OK) {
    nexus_bridge_copy_message(message, message_size, reason);
  }
  return draw_status;
}

NEXUS_WEB_BRIDGE_API const char* nexus_web_bridge_version(void) {
  return "nexus_web_bridge_windows_internal_gpu_0.7.0";
}

NEXUS_WEB_BRIDGE_API uint32_t nexus_web_bridge_abi_version(void) {
  return NEXUS_WEB_BRIDGE_WINDOWS_ABI_VERSION;
}

NEXUS_WEB_BRIDGE_API uint32_t nexus_web_bridge_probe_result_size(void) {
  return (uint32_t)sizeof(NexusWebBridgeProbeResult);
}

NEXUS_WEB_BRIDGE_API uint32_t nexus_web_bridge_frame_result_size(void) {
  return (uint32_t)sizeof(NexusWebBridgeFrameResult);
}

NEXUS_WEB_BRIDGE_API uint32_t nexus_web_bridge_max_slots(void) {
  return NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS;
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_upstream_copy_ready_and_consume(
    void* slot,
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
  return nexus_bridge_upstream_copy_ready_and_consume(
      slot,
      expected_sequence,
      payload_capacity,
      logical_channel_out,
      surface_out,
      surface_capacity,
      surface_len_out,
      kind_out,
      kind_capacity,
      kind_len_out,
      payload_out,
      payload_out_capacity,
      payload_len_out);
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_configure_blender_symbols(
    const NexusWebBridgeBlenderSymbolsConfig* config,
    char* message,
    uint32_t message_size) {
#if defined(_WIN32)
  NexusWindowsBlenderConfigState state = {
      &g_blender_gpu_symbols,
      &g_blender_gpu_offsets,
      &g_blender_gpu_constants,
      &g_blender_gpu_symbols_configured,
      &g_windows_backend_mode,
      g_windows_cef_gpu_slots,
      NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS,
  };
  return nexus_bridge_apply_blender_symbol_config(
      &state, config, message, message_size);
#else
  (void)config;
  nexus_bridge_copy_message(message, message_size, "windows Blender symbols unsupported");
  return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
#endif
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_configure_opengl_backend(char* message,
                                                                   uint32_t message_size) {
#if defined(_WIN32)
  /* The OpenGL path draws with raw GL inside Blender's GL context and needs no
     Blender symbols or PDB extraction. Selecting it only flips the backend mode;
     extension availability is verified lazily at first draw, where a current GL
     context exists. Required from blender.exe to mirror the Vulkan config gate. */
  if (!nexus_bridge_current_process_is_blender()) {
    nexus_bridge_copy_message(
        message, message_size, "windows OpenGL backend requires blender.exe process");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (!nexus_bridge_prepare_windows_backend_reconfigure(
          g_blender_gpu_symbols.texture_free, g_windows_cef_gpu_slots,
          NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS, message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  g_windows_backend_mode = NEXUS_WINDOWS_BACKEND_OPENGL;
  nexus_bridge_copy_message(message, message_size, "windows OpenGL backend configured");
  return NEXUS_WEB_BRIDGE_STATUS_OK;
#else
  (void)message;
  (void)message_size;
  return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
#endif
}
NEXUS_WEB_BRIDGE_API int nexus_web_bridge_probe(NexusWebBridgeProbeResult* result) {
  if (result == NULL) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  memset(result, 0, sizeof(*result));
  result->abi_version = NEXUS_WEB_BRIDGE_WINDOWS_ABI_VERSION;
  result->struct_size = (uint32_t)sizeof(*result);
  result->max_slots = NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS;
#if defined(_WIN32)
  if (g_windows_backend_mode == NEXUS_WINDOWS_BACKEND_UNSET) {
    result->status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    result->route_a_available = 0;
    nexus_bridge_copy_message(
        result->message,
        NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
        "windows_gpu_backend_not_configured");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (g_windows_backend_mode == NEXUS_WINDOWS_BACKEND_VULKAN &&
      (!g_blender_gpu_symbols_configured || !g_blender_gpu_symbols.available)) {
    result->status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    result->route_a_available = 0;
    nexus_bridge_copy_message(
        result->message,
        NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
        "windows_blender_symbols_not_configured");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  result->status = NEXUS_WEB_BRIDGE_STATUS_OK;
  result->route_a_available = 1;
  /* The OpenGL path verifies the two-level extension support lazily on the
     first draw, where a current GL context exists; probe runs without one, so
     it only reports that the backend was selected. */
  nexus_bridge_copy_message(
      result->message,
      NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
      g_windows_backend_mode == NEXUS_WINDOWS_BACKEND_OPENGL
          ? "windows_opengl_gpu_bridge_selected"
          : "windows_internal_gpu_bridge_ready");
  return NEXUS_WEB_BRIDGE_STATUS_OK;
#else
  result->status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  result->route_a_available = 0;
  nexus_bridge_copy_message(
      result->message,
      NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
      "windows_gpu_backend_unsupported");
  return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
#endif
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_slot_start(uint32_t slot_index,
                                                     const NexusWebBridgeSlotStartConfig* config,
                                                     char* message,
                                                     uint32_t message_size) {
#if defined(_WIN32)
  if (nexus_bridge_gl_shutdown_pending()) {
    nexus_bridge_copy_message(message, message_size, "windows GL viewport cleanup pending");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  if (!nexus_bridge_backend_ready()) {
    nexus_bridge_copy_message(message, message_size, "windows GPU backend not configured");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (slot_index >= NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS) {
    nexus_bridge_copy_message(message, message_size, "windows CEF GPU slot index invalid");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  NexusWindowsCefGpuSlot* slot = &g_windows_cef_gpu_slots[slot_index];
  NexusWindowsCefGpuSlot candidate;
  if (!nexus_bridge_prepare_windows_cef_gpu_slot_candidate(
          config, (uint32_t)g_windows_backend_mode, &candidate,
          message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  /* Candidate mapping, event and key are complete. Only this commit point
     stops the old slot and transfers every candidate owner together. */
  if (!nexus_bridge_clear_windows_cef_gpu_slot(
          g_blender_gpu_symbols.texture_free, slot)) {
    (void)nexus_bridge_clear_windows_cef_gpu_slot(
        g_blender_gpu_symbols.texture_free, &candidate);
    nexus_bridge_copy_message(
        message, message_size,
        "windows GPU slot replacement blocked by unresolved resources");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  nexus_bridge_initialize_shared_frame_channel(&candidate);
  *slot = candidate;
  memset(&candidate, 0, sizeof(candidate));
  nexus_bridge_copy_message(message, message_size,
                            "windows internal GPU bridge slot ready");
  return NEXUS_WEB_BRIDGE_STATUS_OK;
#else
  nexus_bridge_copy_message(
      message,
      message_size,
      "windows GPU backend unsupported");
  return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
#endif
}
NEXUS_WEB_BRIDGE_API int nexus_web_bridge_slot_draw(uint32_t slot_index,
                                                    int32_t x,
                                                    int32_t y,
                                                    int32_t width,
                                                    int32_t height,
                                                    NexusWebBridgeFrameResult* result) {
  if (result == NULL) {
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  memset(result, 0, sizeof(*result));
#if defined(_WIN32)
  if (!nexus_bridge_backend_ready()) {
    result->status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    result->receive_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    result->import_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    result->draw_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    nexus_bridge_copy_message(
        result->message,
        NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
        "windows GPU backend not configured");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (slot_index >= NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS) {
    result->status = NEXUS_WEB_BRIDGE_STATUS_ERROR;
    result->receive_status = NEXUS_WEB_BRIDGE_STATUS_ERROR;
    result->import_status = NEXUS_WEB_BRIDGE_STATUS_ERROR;
    result->draw_status = NEXUS_WEB_BRIDGE_STATUS_ERROR;
    nexus_bridge_copy_message(
        result->message,
        NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
        "windows CEF GPU slot index invalid");
    return NEXUS_WEB_BRIDGE_STATUS_ERROR;
  }
  NexusWindowsCefGpuSlot* slot = &g_windows_cef_gpu_slots[slot_index];
  char draw_message[NEXUS_WEB_BRIDGE_MESSAGE_SIZE];
  int receive_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  int import_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  int draw_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  const uint64_t previous_frame = slot->frame;
  const int slot_status = nexus_bridge_validate_windows_cef_gpu_slot_draw(
      slot, (uint32_t)g_windows_backend_mode, result);
  if (slot_status != NEXUS_WEB_BRIDGE_STATUS_OK) {
    return slot_status;
  }
  /* Dispatch import + draw by backend: the OpenGL path imports the shared ring
     texture and draws it with raw GL, the Vulkan path keeps the existing
     symbol-driven import. Both fill the three stage statuses identically. */
  const int overall_status =
      g_windows_backend_mode == NEXUS_WINDOWS_BACKEND_OPENGL
          ? nexus_bridge_gl_draw_slot(
                slot,
                x,
                y,
                width,
                height,
                &receive_status,
                &import_status,
                &draw_status,
                draw_message,
                (uint32_t)sizeof(draw_message))
          : nexus_bridge_draw_cef_gpu_import_texture(
                x,
                y,
                width,
                height,
                slot,
                &receive_status,
                &import_status,
                &draw_status,
                draw_message,
                (uint32_t)sizeof(draw_message));
  result->status = overall_status;
  result->receive_status = receive_status;
  result->import_status = import_status;
  result->draw_status = draw_status;
  result->native_surface_id = slot_index;
  result->fresh_frame = slot->frame != previous_frame ? 1u : 0u;
  result->frame_sequence = (uint32_t)(slot->frame & UINT32_MAX);
  result->paint_count = result->frame_sequence;
  result->received_frame_count = result->fresh_frame;
  result->surface_width =
      (uint32_t)(slot->width > 0 ? slot->width : (uint32_t)width);
  result->surface_height =
      (uint32_t)(slot->height > 0 ? slot->height : (uint32_t)height);
  result->texture_ptr = (uint64_t)(uintptr_t)slot->texture;
  result->viewport[0] = x;
  result->viewport[1] = y;
  result->viewport[2] = width;
  result->viewport[3] = height;
  result->draw_rect[0] = x;
  result->draw_rect[1] = y;
  result->draw_rect[2] = width;
  result->draw_rect[3] = height;
  if (draw_status == NEXUS_WEB_BRIDGE_STATUS_OK) {
    nexus_present_rect(&slot->presentation, result->draw_rect, (int32_t)slot->width, (int32_t)slot->height);
  }
  result->texture_size[0] = (int32_t)slot->width;
  result->texture_size[1] = (int32_t)slot->height;
  nexus_bridge_copy_message(result->message, NEXUS_WEB_BRIDGE_MESSAGE_SIZE, draw_message);
  return overall_status;
#else
  result->status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  result->receive_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  result->import_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  result->draw_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  nexus_bridge_copy_message(
      result->message,
      NEXUS_WEB_BRIDGE_MESSAGE_SIZE,
      "windows GPU backend unsupported");
  return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
#endif
}
