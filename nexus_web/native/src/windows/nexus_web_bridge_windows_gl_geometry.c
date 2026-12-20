#include "nexus_web_bridge_windows_gl_internal.h"

#include <string.h>

int nexus_bridge_fill_clipped_quad(float* vertices,
                                   const NexusWindowsCefGpuSlot* slot,
                                   int32_t x, int32_t y,
                                   int32_t width, int32_t height) {
  if (width <= 0 || height <= 0 || slot->width == 0 || slot->height == 0) {
    return 0;
  }
  /* Commit the anchor only after the backend has successfully drawn. */
  NexusPresentRect candidate = slot->presentation;
  int32_t rect[] = {x, y, width, height};
  nexus_present_rect(&candidate, rect, (int32_t)slot->width, (int32_t)slot->height);
  x = rect[0];
  y = rect[1];
  width = rect[2];
  height = rect[3];
  const uint32_t visible_width = min((uint32_t)width, slot->width);
  const uint32_t visible_height = min((uint32_t)height, slot->height);
  const float left = (float)x;
  const float top = (float)y + (float)height;
  const float right = left + (float)visible_width;
  const float bottom = top - (float)visible_height;
  const float u = (float)visible_width / (float)slot->width;
  const float v = (float)visible_height / (float)slot->height;
  const float quad[] = {
      left,  bottom, 0.0f, v,
      right, bottom, u,    v,
      right, top,    u,    0.0f,
      left,  bottom, 0.0f, v,
      right, top,    u,    0.0f,
      left,  top,    0.0f, 0.0f,
  };
  memcpy(vertices, quad, sizeof(quad));
  return 1;
}

int nexus_gl_format_swizzle(uint32_t dxgi_format, uint32_t* swizzle_bgra) {
  switch (dxgi_format) {
    case NEXUS_GL_DXGI_R8G8B8A8_UNORM:
    case NEXUS_GL_DXGI_R8G8B8A8_UNORM_SRGB:
      *swizzle_bgra = 0;
      return 1;
    case NEXUS_GL_DXGI_B8G8R8A8_UNORM:
    case NEXUS_GL_DXGI_B8G8R8A8_UNORM_SRGB:
      *swizzle_bgra = 1;
      return 1;
    default:
      return 0;
  }
}

int nexus_gl_extent_supported(uint32_t width,
                              uint32_t height,
                              char* message,
                              uint32_t message_size) {
  GLint limit = 0;
  glGetIntegerv(GL_MAX_TEXTURE_SIZE, &limit);
  if (limit <= 0) {
    limit = 16384;
  }
  if (width > (uint32_t)limit || height > (uint32_t)limit) {
    nexus_bridge_format_message(
        message,
        message_size,
        "windows GL frame dimensions exceed texture limit size=%ux%u limit=%u",
        width,
        height,
        (unsigned int)limit);
    return 0;
  }
  return 1;
}
