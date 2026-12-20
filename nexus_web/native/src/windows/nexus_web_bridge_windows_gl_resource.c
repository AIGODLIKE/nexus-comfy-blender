#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#define CINTERFACE

#include "nexus_web_bridge_windows_gl_internal.h"

#include <d3d11_4.h>

#include <stdint.h>
#include <string.h>

enum {
  NEXUS_GL_GARBAGE_MAX = 256,
  NEXUS_GL_PROCESS_QUARANTINE_MAX = 1024
};

static NexusWindowsGlRingImport g_gl_garbage[NEXUS_GL_GARBAGE_MAX];
static uint32_t g_gl_garbage_count = 0;
/* Entries in this array are intentionally never revisited. They belong to a GL
   context that was unavailable during shutdown, so retaining the complete graph
   until process exit is the only safe action. Keeping the aliases in a separate
   bounded owner prevents a later HGLRC/GLuint/HANDLE reuse from being mistaken
   for the old resource. */
static NexusWindowsGlRingImport
    g_gl_process_quarantine[NEXUS_GL_PROCESS_QUARANTINE_MAX];
static uint32_t g_gl_process_quarantine_count = 0;

int nexus_gl_resource_entry_matches_current(
    const NexusWindowsGlRingImport* entry) {
  HGLRC context;
  if (entry == NULL) {
    return 0;
  }
  context = wglGetCurrentContext();
  if (context == NULL) {
    return 0;
  }
  return entry->gl_context == (uint64_t)(uintptr_t)context;
}

int nexus_gl_resource_entry_empty(const NexusWindowsGlRingImport* entry) {
  return entry == NULL ||
         (entry->source_handle == 0u && entry->d3d_texture == 0u &&
          entry->keyed_mutex == 0u && entry->interop_device == 0u &&
          entry->interop_object == 0u &&
          entry->pending_sync == 0u && entry->gl_texture == 0u &&
          entry->gl_memory == 0u && entry->keyed_mutex_held == 0u &&
          entry->interop_locked == 0u);
}

int nexus_gl_resource_entry_drawable(const NexusWindowsGlRingImport* entry) {
  return entry != NULL && entry->gl_texture != 0u &&
         entry->keyed_mutex != 0u && entry->poisoned == 0u &&
         nexus_gl_resource_entry_matches_current(entry);
}

void nexus_gl_resource_invalidate_poisoned_cache(
    NexusWindowsCefGpuSlot* slot,
    const NexusWindowsGlRingImport* entry) {
  if (slot != NULL && entry != NULL && entry->poisoned != 0u) {
    slot->gl_last_ring_slot = -1;
    slot->last_frame_text_len = 0;
  }
}

int nexus_gl_resource_release_entry_mutex(NexusWindowsGlRingImport* entry) {
  if (entry == NULL || entry->keyed_mutex_held == 0u) {
    return 1;
  }
  if (entry->keyed_mutex != 0u) {
    IDXGIKeyedMutex* mutex =
        (IDXGIKeyedMutex*)(uintptr_t)entry->keyed_mutex;
    const HRESULT result = IDXGIKeyedMutex_ReleaseSync(mutex, 0);
    if (FAILED(result)) {
      entry->poisoned = 1u;
      return 0;
    }
  }
  entry->keyed_mutex_held = 0u;
  return 1;
}

static int nexus_gl_resource_sync_available(
    const NexusWindowsGlResourceApi* api) {
  return api != NULL && api->glFenceSync != NULL &&
         api->glClientWaitSync != NULL && api->glDeleteSync != NULL;
}

static void nexus_gl_resource_delete_pending_sync(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  if (entry->pending_sync != 0u && api != NULL && api->glDeleteSync != NULL) {
    api->glDeleteSync((GLsync)(uintptr_t)entry->pending_sync);
  }
  entry->pending_sync = 0u;
}

int nexus_gl_resource_try_finish_pending_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  GLenum wait_result;
  if (entry == NULL || entry->pending_sync == 0u) {
    return 1;
  }
  if (!nexus_gl_resource_entry_matches_current(entry)) {
    return 0;
  }
  if (!nexus_gl_resource_sync_available(api)) {
    glFinish();
    nexus_gl_resource_delete_pending_sync(api, entry);
    return nexus_gl_resource_release_entry_mutex(entry);
  }
  wait_result = api->glClientWaitSync(
      (GLsync)(uintptr_t)entry->pending_sync, 0, 0);
  if (wait_result == GL_TIMEOUT_EXPIRED) {
    return 0;
  }
  if (wait_result == GL_WAIT_FAILED) {
    glFinish();
  }
  nexus_gl_resource_delete_pending_sync(api, entry);
  return nexus_gl_resource_release_entry_mutex(entry);
}

static int nexus_gl_resource_force_finish_pending_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  GLenum wait_result;
  if (entry == NULL || entry->pending_sync == 0u) {
    return 1;
  }
  if (!nexus_gl_resource_entry_matches_current(entry)) {
    return 0;
  }
  if (nexus_gl_resource_sync_available(api)) {
    wait_result = api->glClientWaitSync(
        (GLsync)(uintptr_t)entry->pending_sync,
        GL_SYNC_FLUSH_COMMANDS_BIT, 0);
    if (wait_result == GL_TIMEOUT_EXPIRED || wait_result == GL_WAIT_FAILED) {
      glFinish();
    }
  }
  else {
    glFinish();
  }
  nexus_gl_resource_delete_pending_sync(api, entry);
  return nexus_gl_resource_release_entry_mutex(entry);
}

void nexus_gl_resource_drop_pending_sync_keep_mutex(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  if (entry != NULL && entry->pending_sync != 0u &&
      nexus_gl_resource_entry_matches_current(entry)) {
    nexus_gl_resource_delete_pending_sync(api, entry);
  }
}

int nexus_gl_resource_defer_ext_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  GLsync sync;
  if (entry == NULL || !nexus_gl_resource_sync_available(api) ||
      !nexus_gl_resource_entry_matches_current(entry)) {
    return 0;
  }
  while (glGetError() != GL_NO_ERROR) {
  }
  sync = api->glFenceSync(GL_SYNC_GPU_COMMANDS_COMPLETE, 0);
  if (sync == NULL || glGetError() != GL_NO_ERROR) {
    if (sync != NULL) {
      api->glDeleteSync(sync);
    }
    return 0;
  }
  glFlush();
  entry->pending_sync = (uint64_t)(uintptr_t)sync;
  return 1;
}

void nexus_gl_resource_drain_slot_pending_releases(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot) {
  uint32_t index;
  if (slot == NULL) {
    return;
  }
  for (index = 0;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX;
       index++) {
    NexusWindowsGlRingImport* entry = &slot->gl_ring[index];
    if (nexus_gl_resource_entry_matches_current(entry)) {
      (void)nexus_gl_resource_try_finish_pending_release(api, entry);
    }
  }
}

int nexus_gl_resource_prepare_entry_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  HANDLE interop_object;
  if (entry == NULL) {
    return 1;
  }
  if (!nexus_gl_resource_entry_matches_current(entry)) {
    return entry->pending_sync == 0u && entry->interop_locked == 0u &&
           entry->keyed_mutex_held == 0u;
  }
  if (!nexus_gl_resource_force_finish_pending_release(api, entry)) {
    return 0;
  }
  if (entry->interop_locked != 0u) {
    if (entry->interop_object == 0u || api == NULL ||
        entry->interop_device == 0u || api == NULL ||
        api->wglDXUnlockObjectsNV == NULL) {
      entry->poisoned = 1u;
      return 0;
    }
    interop_object = (HANDLE)(uintptr_t)entry->interop_object;
    if (!api->wglDXUnlockObjectsNV(
            (HANDLE)(uintptr_t)entry->interop_device, 1, &interop_object)) {
      entry->poisoned = 1u;
      return 0;
    }
    entry->interop_locked = 0u;
  }
  return nexus_gl_resource_release_entry_mutex(entry);
}

static void nexus_gl_resource_release_d3d_refs(
    NexusWindowsGlRingImport* entry) {
  if (entry->keyed_mutex != 0u) {
    IDXGIKeyedMutex_Release(
        (IDXGIKeyedMutex*)(uintptr_t)entry->keyed_mutex);
  }
  if (entry->d3d_texture != 0u) {
    ID3D11Texture2D_Release(
        (ID3D11Texture2D*)(uintptr_t)entry->d3d_texture);
  }
}

static int nexus_gl_resource_release_nv_interop(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsGlRingImport* entry) {
  if (entry->interop_object != 0u && (api == NULL || !api->is_amd)) {
    if (entry->interop_device == 0u || api == NULL ||
        api->wglDXUnregisterObjectNV == NULL ||
        !api->wglDXUnregisterObjectNV(
            (HANDLE)(uintptr_t)entry->interop_device,
            (HANDLE)(uintptr_t)entry->interop_object)) {
      return 0;
    }
    entry->interop_object = 0u;
  }
  if (entry->interop_device != 0u && (api == NULL || !api->is_amd)) {
    if (api == NULL || api->wglDXCloseDeviceNV == NULL ||
        !api->wglDXCloseDeviceNV(
            (HANDLE)(uintptr_t)entry->interop_device)) {
      return 0;
    }
    entry->interop_device = 0u;
  }
  return 1;
}

int nexus_gl_resource_free_entry(const NexusWindowsGlResourceApi* api,
                                 NexusWindowsGlRingImport* entry) {
  const int matching_context =
      nexus_gl_resource_entry_matches_current(entry);
  if (entry == NULL || nexus_gl_resource_entry_empty(entry)) {
    return 1;
  }
  if (!nexus_gl_resource_prepare_entry_release(api, entry)) {
    return 0;
  }
  if (!matching_context) {
    return 0;
  }
  if (!nexus_gl_resource_release_nv_interop(api, entry)) {
    return 0;
  }
  if (entry->gl_memory != 0u &&
      (api == NULL || api->glDeleteMemoryObjectsEXT == NULL)) {
    return 0;
  }

  if (entry->interop_object == 0u) {
    if (entry->gl_texture != 0u) {
      GLuint texture = entry->gl_texture;
      glDeleteTextures(1, &texture);
    }
    if (entry->gl_memory != 0u && api != NULL &&
        api->glDeleteMemoryObjectsEXT != NULL) {
      GLuint memory = entry->gl_memory;
      api->glDeleteMemoryObjectsEXT(1, &memory);
    }
    nexus_gl_resource_release_d3d_refs(entry);
  }
  else if (api != NULL && api->is_amd) {
    /* AMD retains only the dangerous registration and bound GL texture. Its D3D
       COM references are safe to release and retain the established workaround. */
    nexus_gl_resource_release_d3d_refs(entry);
  }
  if (entry->source_handle != 0u) {
    CloseHandle((HANDLE)(uintptr_t)entry->source_handle);
  }
  memset(entry, 0, sizeof(*entry));
  return 1;
}

int nexus_gl_resource_evict_abandoned_entry(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot,
    int ring_index,
    NexusWindowsGlRingImport* entry,
    char* message,
    uint32_t message_size) {
  entry->keyed_mutex_held = 1u;
  entry->poisoned = 1u;
  if (!nexus_gl_resource_release_entry_mutex(entry)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows GL abandoned mutex could not be released");
    return 0;
  }
  if (!nexus_gl_resource_retire_entry(api, entry)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows GL abandoned entry retirement queue full");
    return 0;
  }
  if (slot->gl_last_ring_slot == ring_index) {
    slot->gl_last_ring_slot = -1;
  }
  slot->last_frame_text_len = 0;
  nexus_bridge_copy_message(
      message, message_size,
      "windows GL draw keyed mutex abandoned; evicted ring entry");
  return 0;
}

void nexus_gl_resource_drain_garbage(const NexusWindowsGlResourceApi* api) {
  uint32_t index;
  uint32_t write_index = 0;
  uint32_t retained_count;
  for (index = 0; index < g_gl_garbage_count; index++) {
    NexusWindowsGlRingImport* entry = &g_gl_garbage[index];
    if (nexus_gl_resource_entry_empty(entry) ||
        nexus_gl_resource_free_entry(api, entry)) {
      continue;
    }
    if (write_index != index) {
      g_gl_garbage[write_index] = *entry;
      memset(entry, 0, sizeof(*entry));
    }
    write_index++;
  }
  retained_count = write_index;
  while (write_index < g_gl_garbage_count) {
    memset(&g_gl_garbage[write_index], 0,
           sizeof(g_gl_garbage[write_index]));
    write_index++;
  }
  g_gl_garbage_count = retained_count;
}

static int nexus_gl_resource_stash_entry(
    NexusWindowsGlRingImport* entry) {
  if (nexus_gl_resource_entry_empty(entry)) {
    return 1;
  }
  if (g_gl_garbage_count < (uint32_t)NEXUS_GL_GARBAGE_MAX) {
    g_gl_garbage[g_gl_garbage_count++] = *entry;
    memset(entry, 0, sizeof(*entry));
    return 1;
  }
  return 0;
}

int nexus_gl_resource_retire_entry(const NexusWindowsGlResourceApi* api,
                                   NexusWindowsGlRingImport* entry) {
  return nexus_gl_resource_free_entry(api, entry) ||
         nexus_gl_resource_stash_entry(entry);
}

static int nexus_gl_resource_prepare_ring_release(
    const NexusWindowsGlResourceApi* api,
    NexusWindowsCefGpuSlot* slot,
    int* prepared) {
  uint32_t index;
  uint32_t stash_count = 0;
  for (index = 0;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX;
       index++) {
    NexusWindowsGlRingImport* entry = &slot->gl_ring[index];
    prepared[index] = nexus_gl_resource_entry_empty(entry) ||
                      nexus_gl_resource_prepare_entry_release(api, entry);
    if (!nexus_gl_resource_entry_empty(entry)) {
      stash_count++;
    }
  }
  return stash_count <=
         (uint32_t)NEXUS_GL_GARBAGE_MAX - g_gl_garbage_count;
}

int nexus_gl_resource_quarantine_garbage_for_shutdown(
    const NexusWindowsGlResourceApi* api,
    int can_free) {
  uint32_t index;
  uint32_t write_index = 0;
  uint32_t retained_count;
  for (index = 0; index < g_gl_garbage_count; index++) {
    NexusWindowsGlRingImport* entry = &g_gl_garbage[index];
    if (nexus_gl_resource_entry_empty(entry) ||
        (can_free && nexus_gl_resource_free_entry(api, entry))) {
      continue;
    }
    if (g_gl_process_quarantine_count <
        (uint32_t)NEXUS_GL_PROCESS_QUARANTINE_MAX) {
      g_gl_process_quarantine[g_gl_process_quarantine_count++] = *entry;
      memset(entry, 0, sizeof(*entry));
      continue;
    }
    if (write_index != index) {
      g_gl_garbage[write_index] = *entry;
      memset(entry, 0, sizeof(*entry));
    }
    write_index++;
  }
  retained_count = write_index;
  while (write_index < g_gl_garbage_count) {
    memset(&g_gl_garbage[write_index], 0,
           sizeof(g_gl_garbage[write_index]));
    write_index++;
  }
  g_gl_garbage_count = retained_count;
  return g_gl_process_quarantine_count == 0u &&
         g_gl_garbage_count == 0u;
}

int nexus_gl_resource_release_ring(const NexusWindowsGlResourceApi* api,
                                   NexusWindowsCefGpuSlot* slot) {
  uint32_t index;
  int prepared[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX] = {0};
  if (slot == NULL) {
    return 1;
  }
  if (!nexus_gl_resource_prepare_ring_release(
          api, slot, prepared)) {
    return 0;
  }
  for (index = 0;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX;
       index++) {
    NexusWindowsGlRingImport* entry = &slot->gl_ring[index];
    if (prepared[index]) {
      if (!nexus_gl_resource_retire_entry(api, entry)) {
        return 0;
      }
    }
    else {
      (void)nexus_gl_resource_stash_entry(entry);
    }
  }
  slot->gl_last_ring_slot = -1;
  slot->last_frame_text_len = 0;
  return 1;
}

int nexus_gl_resource_release_slot(const NexusWindowsGlResourceApi* api,
                                   NexusWindowsCefGpuSlot* slot,
                                   int have_context) {
  uint32_t index;
  int prepared[NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX] = {0};
  if (slot == NULL) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
  }
  if (!nexus_gl_resource_prepare_ring_release(
          api, slot, prepared)) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
  }
  for (index = 0;
       index < (uint32_t)NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX;
       index++) {
    NexusWindowsGlRingImport* entry = &slot->gl_ring[index];
    if (nexus_gl_resource_entry_empty(entry)) {
      continue;
    }
    if (have_context && prepared[index]) {
      if (!nexus_gl_resource_retire_entry(api, entry)) {
        return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
      }
    }
    else if (!nexus_gl_resource_stash_entry(entry)) {
      return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
    }
  }
  slot->gl_last_ring_slot = -1;
  slot->gl_swizzle_bgra = 0;
  slot->gl_decode_srgb = 0;
  slot->imported_generation = 0;
  slot->width = 0;
  slot->height = 0;
  slot->frame = 0;
  slot->source_id[0] = '\0';
  slot->gl_context = 0u;
  return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
}
