/* Windows OpenGL zero-copy path.

   When Blender runs the OpenGL GPU backend (its Windows default), the Vulkan
   import path cannot run. This translation unit imports the helper's shared
   D3D11 ring texture straight into a sampleable GL texture and draws it with a
   self-contained GL program. It never touches a Blender symbol (truly raw GL),
   so it stays valid across Blender versions and carries no PDB dependency.

   Two GPU-only import routes, in preference order, never a CPU upload:
     1. GL_EXT_memory_object_win32: import the NT handle as a GL memory object
        and bind a dedicated, optimally tiled GL_RGBA8 texture over it.
     2. WGL_NV_DX_interop2: open the shared texture as an ID3D11Texture2D and
        register it as a GL texture, locking/unlocking around each sample.
   Cross-process synchronisation for both routes is the producer's
   IDXGIKeyedMutex (key 0), obtained via OpenSharedResource1; the GL keyed-mutex
   extension is deliberately not used (only NVIDIA exposes it). When neither
   route is available the path reports unsupported so the caller can ask the user
   to switch to Vulkan, exactly as the design forbids any CPU fallback. */

#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#define CINTERFACE

#include "nexus_web_bridge_windows_gl_internal.h"

#include <d3d11_4.h>

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Cross-process keyed-mutex acquire ceiling. The producer holds the mutex only
   for its brief copy and releases with a non-blocking (timeout 0) acquire on its
   side, so the consumer acquire returns near-instantly in steady state; this is
   only a safety ceiling against a producer that died mid-write. */
enum { NEXUS_GL_ACQUIRE_TIMEOUT_MS = 1000 };

typedef struct NexusGlApi {
  PFN_glActiveTexture glActiveTexture;
  PFN_glGenBuffers glGenBuffers;
  PFN_glBindBuffer glBindBuffer;
  PFN_glBufferData glBufferData;
  PFN_glDeleteBuffers glDeleteBuffers;
  PFN_glGenVertexArrays glGenVertexArrays;
  PFN_glBindVertexArray glBindVertexArray;
  PFN_glDeleteVertexArrays glDeleteVertexArrays;
  PFN_glEnableVertexAttribArray glEnableVertexAttribArray;
  PFN_glVertexAttribPointer glVertexAttribPointer;
  PFN_glCreateShader glCreateShader;
  PFN_glShaderSource glShaderSource;
  PFN_glCompileShader glCompileShader;
  PFN_glGetShaderiv glGetShaderiv;
  PFN_glAttachShader glAttachShader;
  PFN_glDeleteShader glDeleteShader;
  PFN_glCreateProgram glCreateProgram;
  PFN_glLinkProgram glLinkProgram;
  PFN_glGetProgramiv glGetProgramiv;
  PFN_glUseProgram glUseProgram;
  PFN_glDeleteProgram glDeleteProgram;
  PFN_glGetUniformLocation glGetUniformLocation;
  PFN_glUniform1i glUniform1i;
  PFN_glUniform2f glUniform2f;
  PFN_glBlendEquationSeparate glBlendEquationSeparate;
  PFN_glBlendFuncSeparate glBlendFuncSeparate;
  PFN_glGetStringi glGetStringi;
  PFN_glGenSamplers glGenSamplers;
  PFN_glDeleteSamplers glDeleteSamplers;
  PFN_glSamplerParameteri glSamplerParameteri;
  PFN_glBindSampler glBindSampler;
  PFN_glFenceSync glFenceSync;
  PFN_glClientWaitSync glClientWaitSync;
  PFN_glDeleteSync glDeleteSync;
  PFN_glCreateMemoryObjectsEXT glCreateMemoryObjectsEXT;
  PFN_glDeleteMemoryObjectsEXT glDeleteMemoryObjectsEXT;
  PFN_glMemoryObjectParameterivEXT glMemoryObjectParameterivEXT;
  PFN_glTexStorageMem2DEXT glTexStorageMem2DEXT;
  PFN_glImportMemoryWin32HandleEXT glImportMemoryWin32HandleEXT;
  PFN_glGetUnsignedBytevEXT glGetUnsignedBytevEXT;
  PFN_wglDXOpenDeviceNV wglDXOpenDeviceNV;
  PFN_wglDXCloseDeviceNV wglDXCloseDeviceNV;
  PFN_wglDXRegisterObjectNV wglDXRegisterObjectNV;
  PFN_wglDXUnregisterObjectNV wglDXUnregisterObjectNV;
  PFN_wglDXLockObjectsNV wglDXLockObjectsNV;
  PFN_wglDXUnlockObjectsNV wglDXUnlockObjectsNV;
} NexusGlApi;

static NexusGlApi g_gl;
static int g_gl_loaded = 0;
static int g_gl_funcs_ok = 0;
static HGLRC g_gl_context = NULL;

/* 0 = unset, 1 = EXT_memory_object, 2 = NV_DX_interop. The route only ever
   advances 1 -> 2: any failed EXT import downgrades to NV interop (when
   available) for that import and all later ones, so a driver that exposes the
   EXT extension but rejects a D3D11 image import is handled. Once on route 2 the
   EXT path is never retried. */
static int g_gl_route = 0;

/* AMD's GL driver crashes inside wglDXUnregisterObjectNV when unregistering a GL
   texture, so on AMD the NV-interop registration and its GL texture are leaked at
   generation change/teardown instead of being unregistered and deleted. Detected
   once from GL_VENDOR; only the NV-interop route on AMD is affected, never the
   NVIDIA or EXT_memory_object paths. */
static int g_gl_vendor_checked = 0;
static int g_gl_is_amd = 0;

static ID3D11Device* g_d3d_device = NULL;
static ID3D11Device1* g_d3d_device1 = NULL;
static ID3D11DeviceContext* g_d3d_context = NULL;
static LUID g_d3d_luid;
static int g_d3d_has_luid = 0;

static GLuint g_program = 0;
static GLuint g_vao = 0;
static GLuint g_vbo = 0;
static GLuint g_sampler = 0;
static GLint g_uniform_viewport = -1;
static GLint g_uniform_tex = -1;
static GLint g_uniform_swizzle = -1;
static GLint g_uniform_decode_srgb = -1;
static int g_program_ready = 0;

static const char* const NEXUS_GL_VERTEX_SHADER_SRC =
    "#version 330 core\n"
    "layout(location=0) in vec2 a_pos;\n"
    "layout(location=1) in vec2 a_uv;\n"
    "uniform vec2 u_viewport;\n"
    "out vec2 v_uv;\n"
    "void main(){\n"
    "  vec2 ndc = vec2(a_pos.x / u_viewport.x * 2.0 - 1.0,\n"
    "                  a_pos.y / u_viewport.y * 2.0 - 1.0);\n"
    "  gl_Position = vec4(ndc, 0.0, 1.0);\n"
    "  v_uv = a_uv;\n"
    "}\n";

static const char* const NEXUS_GL_FRAGMENT_SHADER_SRC =
    "#version 330 core\n"
    "in vec2 v_uv;\n"
    "uniform sampler2D u_tex;\n"
    "uniform int u_swizzle_bgra;\n"
    "uniform int u_decode_srgb;\n"
    "out vec4 frag;\n"
    "void main(){\n"
    "  vec4 c = texture(u_tex, v_uv);\n"
    "  vec4 s = (u_swizzle_bgra != 0) ? c.bgra : c.rgba;\n"
    "  if (u_decode_srgb != 0) {\n"
    /* For *_SRGB DXGI sources the Vulkan path's blit decodes sRGB->linear into
       its UNORM target, so the consumer composites linear values. Match that
       here (the rgb channels carry the producer's premultiplied bytes, decoded
       the same way the blit decodes the stored bytes); leave alpha linear. */
    "    vec3 lo = s.rgb / 12.92;\n"
    "    vec3 hi = pow((s.rgb + 0.055) / 1.055, vec3(2.4));\n"
    "    s.rgb = mix(hi, lo, step(s.rgb, vec3(0.04045)));\n"
    "  }\n"
    "  frag = s;\n"
    "}\n";

static int nexus_gl_have_context(void) {
  return wglGetCurrentContext() != NULL;
}

static int nexus_gl_current_identity(HGLRC* context) {
  if (context == NULL) {
    return 0;
  }
  *context = wglGetCurrentContext();
  return *context != NULL;
}

static int nexus_gl_identity_matches(HGLRC context) {
  return context == g_gl_context;
}

static int nexus_gl_bind_slot_to_current_context(NexusWindowsCefGpuSlot* slot) {
  HGLRC context;
  if (slot == NULL || !nexus_gl_current_identity(&context)) {
    return 0;
  }
  if (slot->gl_context != 0u &&
      slot->gl_context != (uint64_t)(uintptr_t)context) {
    /* The descriptor/frame counter remains valid, but its cached GL texture does
       not. Preserve each host-owned source handle so the same authenticated frame
       can be imported transactionally into the replacement context. */
    slot->gl_last_ring_slot = -1;
    slot->last_frame_text_len = 0u;
  }
  slot->gl_context = (uint64_t)(uintptr_t)context;
  return 1;
}

static int nexus_gl_abandon_global_context_state(void) {
  /* The previous context is not current, so its GL names cannot be deleted
     safely. Move every alias into a bounded process-lifetime owner before the
     new context is allowed to reuse numeric GL names. */
  if (!nexus_gl_global_quarantine_store(
          g_gl_context, &g_program, &g_vao, &g_vbo, &g_sampler)) {
    return 0;
  }
  g_program_ready = 0;
  if (g_d3d_context != NULL) {
    ID3D11DeviceContext_Release(g_d3d_context);
    g_d3d_context = NULL;
  }
  if (g_d3d_device1 != NULL) {
    ID3D11Device1_Release(g_d3d_device1);
    g_d3d_device1 = NULL;
  }
  if (g_d3d_device != NULL) {
    ID3D11Device_Release(g_d3d_device);
    g_d3d_device = NULL;
  }
  g_d3d_has_luid = 0;
  g_gl_route = 0;
  g_gl_vendor_checked = 0;
  g_gl_is_amd = 0;
  memset(&g_gl, 0, sizeof(g_gl));
  g_gl_loaded = 0;
  g_gl_funcs_ok = 0;
  return 1;
}

static void nexus_gl_detect_vendor(void) {
  const GLubyte* vendor;
  if (g_gl_vendor_checked) {
    return;
  }
  g_gl_vendor_checked = 1;
  vendor = glGetString(GL_VENDOR);
  if (vendor != NULL) {
    const char* text = (const char*)vendor;
    if (strstr(text, "AMD") != NULL || strstr(text, "ATI") != NULL ||
        strstr(text, "Advanced Micro Devices") != NULL) {
      g_gl_is_amd = 1;
    }
  }
}

#define NEXUS_GL_LOAD(name) (g_gl.name = (PFN_##name)wglGetProcAddress(#name))

static int nexus_gl_load_functions(void) {
  HGLRC context;
  if (!nexus_gl_current_identity(&context)) {
    return 0;
  }
  if (g_gl_loaded && nexus_gl_identity_matches(context)) {
    return g_gl_funcs_ok;
  }
  if (nexus_gl_global_quarantine_saturated()) {
    return 0;
  }
  if (g_gl_context != NULL && !nexus_gl_identity_matches(context)) {
    if (!nexus_gl_abandon_global_context_state()) {
      return 0;
    }
  }
  g_gl_context = context;
  g_gl_loaded = 1;
  NEXUS_GL_LOAD(glActiveTexture);
  NEXUS_GL_LOAD(glGenBuffers);
  NEXUS_GL_LOAD(glBindBuffer);
  NEXUS_GL_LOAD(glBufferData);
  NEXUS_GL_LOAD(glDeleteBuffers);
  NEXUS_GL_LOAD(glGenVertexArrays);
  NEXUS_GL_LOAD(glBindVertexArray);
  NEXUS_GL_LOAD(glDeleteVertexArrays);
  NEXUS_GL_LOAD(glEnableVertexAttribArray);
  NEXUS_GL_LOAD(glVertexAttribPointer);
  NEXUS_GL_LOAD(glCreateShader);
  NEXUS_GL_LOAD(glShaderSource);
  NEXUS_GL_LOAD(glCompileShader);
  NEXUS_GL_LOAD(glGetShaderiv);
  NEXUS_GL_LOAD(glAttachShader);
  NEXUS_GL_LOAD(glDeleteShader);
  NEXUS_GL_LOAD(glCreateProgram);
  NEXUS_GL_LOAD(glLinkProgram);
  NEXUS_GL_LOAD(glGetProgramiv);
  NEXUS_GL_LOAD(glUseProgram);
  NEXUS_GL_LOAD(glDeleteProgram);
  NEXUS_GL_LOAD(glGetUniformLocation);
  NEXUS_GL_LOAD(glUniform1i);
  NEXUS_GL_LOAD(glUniform2f);
  NEXUS_GL_LOAD(glBlendEquationSeparate);
  NEXUS_GL_LOAD(glBlendFuncSeparate);
  NEXUS_GL_LOAD(glGetStringi);
  NEXUS_GL_LOAD(glGenSamplers);
  NEXUS_GL_LOAD(glDeleteSamplers);
  NEXUS_GL_LOAD(glSamplerParameteri);
  NEXUS_GL_LOAD(glBindSampler);
  NEXUS_GL_LOAD(glFenceSync);
  NEXUS_GL_LOAD(glClientWaitSync);
  NEXUS_GL_LOAD(glDeleteSync);
  NEXUS_GL_LOAD(glCreateMemoryObjectsEXT);
  NEXUS_GL_LOAD(glDeleteMemoryObjectsEXT);
  NEXUS_GL_LOAD(glMemoryObjectParameterivEXT);
  NEXUS_GL_LOAD(glTexStorageMem2DEXT);
  NEXUS_GL_LOAD(glImportMemoryWin32HandleEXT);
  NEXUS_GL_LOAD(glGetUnsignedBytevEXT);
  NEXUS_GL_LOAD(wglDXOpenDeviceNV);
  NEXUS_GL_LOAD(wglDXCloseDeviceNV);
  NEXUS_GL_LOAD(wglDXRegisterObjectNV);
  NEXUS_GL_LOAD(wglDXUnregisterObjectNV);
  NEXUS_GL_LOAD(wglDXLockObjectsNV);
  NEXUS_GL_LOAD(wglDXUnlockObjectsNV);
  /* Base set required by the draw program and state save/restore. Route-specific
     EXT/NV entry points are validated separately when a route is chosen. */
  /* Bitwise conjunction is intentional: these are side-effect-free boolean
     availability bits, not control flow. Keeping the symbol inventory linear
     makes additions auditable without turning a table check into branch debt. */
  g_gl_funcs_ok = (g_gl.glActiveTexture != NULL) & (g_gl.glGenBuffers != NULL) &
                  (g_gl.glBindBuffer != NULL) & (g_gl.glBufferData != NULL) &
                  (g_gl.glDeleteBuffers != NULL) & (g_gl.glGenVertexArrays != NULL) &
                  (g_gl.glBindVertexArray != NULL) & (g_gl.glDeleteVertexArrays != NULL) &
                  (g_gl.glEnableVertexAttribArray != NULL) & (g_gl.glVertexAttribPointer != NULL) &
                  (g_gl.glCreateShader != NULL) & (g_gl.glShaderSource != NULL) &
                  (g_gl.glCompileShader != NULL) & (g_gl.glGetShaderiv != NULL) &
                  (g_gl.glAttachShader != NULL) & (g_gl.glDeleteShader != NULL) &
                  (g_gl.glCreateProgram != NULL) & (g_gl.glLinkProgram != NULL) &
                  (g_gl.glGetProgramiv != NULL) & (g_gl.glUseProgram != NULL) &
                  (g_gl.glDeleteProgram != NULL) & (g_gl.glGetUniformLocation != NULL) &
                  (g_gl.glUniform1i != NULL) & (g_gl.glUniform2f != NULL) &
                  (g_gl.glBlendEquationSeparate != NULL) & (g_gl.glBlendFuncSeparate != NULL) &
                  (g_gl.glGetStringi != NULL) & (g_gl.glGenSamplers != NULL) &
                  (g_gl.glDeleteSamplers != NULL) & (g_gl.glSamplerParameteri != NULL) &
                  (g_gl.glBindSampler != NULL);
  nexus_gl_detect_vendor();
  return g_gl_funcs_ok;
}

static int nexus_gl_cleanup_matches_current_context(void) {
  return g_gl_context && wglGetCurrentContext() == g_gl_context;
}

int nexus_bridge_gl_waits_for_owner(void) {
  return g_gl_context && !nexus_gl_cleanup_matches_current_context();
}

static int nexus_gl_has_extension(const char* name) {
  GLint count = 0;
  GLint index;
  if (g_gl.glGetStringi == NULL) {
    return 0;
  }
  glGetIntegerv(GL_NUM_EXTENSIONS, &count);
  for (index = 0; index < count; index++) {
    const GLubyte* ext = g_gl.glGetStringi(GL_EXTENSIONS, (GLuint)index);
    if (ext != NULL && strcmp((const char*)ext, name) == 0) {
      return 1;
    }
  }
  return 0;
}

static int nexus_gl_route1_available(void) {
  return g_gl.glCreateMemoryObjectsEXT != NULL && g_gl.glImportMemoryWin32HandleEXT != NULL &&
         g_gl.glTexStorageMem2DEXT != NULL && g_gl.glMemoryObjectParameterivEXT != NULL &&
         g_gl.glDeleteMemoryObjectsEXT != NULL &&
         nexus_gl_has_extension("GL_EXT_memory_object") &&
         nexus_gl_has_extension("GL_EXT_memory_object_win32");
}

static int nexus_gl_route2_available(void) {
  return g_gl.wglDXOpenDeviceNV != NULL && g_gl.wglDXRegisterObjectNV != NULL &&
         g_gl.wglDXUnregisterObjectNV != NULL && g_gl.wglDXLockObjectsNV != NULL &&
         g_gl.wglDXUnlockObjectsNV != NULL && g_gl.wglDXCloseDeviceNV != NULL;
}

static int nexus_gl_select_route(void) {
  if (g_gl_route != 0) {
    return 1;
  }
  if (nexus_gl_route1_available()) {
    g_gl_route = 1;
    return 1;
  }
  if (nexus_gl_route2_available()) {
    g_gl_route = 2;
    return 1;
  }
  return 0;
}

static void nexus_gl_read_device_luid(void) {
  IDXGIDevice* dxgi_device = NULL;
  IDXGIAdapter* adapter = NULL;
  DXGI_ADAPTER_DESC desc;
  g_d3d_has_luid = 0;
  if (g_d3d_device == NULL) {
    return;
  }
  if (FAILED(ID3D11Device_QueryInterface(g_d3d_device, &IID_IDXGIDevice, (void**)&dxgi_device)) ||
      dxgi_device == NULL) {
    return;
  }
  if (SUCCEEDED(IDXGIDevice_GetAdapter(dxgi_device, &adapter)) && adapter != NULL) {
    memset(&desc, 0, sizeof(desc));
    if (SUCCEEDED(IDXGIAdapter_GetDesc(adapter, &desc))) {
      g_d3d_luid = desc.AdapterLuid;
      g_d3d_has_luid = 1;
    }
    IDXGIAdapter_Release(adapter);
  }
  IDXGIDevice_Release(dxgi_device);
}

static int nexus_gl_read_context_luid(LUID* luid) {
  GLubyte bytes[8];
  if (luid == NULL || g_gl.glGetUnsignedBytevEXT == NULL) {
    return 0;
  }
  /* GL_DEVICE_LUID_EXT is only an accepted pname when GL_EXT_memory_object_win32
     (or _semaphore_win32) is present; the base GL_EXT_memory_object string
     defines glGetUnsignedBytevEXT but not this token. Gating on the base string
     would issue GL_INVALID_ENUM on a base-only driver. */
  if (!nexus_gl_has_extension("GL_EXT_memory_object_win32")) {
    return 0;
  }
  memset(bytes, 0, sizeof(bytes));
  while (glGetError() != GL_NO_ERROR) {
  }
  g_gl.glGetUnsignedBytevEXT(GL_DEVICE_LUID_EXT, bytes);
  if (glGetError() != GL_NO_ERROR) {
    return 0;
  }
  memcpy(luid, bytes, sizeof(*luid) < sizeof(bytes) ? sizeof(*luid) : sizeof(bytes));
  return 1;
}

static IDXGIAdapter1* nexus_gl_find_adapter_for_luid(const LUID* luid) {
  IDXGIFactory1* factory = NULL;
  IDXGIAdapter1* adapter = NULL;
  IDXGIAdapter1* match = NULL;
  UINT index = 0;
  if (luid == NULL) {
    return NULL;
  }
  if (FAILED(CreateDXGIFactory1(&IID_IDXGIFactory1, (void**)&factory)) || factory == NULL) {
    return NULL;
  }
  while (IDXGIFactory1_EnumAdapters1(factory, index, &adapter) == S_OK) {
    DXGI_ADAPTER_DESC1 desc;
    memset(&desc, 0, sizeof(desc));
    if (SUCCEEDED(IDXGIAdapter1_GetDesc1(adapter, &desc)) &&
        memcmp(&desc.AdapterLuid, luid, sizeof(LUID)) == 0) {
      match = adapter;
      break;
    }
    IDXGIAdapter1_Release(adapter);
    index++;
  }
  IDXGIFactory1_Release(factory);
  return match;
}

static UINT nexus_gl_count_hardware_adapters(void) {
  IDXGIFactory1* factory = NULL;
  IDXGIAdapter1* adapter = NULL;
  UINT index = 0;
  UINT count = 0;
  if (FAILED(CreateDXGIFactory1(&IID_IDXGIFactory1, (void**)&factory)) || factory == NULL) {
    return 0;
  }
  while (IDXGIFactory1_EnumAdapters1(factory, index, &adapter) == S_OK) {
    DXGI_ADAPTER_DESC1 desc;
    memset(&desc, 0, sizeof(desc));
    if (SUCCEEDED(IDXGIAdapter1_GetDesc1(adapter, &desc)) &&
        (desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) == 0u) {
      count++;
    }
    IDXGIAdapter1_Release(adapter);
    index++;
  }
  IDXGIFactory1_Release(factory);
  return count;
}

static int nexus_gl_ensure_device(void) {
  D3D_FEATURE_LEVEL levels[2];
  D3D_FEATURE_LEVEL obtained = (D3D_FEATURE_LEVEL)0;
  ID3D11Device* device = NULL;
  ID3D11DeviceContext* context = NULL;
  ID3D11Device1* device1 = NULL;
  ID3D11Multithread* multithread = NULL;
  IDXGIAdapter1* adapter = NULL;
  LUID context_luid;
  HRESULT hr;
  if (g_d3d_device1 != NULL) {
    return 1;
  }
  /* Align the D3D device to Blender's GL adapter so the shared handle (which is
     single-adapter) opens and both APIs sample the same physical GPU. When the
     GL driver does not expose the LUID we can only fall back to the default
     hardware adapter, which is necessarily the GL context's on a single-GPU
     machine. With more than one hardware GPU and no LUID to align against, the
     default adapter may differ from the GL context's card and a cross-adapter
     import is undefined, so refuse per the design's hard rule (the caller asks
     the user to switch to Vulkan / update the driver) rather than risk a silent
     wrong-GPU import. */
  if (nexus_gl_read_context_luid(&context_luid)) {
    adapter = nexus_gl_find_adapter_for_luid(&context_luid);
  }
  else if (nexus_gl_count_hardware_adapters() > 1u) {
    return 0;
  }
  levels[0] = D3D_FEATURE_LEVEL_11_1;
  levels[1] = D3D_FEATURE_LEVEL_11_0;
  /* No SINGLETHREADED flag: GL and D3D touch this device from interleaved call
     sites, so it must be created multithread-safe and then explicitly protected
     below to avoid random heap corruption. */
  hr = D3D11CreateDevice(
      (IDXGIAdapter*)adapter,
      adapter != NULL ? D3D_DRIVER_TYPE_UNKNOWN : D3D_DRIVER_TYPE_HARDWARE,
      NULL,
      0,
      levels,
      2,
      D3D11_SDK_VERSION,
      &device,
      &obtained,
      &context);
  if (adapter != NULL) {
    IDXGIAdapter1_Release(adapter);
  }
  if (FAILED(hr) || device == NULL || context == NULL) {
    if (context != NULL) {
      ID3D11DeviceContext_Release(context);
    }
    if (device != NULL) {
      ID3D11Device_Release(device);
    }
    return 0;
  }
  if (FAILED(ID3D11Device_QueryInterface(device, &IID_ID3D11Device1, (void**)&device1)) ||
      device1 == NULL) {
    ID3D11DeviceContext_Release(context);
    ID3D11Device_Release(device);
    return 0;
  }
  if (FAILED(ID3D11DeviceContext_QueryInterface(
          context, &IID_ID3D11Multithread, (void**)&multithread)) ||
      multithread == NULL) {
    /* The device is shared between the GL draw thread and D3D calls; running it
       without multithread protection risks random heap corruption, so a failed
       protection query is fail-closed (report unsupported) rather than committing
       an unprotected device. */
    ID3D11Device1_Release(device1);
    ID3D11DeviceContext_Release(context);
    ID3D11Device_Release(device);
    return 0;
  }
  ID3D11Multithread_SetMultithreadProtected(multithread, TRUE);
  ID3D11Multithread_Release(multithread);
  g_d3d_device = device;
  g_d3d_device1 = device1;
  g_d3d_context = context;
  nexus_gl_read_device_luid();
  return 1;
}

static GLuint nexus_gl_compile_shader(GLenum type, const char* source) {
  GLuint shader = g_gl.glCreateShader(type);
  GLint status = 0;
  const GLchar* src = source;
  if (shader == 0) {
    return 0;
  }
  g_gl.glShaderSource(shader, 1, &src, NULL);
  g_gl.glCompileShader(shader);
  g_gl.glGetShaderiv(shader, GL_COMPILE_STATUS, &status);
  if (status == 0) {
    g_gl.glDeleteShader(shader);
    return 0;
  }
  return shader;
}

static int nexus_gl_ensure_program(void) {
  GLuint vertex_shader;
  GLuint fragment_shader;
  GLuint program;
  GLuint vao = 0;
  GLuint vbo = 0;
  GLuint sampler = 0;
  GLint status = 0;
  /* g_program_ready is latched 1 only after a fully successful build, so a
     transient GL failure (context loss / device reset) leaves it 0 and the next
     draw retries instead of wedging the path permanently. All GL objects are
     created in locals and only committed to the globals at the end, so a
     mid-build failure frees everything and leaks nothing. */
  if (g_program_ready) {
    return 1;
  }
  vertex_shader = nexus_gl_compile_shader(GL_VERTEX_SHADER, NEXUS_GL_VERTEX_SHADER_SRC);
  fragment_shader = nexus_gl_compile_shader(GL_FRAGMENT_SHADER, NEXUS_GL_FRAGMENT_SHADER_SRC);
  if (vertex_shader == 0 || fragment_shader == 0) {
    if (vertex_shader != 0) {
      g_gl.glDeleteShader(vertex_shader);
    }
    if (fragment_shader != 0) {
      g_gl.glDeleteShader(fragment_shader);
    }
    return 0;
  }
  program = g_gl.glCreateProgram();
  if (program == 0) {
    g_gl.glDeleteShader(vertex_shader);
    g_gl.glDeleteShader(fragment_shader);
    return 0;
  }
  g_gl.glAttachShader(program, vertex_shader);
  g_gl.glAttachShader(program, fragment_shader);
  g_gl.glLinkProgram(program);
  g_gl.glDeleteShader(vertex_shader);
  g_gl.glDeleteShader(fragment_shader);
  g_gl.glGetProgramiv(program, GL_LINK_STATUS, &status);
  if (status == 0) {
    g_gl.glDeleteProgram(program);
    return 0;
  }
  g_gl.glGenVertexArrays(1, &vao);
  g_gl.glGenBuffers(1, &vbo);
  g_gl.glGenSamplers(1, &sampler);
  if (vao == 0 || vbo == 0 || sampler == 0) {
    g_gl.glDeleteProgram(program);
    if (vao != 0) {
      g_gl.glDeleteVertexArrays(1, &vao);
    }
    if (vbo != 0) {
      g_gl.glDeleteBuffers(1, &vbo);
    }
    if (sampler != 0) {
      g_gl.glDeleteSamplers(1, &sampler);
    }
    return 0;
  }
  /* Own sampler object so the imported texture's filter/wrap are authoritative
     regardless of any sampler Blender left bound on the unit, and so the NV
     interop texture's own object state is never written while it is unlocked. */
  g_gl.glSamplerParameteri(sampler, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
  g_gl.glSamplerParameteri(sampler, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
  g_gl.glSamplerParameteri(sampler, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
  g_gl.glSamplerParameteri(sampler, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
  g_gl.glBindVertexArray(vao);
  g_gl.glBindBuffer(GL_ARRAY_BUFFER, vbo);
  g_gl.glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)(sizeof(float) * 24), NULL, GL_DYNAMIC_DRAW);
  g_gl.glEnableVertexAttribArray(0);
  g_gl.glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, (GLsizei)(4 * sizeof(float)), (const void*)0);
  g_gl.glEnableVertexAttribArray(1);
  g_gl.glVertexAttribPointer(
      1, 2, GL_FLOAT, GL_FALSE, (GLsizei)(4 * sizeof(float)), (const void*)(2 * sizeof(float)));
  g_gl.glBindVertexArray(0);
  g_gl.glBindBuffer(GL_ARRAY_BUFFER, 0);
  g_program = program;
  g_vao = vao;
  g_vbo = vbo;
  g_sampler = sampler;
  g_uniform_viewport = g_gl.glGetUniformLocation(program, "u_viewport");
  g_uniform_tex = g_gl.glGetUniformLocation(program, "u_tex");
  g_uniform_swizzle = g_gl.glGetUniformLocation(program, "u_swizzle_bgra");
  g_uniform_decode_srgb = g_gl.glGetUniformLocation(program, "u_decode_srgb");
  g_program_ready = 1;
  return 1;
}

static NexusWindowsGlResourceApi nexus_gl_resource_api(void) {
  NexusWindowsGlResourceApi api;
  memset(&api, 0, sizeof(api));
  api.is_amd = g_gl_is_amd;
  api.glFenceSync = g_gl.glFenceSync;
  api.glClientWaitSync = g_gl.glClientWaitSync;
  api.glDeleteSync = g_gl.glDeleteSync;
  api.glDeleteMemoryObjectsEXT = g_gl.glDeleteMemoryObjectsEXT;
  api.wglDXCloseDeviceNV = g_gl.wglDXCloseDeviceNV;
  api.wglDXUnregisterObjectNV = g_gl.wglDXUnregisterObjectNV;
  api.wglDXUnlockObjectsNV = g_gl.wglDXUnlockObjectsNV;
  return api;
}

int nexus_bridge_gl_release_slot(NexusWindowsCefGpuSlot* slot) {
  const int have_context = nexus_gl_cleanup_matches_current_context();
  NexusWindowsGlResourceApi api;
  if (slot == NULL) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
  }
  api = nexus_gl_resource_api();
  if (have_context) {
    nexus_gl_resource_drain_garbage(&api);
  }
  return nexus_gl_resource_release_slot(&api, slot, have_context);
}

int nexus_bridge_gl_finish_shutdown(void) {
  NexusWindowsGlResourceApi api;
  int resources_complete;
  int global_names_owned = 1;
  if (nexus_gl_cleanup_matches_current_context()) {
    api = nexus_gl_resource_api();
    resources_complete =
        nexus_gl_resource_quarantine_garbage_for_shutdown(&api, 1);
    if (g_vbo != 0 && g_gl.glDeleteBuffers != NULL) {
      g_gl.glDeleteBuffers(1, &g_vbo);
      g_vbo = 0;
    }
    if (g_vao != 0 && g_gl.glDeleteVertexArrays != NULL) {
      g_gl.glDeleteVertexArrays(1, &g_vao);
      g_vao = 0;
    }
    if (g_sampler != 0 && g_gl.glDeleteSamplers != NULL) {
      g_gl.glDeleteSamplers(1, &g_sampler);
      g_sampler = 0;
    }
    if (g_program != 0 && g_gl.glDeleteProgram != NULL) {
      g_gl.glDeleteProgram(g_program);
      g_program = 0;
    }
    global_names_owned = nexus_gl_global_quarantine_store(
        g_gl_context, &g_program, &g_vao, &g_vbo, &g_sampler);
  } else {
    /* Without the exact owning context, isolate every unresolved entry and
       global GL name in bounded process-lifetime owners. They are never
       revisited even if Windows reuses an HGLRC or HANDLE value. */
    api = nexus_gl_resource_api();
    resources_complete =
        nexus_gl_resource_quarantine_garbage_for_shutdown(&api, 0);
    global_names_owned = nexus_gl_global_quarantine_store(
        g_gl_context, &g_program, &g_vao, &g_vbo, &g_sampler);
  }
  if (!global_names_owned) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
  }
  /* The current names were deleted or transferred to a stable owner. Reset the
     active context state so a later surface can build a fresh GL/D3D graph. */
  g_vbo = 0;
  g_vao = 0;
  g_sampler = 0;
  g_program = 0;
  g_program_ready = 0;
  /* COM releases are valid without a GL context. */
  if (g_d3d_context != NULL) {
    ID3D11DeviceContext_Release(g_d3d_context);
    g_d3d_context = NULL;
  }
  if (g_d3d_device1 != NULL) {
    ID3D11Device1_Release(g_d3d_device1);
    g_d3d_device1 = NULL;
  }
  if (g_d3d_device != NULL) {
    ID3D11Device_Release(g_d3d_device);
    g_d3d_device = NULL;
  }
  g_d3d_has_luid = 0;
  g_gl_context = NULL;
  g_gl_route = 0;
  g_gl_vendor_checked = 0;
  g_gl_is_amd = 0;
  memset(&g_gl, 0, sizeof(g_gl));
  g_gl_loaded = 0;
  g_gl_funcs_ok = 0;
  if (!resources_complete || nexus_gl_global_quarantine_active()) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
  }
  return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
}

static int nexus_gl_parse_frame_luid(const char* frame_text, LUID* luid) {
  uint32_t low = 0;
  uint32_t high = 0;
  if (frame_text == NULL || luid == NULL) {
    return 0;
  }
  if (!nexus_bridge_parse_u32_auto(nexus_bridge_find_value(frame_text, "adapter_luid_low"), &low) ||
      !nexus_bridge_parse_u32_auto(nexus_bridge_find_value(frame_text, "adapter_luid_high"), &high)) {
    return 0;
  }
  luid->LowPart = (DWORD)low;
  luid->HighPart = (LONG)high;
  return 1;
}

static int nexus_gl_import_entry_ext_memory(NexusWindowsGlRingImport* entry,
                                            HANDLE handle,
                                            uint32_t width,
                                            uint32_t height,
                                            uint64_t d3d_texture,
                                            uint64_t keyed_mutex,
                                            char* message,
                                            uint32_t message_size) {
  GLuint memory = 0;
  GLuint texture = 0;
  GLint dedicated = GL_TRUE;
  while (glGetError() != GL_NO_ERROR) {
  }
  g_gl.glCreateMemoryObjectsEXT(1, &memory);
  if (memory == 0) {
    nexus_bridge_copy_message(message, message_size, "windows GL import create memory object failed");
    return 0;
  }
  g_gl.glMemoryObjectParameterivEXT(memory, GL_DEDICATED_MEMORY_OBJECT_EXT, &dedicated);
  g_gl.glImportMemoryWin32HandleEXT(memory, 0, GL_HANDLE_TYPE_D3D11_IMAGE_EXT, handle);
  if (glGetError() != GL_NO_ERROR) {
    g_gl.glDeleteMemoryObjectsEXT(1, &memory);
    nexus_bridge_copy_message(message, message_size, "windows GL import memory handle rejected");
    return 0;
  }
  glGenTextures(1, &texture);
  if (texture == 0) {
    g_gl.glDeleteMemoryObjectsEXT(1, &memory);
    nexus_bridge_copy_message(message, message_size, "windows GL import gen texture failed");
    return 0;
  }
  glBindTexture(GL_TEXTURE_2D, texture);
  /* Tiling must be set before immutable storage: D3D textures are optimally
     tiled, and the store cannot change tiling afterwards. */
  glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_TILING_EXT, GL_OPTIMAL_TILING_EXT);
  g_gl.glTexStorageMem2DEXT(GL_TEXTURE_2D, 1, GL_RGBA8, (GLsizei)width, (GLsizei)height, memory, 0);
  if (glGetError() != GL_NO_ERROR) {
    glBindTexture(GL_TEXTURE_2D, 0);
    glDeleteTextures(1, &texture);
    g_gl.glDeleteMemoryObjectsEXT(1, &memory);
    nexus_bridge_copy_message(message, message_size, "windows GL import tex storage mem failed");
    return 0;
  }
  glBindTexture(GL_TEXTURE_2D, 0);
  /* Filter/wrap come from the shared sampler object bound at draw time, not the
     texture's own parameters, so none are set here. */
  entry->d3d_texture = d3d_texture;
  entry->keyed_mutex = keyed_mutex;
  entry->interop_object = 0;
  entry->gl_texture = texture;
  entry->gl_memory = memory;
  return 1;
}

static int nexus_gl_import_entry_nv(NexusWindowsGlRingImport* entry,
                                    uint64_t d3d_texture,
                                    uint64_t keyed_mutex,
                                    char* message,
                                    uint32_t message_size) {
  GLuint texture = 0;
  HANDLE interop_device;
  HANDLE object;
  if (g_gl.wglDXOpenDeviceNV == NULL || g_gl.wglDXCloseDeviceNV == NULL ||
      g_d3d_device == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows GL interop device open failed");
    return 0;
  }
  interop_device = g_gl.wglDXOpenDeviceNV((void*)g_d3d_device);
  if (interop_device == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows GL interop device open failed");
    return 0;
  }
  glGenTextures(1, &texture);
  if (texture == 0) {
    (void)g_gl.wglDXCloseDeviceNV(interop_device);
    nexus_bridge_copy_message(message, message_size, "windows GL interop gen texture failed");
    return 0;
  }
  /* Bare texture name, no pre-allocated storage: immutable storage makes the
     registration fail on some drivers. READ_WRITE only declares intent; the real
     sync is the keyed mutex plus the per-frame lock/unlock. */
  object = g_gl.wglDXRegisterObjectNV(
      interop_device,
      (void*)(uintptr_t)d3d_texture,
      texture,
      GL_TEXTURE_2D,
      WGL_ACCESS_READ_WRITE_NV);
  if (object == NULL) {
    glDeleteTextures(1, &texture);
    (void)g_gl.wglDXCloseDeviceNV(interop_device);
    nexus_bridge_copy_message(message, message_size, "windows GL interop register object failed");
    return 0;
  }
  /* Do NOT touch the registered interop texture here: it is unlocked, and per
     WGL_NV_DX_interop accessing an unlocked interop object is undefined. Its
     filter/wrap come from the shared sampler object bound at draw time inside the
     lock. */
  entry->d3d_texture = d3d_texture;
  entry->keyed_mutex = keyed_mutex;
  entry->interop_device = (uint64_t)(uintptr_t)interop_device;
  entry->interop_object = (uint64_t)(uintptr_t)object;
  entry->gl_texture = texture;
  entry->gl_memory = 0;
  return 1;
}

static int nexus_gl_import_ring_entry(NexusWindowsGlRingImport* entry,
                                      HANDLE handle,
                                      uint32_t width,
                                      uint32_t height,
                                      char* message,
                                      uint32_t message_size) {
  ID3D11Texture2D* d3d_texture = NULL;
  IDXGIKeyedMutex* keyed_mutex = NULL;
  uint64_t d3d_texture_value;
  uint64_t keyed_mutex_value;
  int imported = 0;
  HRESULT hr;
  hr = ID3D11Device1_OpenSharedResource1(
      g_d3d_device1, handle, &IID_ID3D11Texture2D, (void**)&d3d_texture);
  if (FAILED(hr) || d3d_texture == NULL) {
    CloseHandle(handle);
    nexus_bridge_format_message(
        message, message_size, "windows GL OpenSharedResource1 failed hr=0x%08x", (unsigned int)hr);
    return 0;
  }
  hr = ID3D11Texture2D_QueryInterface(d3d_texture, &IID_IDXGIKeyedMutex, (void**)&keyed_mutex);
  if (FAILED(hr) || keyed_mutex == NULL) {
    ID3D11Texture2D_Release(d3d_texture);
    CloseHandle(handle);
    nexus_bridge_copy_message(message, message_size, "windows GL keyed mutex unavailable");
    return 0;
  }
  if (!nexus_gl_select_route()) {
    IDXGIKeyedMutex_Release(keyed_mutex);
    ID3D11Texture2D_Release(d3d_texture);
    CloseHandle(handle);
    nexus_bridge_copy_message(message, message_size, "windows GL no GPU interop route available");
    return 0;
  }
  d3d_texture_value = (uint64_t)(uintptr_t)d3d_texture;
  keyed_mutex_value = (uint64_t)(uintptr_t)keyed_mutex;
  if (g_gl_route == 1) {
    imported = nexus_gl_import_entry_ext_memory(
        entry, handle, width, height, d3d_texture_value, keyed_mutex_value, message, message_size);
    if (!imported && nexus_gl_route2_available()) {
      /* EXT import failed (some drivers expose the extension but reject a D3D11
         image import, possibly only for some allocations). Downgrade to NV
         interop for this import and all later ones. */
      g_gl_route = 2;
      imported = nexus_gl_import_entry_nv(
          entry, d3d_texture_value, keyed_mutex_value, message, message_size);
    }
  }
  else {
    imported = nexus_gl_import_entry_nv(
        entry, d3d_texture_value, keyed_mutex_value, message, message_size);
  }
  /* We own the handle the producer duplicated into this process. Both
     OpenSharedResource1 and the EXT import reference it internally, so it is
     closed exactly once here regardless of outcome. */
  CloseHandle(handle);
  if (!imported) {
    IDXGIKeyedMutex_Release(keyed_mutex);
    ID3D11Texture2D_Release(d3d_texture);
    return 0;
  }
  entry->gl_context = (uint64_t)(uintptr_t)wglGetCurrentContext();
  return 1;
}

typedef struct NexusGlFrameMetadata {
  char surface_id[256];
  char source_id[1024];
  LUID adapter_luid;
  uint64_t frame;
  uint64_t capture_counter;
  uint64_t texture_generation;
  uint64_t token_sequence;
  uint32_t ring_slot;
  uint32_t dxgi_format;
  uint32_t width;
  uint32_t height;
  uint32_t swizzle_bgra;
  uint32_t decode_srgb;
} NexusGlFrameMetadata;

static int nexus_gl_parse_frame_metadata(const NexusWindowsCefGpuSlot* slot,
                                         const char* frame_text,
                                         NexusGlFrameMetadata* metadata,
                                         char* message,
                                         uint32_t message_size) {
  uint64_t host_pid;
  int ring_ok;
  int format_ok;
  if (slot == NULL || frame_text == NULL || metadata == NULL) {
    return 0;
  }
  memset(metadata, 0, sizeof(*metadata));
  metadata->frame = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "frame"));
  if (!nexus_bridge_verify_frame_mac(slot, frame_text)) {
    nexus_bridge_format_message(
        message, message_size,
        "frame_mac windows GL frame authentication failed frame=%llu",
        (unsigned long long)metadata->frame);
    return 0;
  }
  nexus_bridge_copy_message(
      metadata->surface_id, (uint32_t)sizeof(metadata->surface_id),
      nexus_bridge_find_value(frame_text, "surface_id"));
  host_pid = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "host_pid"));
  metadata->capture_counter = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "capture_counter"));
  metadata->texture_generation = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "texture_generation"));
  metadata->token_sequence = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "token_sequence"));
  ring_ok = nexus_bridge_parse_u32_auto(
      nexus_bridge_find_value(frame_text, "ring_slot"),
      &metadata->ring_slot);
  format_ok = nexus_bridge_parse_u32_auto(
      nexus_bridge_find_value(frame_text, "format"), &metadata->dxgi_format);
  if (!nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "width"), &metadata->width) ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "height"), &metadata->height) ||
      metadata->width == 0u || metadata->height == 0u ||
      metadata->frame == 0u) {
    nexus_bridge_copy_message(message, message_size,
                              "windows GL frame metadata invalid");
    return 0;
  }
  if (!nexus_gl_extent_supported(
          metadata->width, metadata->height, message, message_size)) {
    return 0;
  }
  if (host_pid != (uint64_t)GetCurrentProcessId()) {
    nexus_bridge_format_message(
        message, message_size,
        "host_pid windows GL frame host mismatch frame=%llu got=%llu self=%lu",
        (unsigned long long)metadata->frame, (unsigned long long)host_pid,
        (unsigned long)GetCurrentProcessId());
    return 0;
  }
  if (!format_ok || !nexus_gl_format_swizzle(
                        metadata->dxgi_format, &metadata->swizzle_bgra)) {
    nexus_bridge_format_message(
        message, message_size,
        "windows GL frame format unsupported dxgi=%u frame=%llu surface=%s",
        metadata->dxgi_format, (unsigned long long)metadata->frame,
        metadata->surface_id);
    return 0;
  }
  metadata->decode_srgb =
      metadata->dxgi_format == NEXUS_GL_DXGI_R8G8B8A8_UNORM_SRGB ||
              metadata->dxgi_format == NEXUS_GL_DXGI_B8G8R8A8_UNORM_SRGB
          ? 1u
          : 0u;
  if (!ring_ok ||
      metadata->ring_slot >=
          (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX ||
      metadata->texture_generation == 0u) {
    nexus_bridge_format_message(
        message, message_size,
        "windows GL frame ring descriptor invalid gen=%llu slot=%u frame=%llu",
        (unsigned long long)metadata->texture_generation,
        metadata->ring_slot, (unsigned long long)metadata->frame);
    return 0;
  }
  if (metadata->token_sequence == 0u ||
      !nexus_gl_parse_frame_luid(frame_text, &metadata->adapter_luid)) {
    nexus_bridge_copy_message(
        message, message_size,
        metadata->token_sequence == 0u
            ? "windows GL frame source token missing"
            : "windows GL frame adapter LUID missing");
    return 0;
  }
  return 1;
}

static int nexus_gl_prepare_frame_device(NexusGlFrameMetadata* metadata,
                                         char* message,
                                         uint32_t message_size) {
  if (!nexus_gl_ensure_device()) {
    nexus_bridge_copy_message(message, message_size,
                              "windows GL D3D11 device unavailable");
    return 0;
  }
  if (g_d3d_has_luid &&
      memcmp(&metadata->adapter_luid, &g_d3d_luid, sizeof(LUID)) != 0) {
    nexus_bridge_format_message(
        message, message_size,
        "windows GL frame adapter LUID mismatch cef=%08x:%08x frame=%llu surface=%s",
        (unsigned int)metadata->adapter_luid.HighPart,
        (unsigned int)metadata->adapter_luid.LowPart,
        (unsigned long long)metadata->frame, metadata->surface_id);
    return 0;
  }
  nexus_bridge_format_message(
      metadata->source_id, (uint32_t)sizeof(metadata->source_id),
      "surface=%s gen=%llu ring=%u token=%llu frame=%llu capture=%llu size=%ux%u dxgi=%u",
      metadata->surface_id,
      (unsigned long long)metadata->texture_generation, metadata->ring_slot,
      (unsigned long long)metadata->token_sequence,
      (unsigned long long)metadata->frame,
      (unsigned long long)metadata->capture_counter, metadata->width,
      metadata->height, metadata->dxgi_format);
  return 1;
}

static int nexus_gl_check_frame_progress(NexusWindowsCefGpuSlot* slot,
                                         const NexusGlFrameMetadata* metadata,
                                         int entry_imported, int* out_ring_index,
                                         char* message, uint32_t message_size) {
  const int same_frame =
      slot->frame != 0u && metadata->frame == slot->frame &&
      strcmp(slot->source_id, metadata->source_id) == 0;
  if (same_frame && entry_imported) {
    slot->gl_swizzle_bgra = metadata->swizzle_bgra;
    slot->gl_decode_srgb = metadata->decode_srgb;
    slot->gl_last_ring_slot = (int32_t)metadata->ring_slot;
    *out_ring_index = (int)metadata->ring_slot;
    nexus_bridge_copy_message(message, message_size, "windows GL frame already current");
    return 1;
  }
  if (slot->frame != 0u &&
      (metadata->frame < slot->frame ||
       (metadata->frame == slot->frame && !same_frame))) {
    nexus_bridge_format_message(
        message, message_size,
        "stale_frame windows GL frame not strictly newer frame=%llu last=%llu surface=%s",
        (unsigned long long)metadata->frame,
        (unsigned long long)slot->frame, metadata->surface_id);
    return -1;
  }
  return 0;
}

static int nexus_gl_prepare_candidate_entry(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    const NexusGlFrameMetadata* metadata,
    NexusWindowsGlRingImport* prior_entry,
    NexusWindowsGlRingImport* candidate,
    int* source_from_pending,
    char* message,
    uint32_t message_size) {
  HANDLE owner_handle = NULL;
  HANDLE import_handle = NULL;
  memset(candidate, 0, sizeof(*candidate));
  *source_from_pending = 0;
  if (prior_entry != NULL && prior_entry->source_handle != 0u) {
    NexusWindowsGlResourceApi api = nexus_gl_resource_api();
    if (!nexus_gl_resource_prepare_entry_release(&api, prior_entry)) {
      nexus_bridge_copy_message(
          message, message_size,
          "windows GL context re-import blocked by unresolved ownership");
      return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
    if (!DuplicateHandle(
            GetCurrentProcess(),
            (HANDLE)(uintptr_t)prior_entry->source_handle,
            GetCurrentProcess(), &owner_handle, 0, FALSE,
            DUPLICATE_SAME_ACCESS)) {
      nexus_bridge_copy_message(
          message, message_size,
          "windows GL retained source handle duplication failed");
      return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
    candidate->source_handle = (uint64_t)(uintptr_t)owner_handle;
    if (!DuplicateHandle(
            GetCurrentProcess(), owner_handle, GetCurrentProcess(),
            &import_handle, 0, FALSE, DUPLICATE_SAME_ACCESS)) {
      CloseHandle(owner_handle);
      candidate->source_handle = 0u;
      nexus_bridge_copy_message(
          message, message_size,
          "windows GL local import handle duplication failed");
      return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
  }
  else {
    const int source_status = nexus_bridge_open_pending_frame_import_handle(
        slot, frame_text, metadata->texture_generation,
        metadata->ring_slot, NULL, &import_handle, message, message_size);
    if (source_status != NEXUS_WEB_BRIDGE_STATUS_OK) {
      return source_status;
    }
    *source_from_pending = 1;
  }
  if (!nexus_gl_import_ring_entry(
          candidate, import_handle, metadata->width, metadata->height,
          message, message_size)) {
    if (candidate->source_handle != 0u) {
      CloseHandle((HANDLE)(uintptr_t)candidate->source_handle);
      candidate->source_handle = 0u;
    }
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

static int nexus_gl_commit_candidate_entry(
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    const NexusGlFrameMetadata* metadata,
    NexusWindowsGlRingImport* prior_entry,
    int generation_changed,
    int source_from_pending,
    NexusWindowsGlRingImport* candidate,
    NexusWindowsGlRingImport** out_entry,
    char* message,
    uint32_t message_size) {
  NexusWindowsGlResourceApi api = nexus_gl_resource_api();
  if (generation_changed) {
    if (!nexus_gl_resource_release_ring(&api, slot)) {
      (void)nexus_gl_resource_retire_entry(&api, candidate);
      nexus_bridge_copy_message(
          message, message_size,
          "windows GL generation blocked by unresolved resources");
      return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
    slot->imported_generation = metadata->texture_generation;
  }
  else if (prior_entry != NULL &&
           !nexus_gl_resource_entry_empty(prior_entry) &&
           !nexus_gl_resource_retire_entry(&api, prior_entry)) {
    (void)nexus_gl_resource_retire_entry(&api, candidate);
    nexus_bridge_copy_message(
        message, message_size,
        "windows GL context re-import could not retire prior entry");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (source_from_pending != 0) {
    candidate->source_handle = (uint64_t)(uintptr_t)
        nexus_bridge_take_pending_frame_source_handle(
            slot, frame_text, metadata->texture_generation,
            metadata->ring_slot);
    if (candidate->source_handle == 0u) {
      (void)nexus_gl_resource_retire_entry(&api, candidate);
      if (generation_changed) {
        slot->imported_generation = 0u;
      }
      nexus_bridge_copy_message(
          message, message_size,
          "windows GL pending source ownership changed before commit");
      return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
  }
  *out_entry = &slot->gl_ring[metadata->ring_slot];
  **out_entry = *candidate;
  memset(candidate, 0, sizeof(*candidate));
  if ((*out_entry)->gl_texture == 0u) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  slot->gl_context = (*out_entry)->gl_context;
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

static int nexus_gl_import_frame(NexusWindowsCefGpuSlot* slot,
                                 const char* frame_text,
                                 int* out_ring_index,
                                 char* message,
                                 uint32_t message_size) {
  NexusGlFrameMetadata metadata;
  NexusWindowsGlRingImport* entry;
  int entry_imported;
  NexusWindowsGlRingImport candidate_entry;
  int generation_changed = 0;
  int source_from_pending = 0;
  int progress_status;
  if (!nexus_gl_parse_frame_metadata(
          slot, frame_text, &metadata, message, message_size) ||
      !nexus_gl_prepare_frame_device(&metadata, message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }

  /* A new producer generation rebuilt its ring (size/format change), so every
     cached import is stale. Free them and adopt the new generation; each ring
     index re-imports lazily on first use. A size change always rides a new
     generation (the producer rebuilds the ring on resize), so resetting the
     monotonic baseline here mirrors the Vulkan path's resize handling and lets
     the first post-resize frame through. A pure format change keeps the baseline
     so a replayed older descriptor carrying a different generation still fails
     the strict-monotonic gate below, matching the Vulkan path's replay
     resistance. */
  generation_changed =
      slot->imported_generation != metadata.texture_generation;
  entry = generation_changed ? NULL : &slot->gl_ring[metadata.ring_slot];
  entry_imported = entry != NULL && entry->gl_texture != 0u &&
                   entry->poisoned == 0u &&
                   nexus_gl_resource_entry_matches_current(entry);
  /* Same frame re-read with identical content: the producer keeps only the
     latest frame while we import on every Blender draw, so re-reading the
     current frame is the common static-content path and is a success. The gate
     is the monotonic baseline (slot->frame), which survives a generation change,
     not the ring cache which a generation change clears. */
  progress_status = nexus_gl_check_frame_progress(
      slot, &metadata, entry_imported, out_ring_index, message, message_size);
  if (progress_status != 0) {
    return progress_status > 0 ? NEXUS_WEB_BRIDGE_STATUS_OK
                               : NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!entry_imported) {
    int status = nexus_gl_prepare_candidate_entry(
        slot, frame_text, &metadata, entry, &candidate_entry,
        &source_from_pending, message, message_size);
    if (status != NEXUS_WEB_BRIDGE_STATUS_OK) {
      return status;
    }
    status = nexus_gl_commit_candidate_entry(
        slot, frame_text, &metadata, entry, generation_changed,
        source_from_pending, &candidate_entry, &entry, message, message_size);
    if (status != NEXUS_WEB_BRIDGE_STATUS_OK) {
      return status;
    }
  }
  slot->width = metadata.width;
  slot->height = metadata.height;
  slot->frame = metadata.frame;
  slot->gl_swizzle_bgra = metadata.swizzle_bgra;
  slot->gl_decode_srgb = metadata.decode_srgb;
  slot->gl_last_ring_slot = (int32_t)metadata.ring_slot;
  nexus_bridge_copy_message(
      slot->source_id, (uint32_t)sizeof(slot->source_id), metadata.source_id);
  *out_ring_index = (int)metadata.ring_slot;
  nexus_bridge_format_message(
      message,
      message_size,
      "windows CEF frame %s through OpenGL route %d surface=%s gen=%llu ring=%u frame=%llu size=%ux%u",
      entry_imported ? "reused" : "imported",
      g_gl_route,
      metadata.surface_id,
      (unsigned long long)metadata.texture_generation,
      metadata.ring_slot,
      (unsigned long long)metadata.frame,
      metadata.width,
      metadata.height);
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

typedef struct NexusGlSavedState {
  GLint active_texture;
  GLint texture_binding_2d;
  GLint sampler_binding;
  GLint program;
  GLint vao;
  GLint array_buffer;
  GLboolean blend;
  GLboolean depth_test;
  GLboolean framebuffer_srgb;
  GLint blend_src_rgb;
  GLint blend_dst_rgb;
  GLint blend_src_alpha;
  GLint blend_dst_alpha;
  GLint blend_equation_rgb;
  GLint blend_equation_alpha;
  GLint depth_writemask;
} NexusGlSavedState;

static void nexus_gl_save_state(NexusGlSavedState* state) {
  glGetIntegerv(GL_ACTIVE_TEXTURE, &state->active_texture);
  g_gl.glActiveTexture(GL_TEXTURE0);
  glGetIntegerv(GL_TEXTURE_BINDING_2D, &state->texture_binding_2d);
  glGetIntegerv(GL_SAMPLER_BINDING, &state->sampler_binding);
  glGetIntegerv(GL_CURRENT_PROGRAM, &state->program);
  glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &state->vao);
  glGetIntegerv(GL_ARRAY_BUFFER_BINDING, &state->array_buffer);
  state->blend = glIsEnabled(GL_BLEND);
  state->depth_test = glIsEnabled(GL_DEPTH_TEST);
  state->framebuffer_srgb = glIsEnabled(GL_FRAMEBUFFER_SRGB);
  glGetIntegerv(GL_BLEND_SRC_RGB, &state->blend_src_rgb);
  glGetIntegerv(GL_BLEND_DST_RGB, &state->blend_dst_rgb);
  glGetIntegerv(GL_BLEND_SRC_ALPHA, &state->blend_src_alpha);
  glGetIntegerv(GL_BLEND_DST_ALPHA, &state->blend_dst_alpha);
  glGetIntegerv(GL_BLEND_EQUATION_RGB, &state->blend_equation_rgb);
  glGetIntegerv(GL_BLEND_EQUATION_ALPHA, &state->blend_equation_alpha);
  glGetIntegerv(GL_DEPTH_WRITEMASK, &state->depth_writemask);
}

static void nexus_gl_restore_state(const NexusGlSavedState* state) {
  /* Restore the minimal set Blender's GLStateManager shadow-caches. Viewport,
     scissor, and framebuffer binding are never touched here: they carry the
     per-region isolation and changing them would let content bleed across
     editor areas. */
  glBindTexture(GL_TEXTURE_2D, (GLuint)state->texture_binding_2d);
  g_gl.glBindSampler(0, (GLuint)state->sampler_binding);
  g_gl.glActiveTexture((GLenum)state->active_texture);
  g_gl.glUseProgram((GLuint)state->program);
  g_gl.glBindVertexArray((GLuint)state->vao);
  g_gl.glBindBuffer(GL_ARRAY_BUFFER, (GLuint)state->array_buffer);
  g_gl.glBlendFuncSeparate(
      (GLenum)state->blend_src_rgb,
      (GLenum)state->blend_dst_rgb,
      (GLenum)state->blend_src_alpha,
      (GLenum)state->blend_dst_alpha);
  g_gl.glBlendEquationSeparate((GLenum)state->blend_equation_rgb, (GLenum)state->blend_equation_alpha);
  if (state->blend) {
    glEnable(GL_BLEND);
  }
  else {
    glDisable(GL_BLEND);
  }
  if (state->depth_test) {
    glEnable(GL_DEPTH_TEST);
  }
  else {
    glDisable(GL_DEPTH_TEST);
  }
  glDepthMask(state->depth_writemask ? GL_TRUE : GL_FALSE);
  if (state->framebuffer_srgb) {
    glEnable(GL_FRAMEBUFFER_SRGB);
  }
  else {
    glDisable(GL_FRAMEBUFFER_SRGB);
  }
}

static int nexus_gl_begin_entry_sample(NexusWindowsCefGpuSlot* slot,
                                       int ring_index,
                                       NexusWindowsGlRingImport* entry,
                                       HANDLE* out_interop_object, int* out_locked,
                                       char* message, uint32_t message_size) {
  IDXGIKeyedMutex* mutex = (IDXGIKeyedMutex*)(uintptr_t)entry->keyed_mutex;
  HRESULT hr;
  if (entry->pending_sync != 0u) {
    NexusWindowsGlResourceApi api = nexus_gl_resource_api();
    (void)nexus_gl_resource_try_finish_pending_release(&api, entry);
  }
  if (entry->poisoned != 0u) {
    nexus_bridge_copy_message(
        message, message_size, "windows GL draw entry poisoned by synchronization failure");
    return 0;
  }
  if (entry->pending_sync == 0u) {
    hr = IDXGIKeyedMutex_AcquireSync(mutex, 0, NEXUS_GL_ACQUIRE_TIMEOUT_MS);
    if (hr == (HRESULT)WAIT_ABANDONED) {
      /* WAIT_ABANDONED transfers ownership but invalidates the shared graph.
         Return the lock before evicting the entry so no responsibility leaks. */
      NexusWindowsGlResourceApi api = nexus_gl_resource_api();
      return nexus_gl_resource_evict_abandoned_entry(
          &api, slot, ring_index, entry, message, message_size);
    }
    if (hr != S_OK) {
      nexus_bridge_format_message(
          message, message_size, "windows GL draw keyed mutex acquire failed hr=0x%08x",
          (unsigned int)hr);
      return 0;
    }
    entry->keyed_mutex_held = 1u;
  }
  else {
    /* The pending EXT fence already owns the mutex. Replace it after this draw
       rather than recursively acquiring the same keyed mutex. */
    NexusWindowsGlResourceApi api = nexus_gl_resource_api();
    nexus_gl_resource_drop_pending_sync_keep_mutex(&api, entry);
  }
  if (entry->interop_object != 0u) {
    *out_interop_object = (HANDLE)(uintptr_t)entry->interop_object;
    if (entry->interop_device == 0u ||
        !g_gl.wglDXLockObjectsNV(
            (HANDLE)(uintptr_t)entry->interop_device, 1,
            out_interop_object)) {
      (void)nexus_gl_resource_release_entry_mutex(entry);
      nexus_bridge_copy_message(message, message_size, "windows GL draw interop lock failed");
      return 0;
    }
    entry->interop_locked = 1u;
    *out_locked = 1;
  }
  return 1;
}

static int nexus_gl_end_entry_sample(NexusWindowsGlRingImport* entry,
                                     HANDLE interop_object, int locked,
                                     char* message, uint32_t message_size) {
  if (locked) {
    /* NV unlock orders the GL sample before returning ownership to D3D. */
    if (entry->interop_device == 0u ||
        !g_gl.wglDXUnlockObjectsNV(
            (HANDLE)(uintptr_t)entry->interop_device, 1,
            &interop_object)) {
      entry->poisoned = 1u;
      nexus_bridge_copy_message(
          message, message_size,
          "windows GL draw interop unlock failed; ownership retained");
      return 0;
    }
    entry->interop_locked = 0u;
    if (!nexus_gl_resource_release_entry_mutex(entry)) {
      nexus_bridge_copy_message(
          message, message_size, "windows GL draw keyed mutex release failed");
      return 0;
    }
    return 1;
  }
  /* EXT memory objects need a GL fence before the producer can overwrite the
     texture. glFinish remains the correctness floor when fences are absent. */
  NexusWindowsGlResourceApi api = nexus_gl_resource_api();
  if (!nexus_gl_resource_defer_ext_release(&api, entry)) {
    glFinish();
    if (!nexus_gl_resource_release_entry_mutex(entry)) {
      nexus_bridge_copy_message(
          message, message_size, "windows GL draw keyed mutex release failed");
      return 0;
    }
  }
  return 1;
}

static int nexus_gl_draw_ring(NexusWindowsCefGpuSlot* slot,
                              int ring_index, int32_t x, int32_t y,
                              int32_t width, int32_t height, const char* note,
                              char* message,
                              uint32_t message_size) {
  NexusWindowsGlRingImport* entry;
  HANDLE interop_object = NULL;
  GLint viewport[4];
  float vertices[24];
  int locked = 0;
  if (ring_index < 0 || ring_index >= NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX) {
    nexus_bridge_copy_message(message, message_size, "windows GL draw ring index invalid");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  entry = &slot->gl_ring[ring_index];
  if (!nexus_gl_resource_entry_drawable(entry)) {
    nexus_bridge_copy_message(message, message_size, "windows GL draw texture missing");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!nexus_gl_ensure_program()) {
    nexus_bridge_copy_message(message, message_size, "windows GL draw program unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  glGetIntegerv(GL_VIEWPORT, viewport);
  if (viewport[2] <= 0 || viewport[3] <= 0 ||
      !nexus_bridge_fill_clipped_quad(vertices, slot, x, y, width, height)) {
    nexus_bridge_copy_message(message, message_size, "windows GL draw bounds empty");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!nexus_gl_begin_entry_sample(
          slot, ring_index, entry, &interop_object, &locked,
          message, message_size)) {
    nexus_gl_resource_invalidate_poisoned_cache(slot, entry);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  g_gl.glUseProgram(g_program);
  g_gl.glBindVertexArray(g_vao);
  g_gl.glBindBuffer(GL_ARRAY_BUFFER, g_vbo);
  g_gl.glBufferData(GL_ARRAY_BUFFER, (GLsizeiptr)sizeof(vertices), vertices, GL_DYNAMIC_DRAW);
  if (g_uniform_viewport >= 0) {
    g_gl.glUniform2f(g_uniform_viewport, (GLfloat)viewport[2], (GLfloat)viewport[3]);
  }
  if (g_uniform_tex >= 0) {
    g_gl.glUniform1i(g_uniform_tex, 0);
  }
  if (g_uniform_swizzle >= 0) {
    g_gl.glUniform1i(g_uniform_swizzle, (GLint)slot->gl_swizzle_bgra);
  }
  if (g_uniform_decode_srgb >= 0) {
    g_gl.glUniform1i(g_uniform_decode_srgb, (GLint)slot->gl_decode_srgb);
  }
  g_gl.glActiveTexture(GL_TEXTURE0);
  glBindTexture(GL_TEXTURE_2D, entry->gl_texture);
  /* Our own sampler governs filter/wrap so any sampler Blender left bound to the
     unit cannot override the texture's intended LINEAR/CLAMP sampling. */
  g_gl.glBindSampler(0, g_sampler);
  glDisable(GL_DEPTH_TEST);
  glDepthMask(GL_FALSE);
  /* Composite in CEF's non-linear space: keep sRGB encode off or text edges
     darken/brighten. Premultiplied-alpha blend matches the captured frames. */
  glDisable(GL_FRAMEBUFFER_SRGB);
  glEnable(GL_BLEND);
  g_gl.glBlendEquationSeparate(GL_FUNC_ADD, GL_FUNC_ADD);
  g_gl.glBlendFuncSeparate(GL_ONE, GL_ONE_MINUS_SRC_ALPHA, GL_ONE, GL_ONE_MINUS_SRC_ALPHA);
  glDrawArrays(GL_TRIANGLES, 0, 6);
  glBindTexture(GL_TEXTURE_2D, 0);
  if (!nexus_gl_end_entry_sample(
          entry, interop_object, locked, message, message_size)) {
    nexus_gl_resource_invalidate_poisoned_cache(slot, entry);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (note != NULL) {
    nexus_bridge_copy_message(message, message_size, note);
  }
  else {
    nexus_bridge_format_message(
        message,
        message_size,
        "windows GL texture drawn route=%d ring=%d rect=%d,%d %dx%d",
        g_gl_route,
        ring_index,
        x,
        y,
        width,
        height);
  }
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

int nexus_bridge_gl_draw_slot(NexusWindowsCefGpuSlot* slot,
                              int32_t x,
                              int32_t y,
                              int32_t width,
                              int32_t height,
                              int* receive_status,
                              int* import_status,
                              int* draw_status,
                              char* message,
                              uint32_t message_size) {
  char frame_text[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_TEXT_SIZE];
  uint32_t frame_text_len = 0;
  NexusGlSavedState saved_state;
  int ring_index = -1;
  int import_result;
  *receive_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  *import_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  *draw_status = NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  if (slot == NULL) {
    nexus_bridge_copy_message(message, message_size, "windows GL slot unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!nexus_gl_have_context()) {
    nexus_bridge_copy_message(message, message_size, "windows GL no current context");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!nexus_gl_load_functions()) {
    nexus_bridge_copy_message(message, message_size, "windows GL entry points unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!nexus_gl_bind_slot_to_current_context(slot)) {
    nexus_bridge_copy_message(message, message_size, "windows GL context identity unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  nexus_gl_save_state(&saved_state);
  {
    NexusWindowsGlResourceApi api = nexus_gl_resource_api();
    nexus_gl_resource_drain_garbage(&api);
    nexus_gl_resource_drain_slot_pending_releases(&api, slot);
  }
  if (!nexus_bridge_read_frame_descriptor(slot, frame_text, (uint32_t)sizeof(frame_text), &frame_text_len)) {
    if (slot->gl_last_ring_slot >= 0) {
      *draw_status = nexus_gl_draw_ring(
          slot,
          slot->gl_last_ring_slot,
          x,
          y,
          width,
          height,
          "windows GL frame descriptor unavailable; drew cached texture",
          message,
          message_size);
    }
    else {
      nexus_bridge_copy_message(message, message_size, "windows GL frame descriptor unavailable");
    }
    nexus_gl_restore_state(&saved_state);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  *receive_status = NEXUS_WEB_BRIDGE_STATUS_OK;
  /* Static-frame short-circuit: a descriptor byte-identical to the last imported
     one is the same already-verified frame, so skip re-verify/parse/import and
     re-sample the already-imported ring texture. State was saved before the read,
     so this early return must restore it like every other path below. */
  if (slot->gl_last_ring_slot >= 0 &&
      nexus_bridge_frame_text_matches_cache(slot, frame_text, frame_text_len)) {
    *import_status = NEXUS_WEB_BRIDGE_STATUS_OK;
    *draw_status = nexus_gl_draw_ring(
        slot, slot->gl_last_ring_slot, x, y, width, height, NULL, message, message_size);
    nexus_gl_restore_state(&saved_state);
    return *draw_status;
  }
  import_result = nexus_gl_import_frame(slot, frame_text, &ring_index, message, message_size);
  *import_status = import_result;
  if (import_result != NEXUS_WEB_BRIDGE_STATUS_OK) {
    if (slot->gl_last_ring_slot >= 0) {
      *draw_status = nexus_gl_draw_ring(
          slot,
          slot->gl_last_ring_slot,
          x,
          y,
          width,
          height,
          "windows GL frame import failed; drew cached texture",
          message,
          message_size);
    }
    nexus_gl_restore_state(&saved_state);
    return import_result;
  }
  /* Import succeeded: cache this descriptor's exact bytes so a later identical
     read short-circuits above. */
  nexus_bridge_frame_cache_store(slot, frame_text, frame_text_len);
  *draw_status =
      nexus_gl_draw_ring(slot, ring_index, x, y, width, height, NULL, message, message_size);
  nexus_gl_restore_state(&saved_state);
  return *draw_status;
}
