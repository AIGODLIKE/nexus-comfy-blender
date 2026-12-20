#define WIN32_LEAN_AND_MEAN

#include "nexus_web_bridge_windows_gl_internal.h"

#include <stdint.h>

enum { NEXUS_GL_GLOBAL_QUARANTINE_MAX = 256 };

typedef struct NexusGlGlobalQuarantine {
  HGLRC context;
  GLuint program;
  GLuint vao;
  GLuint vbo;
  GLuint sampler;
} NexusGlGlobalQuarantine;

static NexusGlGlobalQuarantine
    g_gl_global_quarantine[NEXUS_GL_GLOBAL_QUARANTINE_MAX];
static uint32_t g_gl_global_quarantine_count = 0u;
static int g_gl_global_quarantine_saturated = 0;

int nexus_gl_global_quarantine_store(HGLRC context,
                                     GLuint* program,
                                     GLuint* vao,
                                     GLuint* vbo,
                                     GLuint* sampler) {
  NexusGlGlobalQuarantine* quarantine;
  if (program == NULL || vao == NULL || vbo == NULL || sampler == NULL) {
    return 0;
  }
  if (*program == 0 && *vao == 0 && *vbo == 0 && *sampler == 0) {
    return 1;
  }
  if (g_gl_global_quarantine_count >=
      (uint32_t)NEXUS_GL_GLOBAL_QUARANTINE_MAX) {
    g_gl_global_quarantine_saturated = 1;
    return 0;
  }
  quarantine = &g_gl_global_quarantine[g_gl_global_quarantine_count++];
  quarantine->context = context;
  quarantine->program = *program;
  quarantine->vao = *vao;
  quarantine->vbo = *vbo;
  quarantine->sampler = *sampler;
  *program = 0;
  *vao = 0;
  *vbo = 0;
  *sampler = 0;
  return 1;
}

int nexus_gl_global_quarantine_active(void) {
  return g_gl_global_quarantine_count != 0u;
}

int nexus_gl_global_quarantine_saturated(void) {
  return g_gl_global_quarantine_saturated;
}
