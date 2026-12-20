#pragma once

#import <Metal/Metal.h>

#include <stdint.h>

struct RouteADiagnostic {
  char message[256];
};

struct BlenderStringRef {
  const char* data;
  int64_t size;
};

using GPUContextActiveGetFn = void* (*)();
using GPUFrameBufferActiveGetFn = void* (*)();
using GPUFrameBufferViewportGetFn = void (*)(void*, int*);
using GPUScissorGetFn = void (*)(int*);
using GPUTextureCreate2DFn =
    void* (*)(const char*, int, int, int, int, int, const float*);
using GPUTextureFreeFn = void (*)(void*);
using MTLTextureGetMetalHandleFn = id<MTLTexture> (*)(void*);
using MTLTextureExternalCtorFn =
    void (*)(void*, const char*, int, int, id<MTLTexture>);
using MTLTextureDestructorFn = void (*)(void*);
using GPUShaderCreateFromInfoNameFn = void* (*)(const char*);
using GPUShaderFreeFn = void (*)(void*);
using ImmVertexFormatFn = void* (*)();
using GPUVertFormatAttrAddLegacyFn =
    uint32_t (*)(void*, BlenderStringRef, int, uint32_t, int);
using ImmBindShaderFn = void (*)(void*);
using ImmUnbindProgramFn = void (*)();
using ImmAttr2fFn = void (*)(uint32_t, float, float);
using ImmBindTextureFn = void (*)(const char*, void*);
using ImmBeginFn = void (*)(int, uint32_t);
using ImmVertex3fFn = void (*)(uint32_t, float, float, float);
using ImmEndFn = void (*)();
using GPUMatrixPushFn = void (*)();
using GPUMatrixPopFn = void (*)();
using GPUMatrixPushProjectionFn = void (*)();
using GPUMatrixPopProjectionFn = void (*)();
using GPUMatrixIdentitySetFn = void (*)();
using GPUMatrixOrtho2DSetFn = void (*)(float, float, float, float);

struct BlenderGpuSymbols {
  bool loaded = false;
  GPUContextActiveGetFn context_active_get = nullptr;
  GPUFrameBufferActiveGetFn framebuffer_active_get = nullptr;
  GPUFrameBufferViewportGetFn framebuffer_viewport_get = nullptr;
  GPUScissorGetFn scissor_get = nullptr;
  GPUTextureCreate2DFn texture_create_2d = nullptr;
  GPUTextureFreeFn texture_free = nullptr;
  MTLTextureGetMetalHandleFn mtl_texture_get_metal_handle = nullptr;
  MTLTextureExternalCtorFn mtl_texture_external_ctor = nullptr;
  MTLTextureDestructorFn mtl_texture_dtor = nullptr;
  GPUShaderCreateFromInfoNameFn shader_create_from_info_name = nullptr;
  GPUShaderFreeFn shader_free = nullptr;
  ImmVertexFormatFn imm_vertex_format = nullptr;
  GPUVertFormatAttrAddLegacyFn vertformat_attr_add_legacy = nullptr;
  ImmBindShaderFn imm_bind_shader = nullptr;
  ImmUnbindProgramFn imm_unbind_program = nullptr;
  ImmAttr2fFn imm_attr_2f = nullptr;
  ImmBindTextureFn imm_bind_texture = nullptr;
  ImmBeginFn imm_begin = nullptr;
  ImmVertex3fFn imm_vertex_3f = nullptr;
  ImmEndFn imm_end = nullptr;
  GPUMatrixPushFn matrix_push = nullptr;
  GPUMatrixPopFn matrix_pop = nullptr;
  GPUMatrixPushProjectionFn matrix_push_projection = nullptr;
  GPUMatrixPopProjectionFn matrix_pop_projection = nullptr;
  GPUMatrixIdentitySetFn matrix_identity_set = nullptr;
  GPUMatrixOrtho2DSetFn matrix_ortho_2d_set = nullptr;
};

BlenderGpuSymbols& NexusWebBlenderGpuSymbols();
bool NexusWebLoadBlenderSymbols(RouteADiagnostic* result);

void NexusWebDrawClippedTexture(void* shader, void* texture,
                               uint32_t position_attr, uint32_t tex_coord_attr,
                               const int32_t texture_size[2],
                               const int32_t rect[4], const int32_t viewport[4]);
