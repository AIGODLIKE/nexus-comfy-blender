#include "nexus_web_bridge_macos_gpu.h"

#include <dlfcn.h>
#include <stdio.h>
#include <string.h>

#include <string>
#include <algorithm>

namespace {

BlenderGpuSymbols g_symbols;

void SetMessage(RouteADiagnostic* result, const char* message) {
  if (!result) {
    return;
  }
  snprintf(result->message, sizeof(result->message), "%s",
           message ? message : "");
}

template<typename Fn>
Fn LoadSymbol(void* handle, const char* name) {
  return reinterpret_cast<Fn>(dlsym(handle, name));
}

void AppendMissingSymbol(std::string* missing, const char* name) {
  if (!missing || !name) {
    return;
  }
  constexpr size_t kMaxDiagnosticLength = sizeof(RouteADiagnostic::message) - 1;
  const char* prefix =
      missing->empty() ? "missing_blender_route_a_symbol:" : ",";
  if (missing->size() + strlen(prefix) + strlen(name) >
      kMaxDiagnosticLength) {
    if (missing->find("...") == std::string::npos &&
        missing->size() + 3 <= kMaxDiagnosticLength) {
      missing->append("...");
    }
    return;
  }
  missing->append(prefix);
  missing->append(name);
}

template<typename Fn>
bool LoadRequiredSymbol(void* handle,
                        const char* diagnostic_name,
                        const char* mangled_name,
                        Fn* target,
                        std::string* missing,
                        const char* blender50_name = nullptr) {
  *target = LoadSymbol<Fn>(handle, mangled_name);
  // Blender 5.1 moved these GPU functions into the blender namespace.
  // Blender 5.0 exposes the same calls under their global C++ names.
  if (!*target && blender50_name) {
    *target = LoadSymbol<Fn>(handle, blender50_name);
  }
  if (*target) {
    return true;
  }
  AppendMissingSymbol(missing, diagnostic_name);
  return false;
}

}  // namespace

BlenderGpuSymbols& NexusWebBlenderGpuSymbols() {
  return g_symbols;
}

bool NexusWebLoadBlenderSymbols(RouteADiagnostic* result) {
  if (g_symbols.loaded) {
    return true;
  }

  void* handle = dlopen(nullptr, RTLD_NOW);
  if (!handle) {
    SetMessage(result, "dlopen_main_failed");
    return false;
  }

  std::string missing;
  bool loaded = true;
  loaded &= LoadRequiredSymbol(
      handle, "GPU_context_active_get", "_ZN7blender22GPU_context_active_getEv",
      &g_symbols.context_active_get, &missing, "_Z22GPU_context_active_getv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_framebuffer_active_get",
      "_ZN7blender26GPU_framebuffer_active_getEv",
      &g_symbols.framebuffer_active_get, &missing,
      "_Z26GPU_framebuffer_active_getv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_framebuffer_viewport_get",
      "_ZN7blender28GPU_framebuffer_viewport_getEPNS_3gpu11FrameBufferEPi",
      &g_symbols.framebuffer_viewport_get, &missing,
      "_Z28GPU_framebuffer_viewport_getPN7blender3gpu11FrameBufferEPi");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_scissor_get", "_ZN7blender15GPU_scissor_getEPi",
      &g_symbols.scissor_get, &missing, "_Z15GPU_scissor_getPi");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_texture_create_2d",
      "_ZN7blender21GPU_texture_create_2dEPKciiiNS_3gpu13TextureFormatENS_16eGPUTextureUsageEPKf",
      &g_symbols.texture_create_2d, &missing,
      "_Z21GPU_texture_create_2dPKciiiN7blender3gpu13TextureFormatE16eGPUTextureUsagePKf");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_texture_free",
      "_ZN7blender16GPU_texture_freeEPNS_3gpu7TextureE",
      &g_symbols.texture_free, &missing,
      "_Z16GPU_texture_freePN7blender3gpu7TextureE");
  loaded &= LoadRequiredSymbol(
      handle, "MTLTexture_get_metal_handle",
      "_ZN7blender3gpu10MTLTexture16get_metal_handleEv",
      &g_symbols.mtl_texture_get_metal_handle, &missing);
  loaded &= LoadRequiredSymbol(
      handle, "MTLTexture_external_ctor",
      "_ZN7blender3gpu10MTLTextureC1EPKcNS0_13TextureFormatENS0_14GPUTextureTypeEPU21objcproto10MTLTexture11objc_object",
      &g_symbols.mtl_texture_external_ctor, &missing);
  loaded &= LoadRequiredSymbol(
      handle, "MTLTexture_dtor",
      "_ZN7blender3gpu10MTLTextureD1Ev",
      &g_symbols.mtl_texture_dtor, &missing);
  loaded &= LoadRequiredSymbol(
      handle, "GPU_shader_create_from_info_name",
      "_ZN7blender32GPU_shader_create_from_info_nameEPKc",
      &g_symbols.shader_create_from_info_name, &missing,
      "_Z32GPU_shader_create_from_info_namePKc");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_shader_free",
      "_ZN7blender15GPU_shader_freeEPNS_3gpu6ShaderE",
      &g_symbols.shader_free, &missing,
      "_Z15GPU_shader_freePN7blender3gpu6ShaderE");
  loaded &= LoadRequiredSymbol(
      handle, "immVertexFormat", "_ZN7blender15immVertexFormatEv",
      &g_symbols.imm_vertex_format, &missing, "_Z15immVertexFormatv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_vertformat_attr_add_legacy",
      "_ZN7blender30GPU_vertformat_attr_add_legacyEPNS_13GPUVertFormatENS_9StringRefENS_15GPUVertCompTypeEjNS_16GPUVertFetchModeE",
      &g_symbols.vertformat_attr_add_legacy, &missing,
      "_Z30GPU_vertformat_attr_add_legacyP13GPUVertFormatN7blender9StringRefE15GPUVertCompTypej16GPUVertFetchMode");
  loaded &= LoadRequiredSymbol(
      handle, "immBindShader",
      "_ZN7blender13immBindShaderEPNS_3gpu6ShaderE",
      &g_symbols.imm_bind_shader, &missing,
      "_Z13immBindShaderPN7blender3gpu6ShaderE");
  loaded &= LoadRequiredSymbol(
      handle, "immUnbindProgram", "_ZN7blender16immUnbindProgramEv",
      &g_symbols.imm_unbind_program, &missing, "_Z16immUnbindProgramv");
  loaded &= LoadRequiredSymbol(
      handle, "immAttr2f", "_ZN7blender9immAttr2fEjff",
      &g_symbols.imm_attr_2f, &missing, "_Z9immAttr2fjff");
  loaded &= LoadRequiredSymbol(
      handle, "immBindTexture",
      "_ZN7blender14immBindTextureEPKcPNS_3gpu7TextureE",
      &g_symbols.imm_bind_texture, &missing,
      "_Z14immBindTexturePKcPN7blender3gpu7TextureE");
  loaded &= LoadRequiredSymbol(
      handle, "immBegin", "_ZN7blender8immBeginENS_11GPUPrimTypeEj",
      &g_symbols.imm_begin, &missing, "_Z8immBegin11GPUPrimTypej");
  loaded &= LoadRequiredSymbol(
      handle, "immVertex3f", "_ZN7blender11immVertex3fEjfff",
      &g_symbols.imm_vertex_3f, &missing, "_Z11immVertex3fjfff");
  loaded &= LoadRequiredSymbol(handle, "immEnd", "_ZN7blender6immEndEv",
                               &g_symbols.imm_end, &missing, "_Z6immEndv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_matrix_push", "_ZN7blender15GPU_matrix_pushEv",
      &g_symbols.matrix_push, &missing, "_Z15GPU_matrix_pushv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_matrix_pop", "_ZN7blender14GPU_matrix_popEv",
      &g_symbols.matrix_pop, &missing, "_Z14GPU_matrix_popv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_matrix_push_projection",
      "_ZN7blender26GPU_matrix_push_projectionEv",
      &g_symbols.matrix_push_projection, &missing,
      "_Z26GPU_matrix_push_projectionv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_matrix_pop_projection",
      "_ZN7blender25GPU_matrix_pop_projectionEv",
      &g_symbols.matrix_pop_projection, &missing,
      "_Z25GPU_matrix_pop_projectionv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_matrix_identity_set",
      "_ZN7blender23GPU_matrix_identity_setEv",
      &g_symbols.matrix_identity_set, &missing, "_Z23GPU_matrix_identity_setv");
  loaded &= LoadRequiredSymbol(
      handle, "GPU_matrix_ortho_2d_set",
      "_ZN7blender23GPU_matrix_ortho_2d_setEffff",
      &g_symbols.matrix_ortho_2d_set, &missing,
      "_Z23GPU_matrix_ortho_2d_setffff");

  dlclose(handle);
  if (!loaded) {
    SetMessage(result, missing.c_str());
    return false;
  }
  g_symbols.loaded = true;
  return true;
}

void NexusWebDrawClippedTexture(void* shader, void* texture,
                               uint32_t position_attr, uint32_t tex_coord_attr,
                               const int32_t texture_size[2],
                               const int32_t rect[4], const int32_t viewport[4]) {
  BlenderGpuSymbols& symbols = NexusWebBlenderGpuSymbols();
  // Retain original pixels while the asynchronous replacement frame arrives.
  const int32_t visible_width = std::min(rect[2], texture_size[0]);
  const int32_t visible_height = std::min(rect[3], texture_size[1]);
  if (visible_width <= 0 || visible_height <= 0) return;
  const float left = float(rect[0]);
  const float right = left + float(visible_width);
  const float top = float(rect[1] + rect[3]);
  const float bottom = top - float(visible_height);
  const float u = float(visible_width) / float(texture_size[0]);
  const float v = float(visible_height) / float(texture_size[1]);

  symbols.matrix_push_projection();
  symbols.matrix_push();
  symbols.matrix_identity_set();
  symbols.matrix_ortho_2d_set(
      0.0f, float(viewport[2]), 0.0f, float(viewport[3]));

  symbols.imm_bind_shader(shader);
  symbols.imm_bind_texture("image", texture);
  constexpr int kGpuPrimTris = 2;
  symbols.imm_begin(kGpuPrimTris, 6);

  symbols.imm_attr_2f(tex_coord_attr, 0.0f, v);
  symbols.imm_vertex_3f(position_attr, left, bottom, 0.0f);
  symbols.imm_attr_2f(tex_coord_attr, u, v);
  symbols.imm_vertex_3f(position_attr, right, bottom, 0.0f);
  symbols.imm_attr_2f(tex_coord_attr, u, 0.0f);
  symbols.imm_vertex_3f(position_attr, right, top, 0.0f);

  symbols.imm_attr_2f(tex_coord_attr, 0.0f, v);
  symbols.imm_vertex_3f(position_attr, left, bottom, 0.0f);
  symbols.imm_attr_2f(tex_coord_attr, u, 0.0f);
  symbols.imm_vertex_3f(position_attr, right, top, 0.0f);
  symbols.imm_attr_2f(tex_coord_attr, 0.0f, 0.0f);
  symbols.imm_vertex_3f(position_attr, left, top, 0.0f);

  symbols.imm_end();
  symbols.imm_unbind_program();

  symbols.matrix_pop();
  symbols.matrix_pop_projection();
}
