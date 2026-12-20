#ifndef NEXUS_WEB_BRIDGE_WINDOWS_GL_INTERNAL_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_GL_INTERNAL_H_

/* GL/WGL constants and dynamically loaded entry points for the raw OpenGL
   zero-copy path. This header carries no Blender, GLEW, or GLAD dependency: the
   draw path links only opengl32 and resolves every >1.1 entry point through
   wglGetProcAddress at first draw. D3D11/DXGI COM types are pulled in by the
   translation unit (gl.c) itself, not here, so this stays a pure GL surface. */

#include "nexus_web_bridge_windows_internal.h"

#include <GL/gl.h>
#include <stddef.h>

/* GL types absent from the Win32 GL 1.1 <GL/gl.h>. Named distinctly only where
   the platform header would otherwise clash; the standard GL spellings are used
   when <GL/gl.h> does not already provide them. */
typedef char GLchar;
typedef ptrdiff_t GLsizeiptr;
typedef ptrdiff_t GLintptr;
typedef unsigned long long GLuint64nx;
typedef struct __GLsync* GLsync;

int nexus_gl_format_swizzle(uint32_t dxgi_format, uint32_t* swizzle_bgra);
int nexus_gl_extent_supported(uint32_t width,
                              uint32_t height,
                              char* message,
                              uint32_t message_size);

enum {
  NEXUS_GL_DXGI_R8G8B8A8_UNORM = 28,
  NEXUS_GL_DXGI_R8G8B8A8_UNORM_SRGB = 29,
  NEXUS_GL_DXGI_B8G8R8A8_UNORM = 87,
  NEXUS_GL_DXGI_B8G8R8A8_UNORM_SRGB = 91,
};

/* Enum constants not guaranteed by the Win32 GL 1.1 header. Guarded so the
   stricter /WX build never trips a macro redefinition against <GL/gl.h>. */
#ifndef GL_TEXTURE0
#define GL_TEXTURE0 0x84C0
#endif
#ifndef GL_ACTIVE_TEXTURE
#define GL_ACTIVE_TEXTURE 0x84E0
#endif
#ifndef GL_CLAMP_TO_EDGE
#define GL_CLAMP_TO_EDGE 0x812F
#endif
#ifndef GL_ARRAY_BUFFER
#define GL_ARRAY_BUFFER 0x8892
#endif
#ifndef GL_ELEMENT_ARRAY_BUFFER
#define GL_ELEMENT_ARRAY_BUFFER 0x8893
#endif
#ifndef GL_ARRAY_BUFFER_BINDING
#define GL_ARRAY_BUFFER_BINDING 0x8894
#endif
#ifndef GL_VERTEX_ARRAY_BINDING
#define GL_VERTEX_ARRAY_BINDING 0x85B5
#endif
#ifndef GL_STATIC_DRAW
#define GL_STATIC_DRAW 0x88E4
#endif
#ifndef GL_DYNAMIC_DRAW
#define GL_DYNAMIC_DRAW 0x88E8
#endif
#ifndef GL_FRAGMENT_SHADER
#define GL_FRAGMENT_SHADER 0x8B30
#endif
#ifndef GL_VERTEX_SHADER
#define GL_VERTEX_SHADER 0x8B31
#endif
#ifndef GL_COMPILE_STATUS
#define GL_COMPILE_STATUS 0x8B81
#endif
#ifndef GL_LINK_STATUS
#define GL_LINK_STATUS 0x8B82
#endif
#ifndef GL_CURRENT_PROGRAM
#define GL_CURRENT_PROGRAM 0x8B8D
#endif
#ifndef GL_FUNC_ADD
#define GL_FUNC_ADD 0x8006
#endif
#ifndef GL_FRAMEBUFFER_SRGB
#define GL_FRAMEBUFFER_SRGB 0x8DB9
#endif
#ifndef GL_NUM_EXTENSIONS
#define GL_NUM_EXTENSIONS 0x821D
#endif
#ifndef GL_BLEND_SRC_RGB
#define GL_BLEND_SRC_RGB 0x80C9
#endif
#ifndef GL_BLEND_DST_RGB
#define GL_BLEND_DST_RGB 0x80C8
#endif
#ifndef GL_BLEND_SRC_ALPHA
#define GL_BLEND_SRC_ALPHA 0x80CB
#endif
#ifndef GL_BLEND_DST_ALPHA
#define GL_BLEND_DST_ALPHA 0x80CA
#endif
#ifndef GL_BLEND_EQUATION_RGB
#define GL_BLEND_EQUATION_RGB 0x8009
#endif
#ifndef GL_BLEND_EQUATION_ALPHA
#define GL_BLEND_EQUATION_ALPHA 0x883D
#endif
#ifndef GL_RGBA8
#define GL_RGBA8 0x8058
#endif
#ifndef GL_DEPTH_WRITEMASK
#define GL_DEPTH_WRITEMASK 0x0B72
#endif
#ifndef GL_TEXTURE_BINDING_2D
#define GL_TEXTURE_BINDING_2D 0x8069
#endif
#ifndef GL_SAMPLER_BINDING
#define GL_SAMPLER_BINDING 0x8919
#endif
#ifndef GL_SYNC_GPU_COMMANDS_COMPLETE
#define GL_SYNC_GPU_COMMANDS_COMPLETE 0x9117
#endif
#ifndef GL_ALREADY_SIGNALED
#define GL_ALREADY_SIGNALED 0x911A
#endif
#ifndef GL_TIMEOUT_EXPIRED
#define GL_TIMEOUT_EXPIRED 0x911B
#endif
#ifndef GL_CONDITION_SATISFIED
#define GL_CONDITION_SATISFIED 0x911C
#endif
#ifndef GL_WAIT_FAILED
#define GL_WAIT_FAILED 0x911D
#endif
#ifndef GL_SYNC_FLUSH_COMMANDS_BIT
#define GL_SYNC_FLUSH_COMMANDS_BIT 0x00000001
#endif

/* EXT_memory_object / EXT_memory_object_win32 (a.k.a. EXT_external_objects). */
#ifndef GL_TEXTURE_TILING_EXT
#define GL_TEXTURE_TILING_EXT 0x9580
#endif
#ifndef GL_DEDICATED_MEMORY_OBJECT_EXT
#define GL_DEDICATED_MEMORY_OBJECT_EXT 0x9581
#endif
#ifndef GL_OPTIMAL_TILING_EXT
#define GL_OPTIMAL_TILING_EXT 0x9584
#endif
#ifndef GL_HANDLE_TYPE_D3D11_IMAGE_EXT
#define GL_HANDLE_TYPE_D3D11_IMAGE_EXT 0x958B
#endif
#ifndef GL_DEVICE_LUID_EXT
#define GL_DEVICE_LUID_EXT 0x9599
#endif

/* WGL_NV_DX_interop access flag. READ_WRITE matches Spout/mpv/Blender; the flag
   only declares intent, the cross-process sync is the D3D keyed mutex. */
#ifndef WGL_ACCESS_READ_WRITE_NV
#define WGL_ACCESS_READ_WRITE_NV 0x00000001
#endif

/* Dynamically loaded GL entry points (everything past GL 1.1). All use the
   stdcall APIENTRY convention the Win32 GL ABI mandates. */
typedef void(APIENTRY* PFN_glActiveTexture)(GLenum texture);
typedef void(APIENTRY* PFN_glGenBuffers)(GLsizei n, GLuint* buffers);
typedef void(APIENTRY* PFN_glBindBuffer)(GLenum target, GLuint buffer);
typedef void(APIENTRY* PFN_glBufferData)(GLenum target, GLsizeiptr size, const void* data, GLenum usage);
typedef void(APIENTRY* PFN_glDeleteBuffers)(GLsizei n, const GLuint* buffers);
typedef void(APIENTRY* PFN_glGenVertexArrays)(GLsizei n, GLuint* arrays);
typedef void(APIENTRY* PFN_glBindVertexArray)(GLuint array);
typedef void(APIENTRY* PFN_glDeleteVertexArrays)(GLsizei n, const GLuint* arrays);
typedef void(APIENTRY* PFN_glEnableVertexAttribArray)(GLuint index);
typedef void(APIENTRY* PFN_glVertexAttribPointer)(
    GLuint index, GLint size, GLenum type, GLboolean normalized, GLsizei stride, const void* pointer);
typedef GLuint(APIENTRY* PFN_glCreateShader)(GLenum type);
typedef void(APIENTRY* PFN_glShaderSource)(
    GLuint shader, GLsizei count, const GLchar* const* string, const GLint* length);
typedef void(APIENTRY* PFN_glCompileShader)(GLuint shader);
typedef void(APIENTRY* PFN_glGetShaderiv)(GLuint shader, GLenum pname, GLint* params);
typedef void(APIENTRY* PFN_glGetShaderInfoLog)(
    GLuint shader, GLsizei bufSize, GLsizei* length, GLchar* infoLog);
typedef void(APIENTRY* PFN_glAttachShader)(GLuint program, GLuint shader);
typedef void(APIENTRY* PFN_glDeleteShader)(GLuint shader);
typedef GLuint(APIENTRY* PFN_glCreateProgram)(void);
typedef void(APIENTRY* PFN_glLinkProgram)(GLuint program);
typedef void(APIENTRY* PFN_glGetProgramiv)(GLuint program, GLenum pname, GLint* params);
typedef void(APIENTRY* PFN_glGetProgramInfoLog)(
    GLuint program, GLsizei bufSize, GLsizei* length, GLchar* infoLog);
typedef void(APIENTRY* PFN_glUseProgram)(GLuint program);
typedef void(APIENTRY* PFN_glDeleteProgram)(GLuint program);
typedef GLint(APIENTRY* PFN_glGetUniformLocation)(GLuint program, const GLchar* name);
typedef void(APIENTRY* PFN_glUniform1i)(GLint location, GLint v0);
typedef void(APIENTRY* PFN_glUniform2f)(GLint location, GLfloat v0, GLfloat v1);
typedef void(APIENTRY* PFN_glBlendEquationSeparate)(GLenum modeRGB, GLenum modeAlpha);
typedef void(APIENTRY* PFN_glBlendFuncSeparate)(
    GLenum srcRGB, GLenum dstRGB, GLenum srcAlpha, GLenum dstAlpha);
typedef const GLubyte*(APIENTRY* PFN_glGetStringi)(GLenum name, GLuint index);
typedef void(APIENTRY* PFN_glGenSamplers)(GLsizei count, GLuint* samplers);
typedef void(APIENTRY* PFN_glDeleteSamplers)(GLsizei count, const GLuint* samplers);
typedef void(APIENTRY* PFN_glSamplerParameteri)(GLuint sampler, GLenum pname, GLint param);
typedef void(APIENTRY* PFN_glBindSampler)(GLuint unit, GLuint sampler);
typedef GLsync(APIENTRY* PFN_glFenceSync)(GLenum condition, GLbitfield flags);
typedef GLenum(APIENTRY* PFN_glClientWaitSync)(GLsync sync, GLbitfield flags, GLuint64nx timeout);
typedef void(APIENTRY* PFN_glDeleteSync)(GLsync sync);

/* EXT_memory_object(_win32). */
typedef void(APIENTRY* PFN_glCreateMemoryObjectsEXT)(GLsizei n, GLuint* memoryObjects);
typedef void(APIENTRY* PFN_glDeleteMemoryObjectsEXT)(GLsizei n, const GLuint* memoryObjects);
typedef void(APIENTRY* PFN_glMemoryObjectParameterivEXT)(
    GLuint memoryObject, GLenum pname, const GLint* params);
typedef void(APIENTRY* PFN_glTexStorageMem2DEXT)(
    GLenum target, GLsizei levels, GLenum internalFormat, GLsizei width, GLsizei height, GLuint memory,
    GLuint64nx offset);
typedef void(APIENTRY* PFN_glImportMemoryWin32HandleEXT)(
    GLuint memory, GLuint64nx size, GLenum handleType, void* handle);
typedef void(APIENTRY* PFN_glGetUnsignedBytevEXT)(GLenum pname, GLubyte* data);

/* WGL_NV_DX_interop / interop2. The DX object pointer is passed as void* so this
   header needs no D3D11 include. */
typedef HANDLE(WINAPI* PFN_wglDXOpenDeviceNV)(void* dxDevice);
typedef BOOL(WINAPI* PFN_wglDXCloseDeviceNV)(HANDLE hDevice);
typedef HANDLE(WINAPI* PFN_wglDXRegisterObjectNV)(
    HANDLE hDevice, void* dxObject, GLuint name, GLenum type, GLenum access);
typedef BOOL(WINAPI* PFN_wglDXUnregisterObjectNV)(HANDLE hDevice, HANDLE hObject);
typedef BOOL(WINAPI* PFN_wglDXLockObjectsNV)(HANDLE hDevice, GLint count, HANDLE* hObjects);
typedef BOOL(WINAPI* PFN_wglDXUnlockObjectsNV)(HANDLE hDevice, GLint count, HANDLE* hObjects);

/* Narrow dependency bundle for the context-bound GL/D3D resource owner. The
   draw unit owns dynamic symbol loading and passes only the operations needed
   for cleanup/synchronization; no resource module global aliases GL names from
   another context. */
typedef struct NexusWindowsGlResourceApi {
  int is_amd;
  PFN_glFenceSync glFenceSync;
  PFN_glClientWaitSync glClientWaitSync;
  PFN_glDeleteSync glDeleteSync;
  PFN_glDeleteMemoryObjectsEXT glDeleteMemoryObjectsEXT;
  PFN_wglDXCloseDeviceNV wglDXCloseDeviceNV;
  PFN_wglDXUnregisterObjectNV wglDXUnregisterObjectNV;
  PFN_wglDXUnlockObjectsNV wglDXUnlockObjectsNV;
} NexusWindowsGlResourceApi;

int nexus_gl_global_quarantine_store(HGLRC context,
                                     GLuint* program,
                                     GLuint* vao,
                                     GLuint* vbo,
                                     GLuint* sampler);
int nexus_gl_global_quarantine_active(void);
int nexus_gl_global_quarantine_saturated(void);

int nexus_gl_resource_entry_matches_current(const NexusWindowsGlRingImport* entry);
int nexus_gl_resource_entry_empty(const NexusWindowsGlRingImport* entry);
int nexus_gl_resource_entry_drawable(const NexusWindowsGlRingImport* entry);
void nexus_gl_resource_invalidate_poisoned_cache(
    NexusWindowsCefGpuSlot* slot,
    const NexusWindowsGlRingImport* entry);
int nexus_gl_resource_release_entry_mutex(NexusWindowsGlRingImport* entry);
int nexus_gl_resource_try_finish_pending_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry);
void nexus_gl_resource_drop_pending_sync_keep_mutex(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry);
int nexus_gl_resource_defer_ext_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry);
void nexus_gl_resource_drain_slot_pending_releases(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot);
int nexus_gl_resource_prepare_entry_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry);
int nexus_gl_resource_free_entry(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry);
int nexus_gl_resource_retire_entry(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry);

int nexus_gl_resource_evict_abandoned_entry(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot,
    int ring_index,
    NexusWindowsGlRingImport* entry,
    char* message,
    uint32_t message_size);
void nexus_gl_resource_drain_garbage(const NexusWindowsGlResourceApi* api);
int nexus_gl_resource_quarantine_garbage_for_shutdown(
    const NexusWindowsGlResourceApi* api,
    int can_free);
int nexus_gl_resource_release_ring(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot);
int nexus_gl_resource_release_slot(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot,
    int have_context);

#endif /* NEXUS_WEB_BRIDGE_WINDOWS_GL_INTERNAL_H_ */
