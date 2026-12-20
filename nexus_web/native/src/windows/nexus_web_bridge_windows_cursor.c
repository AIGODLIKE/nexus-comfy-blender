#if defined(_WIN32)
#define NEXUS_WEB_BRIDGE_API __declspec(dllexport)
#else
#define NEXUS_WEB_BRIDGE_API
#endif

#include "nexus_web_bridge_windows_internal.h"

#include <commctrl.h>

enum {
  NEXUS_WEB_CURSOR_SUBCLASS_ID = 0x4E575543u,
};

static HWND g_cursor_window = NULL;
static HCURSOR g_cursor_handle = NULL;
static DWORD g_cursor_thread_id = 0u;

static LRESULT CALLBACK nexus_bridge_cursor_subclass_proc(
    HWND window,
    UINT message,
    WPARAM w_param,
    LPARAM l_param,
    UINT_PTR subclass_id,
    DWORD_PTR reference_data) {
  (void)w_param;
  (void)reference_data;
  if (subclass_id == NEXUS_WEB_CURSOR_SUBCLASS_ID &&
      window == g_cursor_window) {
    if (message == WM_SETCURSOR && g_cursor_handle != NULL &&
        LOWORD((DWORD_PTR)l_param) == HTCLIENT) {
      SetCursor(g_cursor_handle);
      return TRUE;
    }
    if (message == WM_NCDESTROY) {
      (void)RemoveWindowSubclass(
          window,
          nexus_bridge_cursor_subclass_proc,
          NEXUS_WEB_CURSOR_SUBCLASS_ID);
      g_cursor_window = NULL;
      g_cursor_handle = NULL;
      g_cursor_thread_id = 0u;
    }
  }
  return DefSubclassProc(window, message, w_param, l_param);
}

static int nexus_bridge_cursor_window_is_valid(HWND window) {
  DWORD process_id = 0u;
  DWORD thread_id = 0u;
  if (window == NULL || !IsWindow(window) ||
      GetAncestor(window, GA_ROOT) != window) {
    return 0;
  }
  thread_id = GetWindowThreadProcessId(window, &process_id);
  return process_id == GetCurrentProcessId() &&
         thread_id != 0u && thread_id == GetCurrentThreadId();
}

int nexus_bridge_windows_cursor_release(void) {
  HWND window = g_cursor_window;
  if (window == NULL) {
    g_cursor_handle = NULL;
    g_cursor_thread_id = 0u;
    return 1;
  }
  if (g_cursor_thread_id == 0u ||
      g_cursor_thread_id != GetCurrentThreadId()) {
    return 0;
  }
  if (IsWindow(window) &&
      !RemoveWindowSubclass(
          window,
          nexus_bridge_cursor_subclass_proc,
          NEXUS_WEB_CURSOR_SUBCLASS_ID)) {
    return 0;
  }
  g_cursor_window = NULL;
  g_cursor_handle = NULL;
  g_cursor_thread_id = 0u;
  return 1;
}

int nexus_bridge_windows_cursor_apply(uint64_t window_handle,
                                      uint64_t cursor_handle) {
  HWND window = (HWND)(uintptr_t)window_handle;
  HCURSOR cursor = (HCURSOR)(uintptr_t)cursor_handle;
  if (cursor == NULL || !nexus_bridge_cursor_window_is_valid(window)) {
    return 0;
  }
  if (g_cursor_window != NULL && g_cursor_window != window &&
      !nexus_bridge_windows_cursor_release()) {
    return 0;
  }
  if (g_cursor_window == NULL) {
    if (!SetWindowSubclass(
            window,
            nexus_bridge_cursor_subclass_proc,
            NEXUS_WEB_CURSOR_SUBCLASS_ID,
            0u)) {
      return 0;
    }
    g_cursor_window = window;
    g_cursor_thread_id = GetCurrentThreadId();
  }
  g_cursor_handle = cursor;
  SetCursor(cursor);
  return 1;
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_windows_cursor_apply(
    uint64_t window_handle,
    uint64_t cursor_handle) {
  return nexus_bridge_windows_cursor_apply(window_handle, cursor_handle)
             ? NEXUS_WEB_BRIDGE_STATUS_OK
             : NEXUS_WEB_BRIDGE_STATUS_ERROR;
}

NEXUS_WEB_BRIDGE_API int nexus_web_bridge_windows_cursor_release(void) {
  return nexus_bridge_windows_cursor_release()
             ? NEXUS_WEB_BRIDGE_STATUS_OK
             : NEXUS_WEB_BRIDGE_STATUS_ERROR;
}
