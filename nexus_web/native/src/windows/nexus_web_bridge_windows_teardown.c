#if defined(_WIN32)
#define NEXUS_WEB_BRIDGE_API __declspec(dllexport)
#else
#define NEXUS_WEB_BRIDGE_API
#endif

#include "nexus_web_bridge_windows_internal.h"

/* Blender can unregister an add-on with its utility context current. Give the
   owning viewport one redraw before taking the existing bounded fallback. */
static ULONGLONG g_shutdown_deadline;
static int g_shutdown_result;

int nexus_bridge_gl_shutdown_pending(void) {
  return g_shutdown_deadline != 0;
}

NEXUS_WEB_BRIDGE_API void nexus_web_bridge_windows_gl_shutdown_draw(void) {
  if (g_shutdown_deadline && g_shutdown_result == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING &&
      !nexus_bridge_gl_waits_for_owner()) {
    g_shutdown_result = nexus_bridge_gl_finish_shutdown();
  }
}

int nexus_bridge_gl_shutdown(void) {
  if (!g_shutdown_deadline) {
    if (!nexus_bridge_gl_waits_for_owner()) {
      return nexus_bridge_gl_finish_shutdown();
    }
    g_shutdown_result = NEXUS_WEB_BRIDGE_TEARDOWN_PENDING;
    g_shutdown_deadline = GetTickCount64() + 1500u;
  }
  nexus_web_bridge_windows_gl_shutdown_draw();
  if (g_shutdown_result == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING) {
    if (GetTickCount64() < g_shutdown_deadline) return g_shutdown_result;
    g_shutdown_result = nexus_bridge_gl_finish_shutdown();
  }
  g_shutdown_deadline = 0;
  return g_shutdown_result;
}

static int nexus_bridge_try_stop_windows_slot(uint32_t slot_index) {
  NexusWindowsCefGpuSlot* slot;
  if (slot_index >= NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
  }
  slot = &nexus_bridge_windows_gpu_slots()[slot_index];
  slot->retiring = 1u;
  return nexus_bridge_clear_windows_cef_gpu_slot_status(
      nexus_bridge_windows_texture_free(), slot);
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_slot_stop(uint32_t slot_index) {
  return nexus_bridge_try_stop_windows_slot(slot_index);
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_shutdown(void) {
  const ULONGLONG deadline = GetTickCount64() + 250u;
  const int cursor_released = nexus_bridge_windows_cursor_release();
  int overall_status = NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
  int gl_status;
  for (;;) {
    uint32_t slot_index;
    overall_status = NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
    for (slot_index = 0u;
         slot_index < NEXUS_WEB_BRIDGE_WINDOWS_MAX_SLOTS; ++slot_index) {
      const int status = nexus_bridge_try_stop_windows_slot(slot_index);
      if (status == NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL) {
        overall_status = status;
      }
      else if (status == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING &&
               overall_status == NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE) {
        overall_status = status;
      }
    }
    if (overall_status == NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE) {
      break;
    }
    if (overall_status == NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL ||
        GetTickCount64() >= deadline) {
      break;
    }
    Sleep(1u);
  }
  if (cursor_released && overall_status != NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL) {
    gl_status = nexus_bridge_gl_shutdown();
  } else {
    /* A terminal outer result has no reaper to drive a deferred release. */
    gl_status = g_shutdown_deadline && g_shutdown_result != NEXUS_WEB_BRIDGE_TEARDOWN_PENDING
                    ? g_shutdown_result : nexus_bridge_gl_finish_shutdown();
    g_shutdown_deadline = 0;
  }
  if (gl_status == NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL ||
      (gl_status == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING &&
       overall_status == NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE)) {
    overall_status = gl_status;
  }
  nexus_bridge_hmac_release_provider();
  return cursor_released ? overall_status
                         : NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
}
