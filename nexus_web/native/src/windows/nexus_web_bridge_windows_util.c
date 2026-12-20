#include "nexus_web_bridge_windows_internal.h"

#include <bcrypt.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

int nexus_bridge_current_process_is_blender(void) {
  wchar_t path[MAX_PATH * 4];
  const wchar_t* name;
  const DWORD written = GetModuleFileNameW(NULL, path, (DWORD)ARRAYSIZE(path));
  if (written == 0 || written >= ARRAYSIZE(path)) {
    return 0;
  }
  name = wcsrchr(path, L'\\');
  if (name == NULL) {
    name = wcsrchr(path, L'/');
  }
  name = name == NULL ? path : name + 1;
  return _wcsicmp(name, L"blender.exe") == 0;
}

void nexus_bridge_copy_message(char* target,
                               uint32_t target_size,
                               const char* message) {
  if (target == NULL || target_size == 0) {
    return;
  }
  if (message == NULL) {
    target[0] = '\0';
    return;
  }
#if defined(_MSC_VER)
  strncpy_s(target, target_size, message, _TRUNCATE);
#else
  snprintf(target, target_size, "%s", message);
#endif
}

void nexus_bridge_format_message(char* target,
                                 uint32_t target_size,
                                 const char* format,
                                 ...) {
  va_list args;
  if (target == NULL || target_size == 0) {
    return;
  }
  if (format == NULL) {
    target[0] = '\0';
    return;
  }
  va_start(args, format);
#if defined(_MSC_VER)
  _vsnprintf_s(target, target_size, _TRUNCATE, format, args);
#else
  vsnprintf(target, target_size, format, args);
#endif
  va_end(args);
}

const char* nexus_bridge_find_value(const char* text, const char* key) {
  static char value[1024];
  const size_t key_len = strlen(key);
  const char* cursor = text;
  value[0] = '\0';
  while (cursor != NULL && *cursor != '\0') {
    const char* line_end = strpbrk(cursor, "\r\n");
    const size_t line_len = line_end == NULL ? strlen(cursor) : (size_t)(line_end - cursor);
    if (line_len > key_len && strncmp(cursor, key, key_len) == 0 && cursor[key_len] == '=') {
      const size_t raw_len = line_len - key_len - 1u;
      const size_t copy_len = raw_len < (sizeof(value) - 1u) ? raw_len : (sizeof(value) - 1u);
      memcpy(value, cursor + key_len + 1u, copy_len);
      value[copy_len] = '\0';
      return value;
    }
    if (line_end == NULL) {
      break;
    }
    cursor = line_end + 1;
    while (*cursor == '\r' || *cursor == '\n') {
      cursor++;
    }
  }
  return "";
}

void nexus_bridge_close_handle(HANDLE* handle) {
  if (handle != NULL && *handle != NULL) {
    CloseHandle(*handle);
    *handle = NULL;
  }
}

static void nexus_bridge_sanitize_frame_object_part(const char* source,
                                                    char* target,
                                                    uint32_t target_size) {
  uint32_t write_index = 0;
  uint32_t first = UINT32_MAX;
  uint32_t last = 0;
  if (target == NULL || target_size == 0u) {
    return;
  }
  target[0] = '\0';
  if (source == NULL) {
    return;
  }
  for (uint32_t read_index = 0; source[read_index] != '\0' && write_index + 1u < target_size;
       read_index++) {
    const char c = source[read_index];
    const int keep = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') ||
                     (c >= 'a' && c <= 'z') || c == '_';
    target[write_index] = keep ? c : '_';
    if (target[write_index] != '_') {
      if (first == UINT32_MAX) {
        first = write_index;
      }
      last = write_index;
    }
    write_index++;
  }
  target[write_index] = '\0';
  if (first == UINT32_MAX) {
#if defined(_MSC_VER)
    strcpy_s(target, target_size, NEXUS_WEB_WINDOWS_FRAME_SLOT_FALLBACK);
#else
    snprintf(target, target_size, "%s", NEXUS_WEB_WINDOWS_FRAME_SLOT_FALLBACK);
#endif
    return;
  }
  if (first > 0u) {
    memmove(target, target + first, (size_t)(last - first + 1u));
  }
  target[last - first + 1u] = '\0';
}

static int nexus_bridge_parse_shared_frame_channel(const char* channel_id,
                                                   char* slot_suffix,
                                                   uint32_t slot_suffix_size,
                                                   char* epoch,
                                                   uint32_t epoch_size) {
  const char* rest;
  const char* colon;
  const size_t prefix_len = strlen(NEXUS_WEB_WINDOWS_SHARED_FRAME_CHANNEL_PREFIX);
  size_t slot_len;
  size_t epoch_len;
  if (slot_suffix != NULL && slot_suffix_size > 0u) {
    slot_suffix[0] = '\0';
  }
  if (epoch != NULL && epoch_size > 0u) {
    epoch[0] = '\0';
  }
  if (channel_id == NULL || slot_suffix == NULL || slot_suffix_size == 0u ||
      epoch == NULL || epoch_size == 0u ||
      strncmp(channel_id, NEXUS_WEB_WINDOWS_SHARED_FRAME_CHANNEL_PREFIX, prefix_len) != 0) {
    return 0;
  }
  rest = channel_id + prefix_len;
  colon = strchr(rest, ':');
  if (colon == NULL || colon == rest || colon[1] == '\0') {
    return 0;
  }
  slot_len = (size_t)(colon - rest);
  epoch_len = strlen(colon + 1);
  if (slot_len >= slot_suffix_size || epoch_len >= epoch_size) {
    return 0;
  }
  memcpy(slot_suffix, rest, slot_len);
  slot_suffix[slot_len] = '\0';
  memcpy(epoch, colon + 1, epoch_len + 1u);
  return 1;
}

static int nexus_bridge_build_frame_object_name(const char* kind,
                                                const char* slot_suffix,
                                                const char* epoch,
                                                wchar_t* target,
                                                uint32_t target_count) {
  char safe_slot[96];
  char safe_epoch[96];
  char ascii_name[256];
  if (kind == NULL || target == NULL || target_count == 0u) {
    return 0;
  }
  nexus_bridge_sanitize_frame_object_part(slot_suffix, safe_slot, (uint32_t)sizeof(safe_slot));
  nexus_bridge_sanitize_frame_object_part(epoch, safe_epoch, (uint32_t)sizeof(safe_epoch));
#if defined(_MSC_VER)
  if (sprintf_s(ascii_name,
                sizeof(ascii_name),
                "Local\\NexusWebUIFrame%s_%s_%s",
                kind,
                safe_slot,
                safe_epoch) < 0) {
    return 0;
  }
#else
  if (snprintf(ascii_name,
               sizeof(ascii_name),
               "Local\\NexusWebUIFrame%s_%s_%s",
               kind,
               safe_slot,
               safe_epoch) >= (int)sizeof(ascii_name)) {
    return 0;
  }
#endif
  return nexus_bridge_widen_ascii(ascii_name, target, target_count);
}

int nexus_bridge_shared_frame_channel_from_slot_config(const NexusWebBridgeSlotStartConfig* config,
                                                       NexusWindowsCefGpuSlot* slot) {
  char raw_slot_suffix[96];
  char raw_epoch[96];
  wchar_t mapping_name[256];
  HANDLE mapping;
  void* view;
  if (config == NULL || slot == NULL ||
      config->struct_size != sizeof(NexusWebBridgeSlotStartConfig) ||
      config->frame_transport != NEXUS_WEB_FRAME_TRANSPORT_WINDOWS_SHARED_MEMORY ||
      !nexus_bridge_parse_shared_frame_channel(config->frame_channel_id,
                                               raw_slot_suffix,
                                               (uint32_t)sizeof(raw_slot_suffix),
                                               raw_epoch,
                                               (uint32_t)sizeof(raw_epoch)) ||
      !nexus_bridge_build_frame_object_name(
          "Descriptor", raw_slot_suffix, raw_epoch, mapping_name, (uint32_t)ARRAYSIZE(mapping_name))) {
    return 0;
  }

  if (!nexus_bridge_create_shared_frame_channel_candidate(
          mapping_name, &mapping, &view)) {
    return 0;
  }
  slot->frame_shared_mapping = mapping;
  slot->frame_shared_memory = (NexusWebWindowsFrameSharedMemory*)view;
  return 1;
}

void nexus_bridge_initialize_shared_frame_channel(
    NexusWindowsCefGpuSlot* slot) {
  NexusWebWindowsFrameSharedMemory* shared;
  if (slot == NULL || slot->frame_shared_memory == NULL) {
    return;
  }
  shared = slot->frame_shared_memory;
  SecureZeroMemory(shared, sizeof(*shared));
  shared->magic = NEXUS_WEB_WINDOWS_FRAME_SHARED_MAGIC;
  shared->version = NEXUS_WEB_WINDOWS_FRAME_SHARED_VERSION;
  shared->state = NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_EMPTY;
}

int nexus_bridge_read_frame_descriptor(const NexusWindowsCefGpuSlot* slot,
                                       char* target,
                                       uint32_t target_size,
                                       uint32_t* out_len) {
  const NexusWebWindowsFrameSharedMemory* shared;
  uint64_t sequence_before;
  uint64_t sequence_after;
  uint32_t text_length;
  if (out_len != NULL) {
    *out_len = 0;
  }
  if (slot == NULL || slot->frame_shared_memory == NULL || target == NULL || target_size == 0u) {
    return 0;
  }
  shared = slot->frame_shared_memory;
  if (shared->magic != NEXUS_WEB_WINDOWS_FRAME_SHARED_MAGIC ||
      shared->version != NEXUS_WEB_WINDOWS_FRAME_SHARED_VERSION ||
      shared->state != NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_READY) {
    return 0;
  }
  MemoryBarrier();
  sequence_before = shared->sequence;
  text_length = shared->text_length;
  if (sequence_before == 0u || text_length == 0u ||
      text_length >= target_size ||
      text_length > NEXUS_WEB_WINDOWS_FRAME_SHARED_TEXT_CAPACITY) {
    return 0;
  }
  memcpy(target, shared->text, (size_t)text_length);
  target[text_length] = '\0';
  MemoryBarrier();
  sequence_after = shared->sequence;
  if (shared->state != NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_READY ||
      sequence_after != sequence_before ||
      shared->text_length != text_length) {
    target[0] = '\0';
    return 0;
  }
  if (out_len != NULL) {
    *out_len = text_length;
  }
  return 1;
}

int nexus_bridge_frame_text_matches_cache(const NexusWindowsCefGpuSlot* slot,
                                          const char* frame_text,
                                          uint32_t frame_text_len) {
  if (slot == NULL || frame_text == NULL || frame_text_len == 0u ||
      slot->last_frame_text_len != frame_text_len) {
    return 0;
  }
  /* memcmp over the exact length, never strcmp: the descriptor could contain an
     embedded NUL, and a string compare would stop there and forge a match. */
  return memcmp(slot->last_frame_text, frame_text, (size_t)frame_text_len) == 0;
}

void nexus_bridge_frame_cache_store(NexusWindowsCefGpuSlot* slot,
                                    const char* frame_text,
                                    uint32_t frame_text_len) {
  if (slot == NULL) {
    return;
  }
  if (frame_text == NULL || frame_text_len == 0u ||
      frame_text_len > (uint32_t)sizeof(slot->last_frame_text)) {
    /* Empty or over-long: drop the cache so the next draw re-verifies instead of
       matching against a truncated copy. */
    slot->last_frame_text_len = 0;
    return;
  }
  memcpy(slot->last_frame_text, frame_text, (size_t)frame_text_len);
  slot->last_frame_text_len = frame_text_len;
}

int nexus_bridge_widen_ascii(const char* source, wchar_t* target, uint32_t target_count) {
  if (source == NULL || target == NULL || target_count == 0) {
    return 0;
  }
  const size_t source_len = strlen(source);
  if (source_len + 1u > target_count) {
    return 0;
  }
  for (size_t index = 0; index <= source_len; index++) {
    target[index] = (wchar_t)(unsigned char)source[index];
  }
  return 1;
}

uint64_t nexus_bridge_parse_u64(const char* value) {
  if (value == NULL || *value == '\0') {
    return 0;
  }
  return _strtoui64(value, NULL, 0);
}

int nexus_bridge_parse_u32_auto(const char* value, uint32_t* target) {
  char* end = NULL;
  unsigned long parsed;
  if (value == NULL || *value == '\0' || target == NULL) {
    return 0;
  }
  parsed = strtoul(value, &end, 0);
  if (end == value || end == NULL || *end != '\0' || parsed > UINT32_MAX) {
    return 0;
  }
  *target = (uint32_t)parsed;
  return 1;
}

static int nexus_bridge_hex_nibble(char c) {
  if (c >= '0' && c <= '9') {
    return c - '0';
  }
  if (c >= 'a' && c <= 'f') {
    return c - 'a' + 10;
  }
  if (c >= 'A' && c <= 'F') {
    return c - 'A' + 10;
  }
  return -1;
}

/* Cached HMAC-SHA256 algorithm provider. Opening a provider is comparatively
   expensive (Microsoft recommends caching it rather than reopening per call); it
   is key independent, so one cached provider serves every per-slot key. The hash
   object stays per call because it binds the key at creation. The bridge draws on
   a single thread, so the lazy open needs no lock. */
static BCRYPT_ALG_HANDLE g_hmac_algorithm = NULL;

void nexus_bridge_hmac_release_provider(void) {
  if (g_hmac_algorithm != NULL) {
    BCryptCloseAlgorithmProvider(g_hmac_algorithm, 0);
    g_hmac_algorithm = NULL;
  }
}

int nexus_bridge_hmac_sha256_hex(const uint8_t* key,
                                 uint32_t key_len,
                                 const char* message,
                                 uint32_t message_len,
                                 char* out_hex,
                                 uint32_t out_size) {
  static const char hex_chars[] = "0123456789abcdef";
  unsigned char digest[32];
  uint32_t index;
  int ok = 0;
  if (out_hex == NULL || out_size < 65u || message == NULL) {
    return 0;
  }
  if (g_hmac_algorithm == NULL) {
    if (BCryptOpenAlgorithmProvider(
            &g_hmac_algorithm, BCRYPT_SHA256_ALGORITHM, NULL, BCRYPT_ALG_HANDLE_HMAC_FLAG) != 0) {
      g_hmac_algorithm = NULL;
      return 0;
    }
  }
  if (nexus_bridge_hmac_sha256_digest(
          g_hmac_algorithm, key, key_len, message, message_len, digest,
          (uint32_t)sizeof(digest))) {
    for (index = 0; index < 32u; index++) {
      out_hex[index * 2u] = hex_chars[(digest[index] >> 4) & 0x0F];
      out_hex[index * 2u + 1u] = hex_chars[digest[index] & 0x0F];
    }
    out_hex[64] = '\0';
    ok = 1;
  }
  return ok;
}

int nexus_bridge_decode_hex(const char* hex,
                            uint8_t* out,
                            uint32_t out_size,
                            uint32_t* out_len) {
  size_t length;
  size_t index;
  if (hex == NULL || out == NULL || out_len == NULL) {
    return 0;
  }
  length = strlen(hex);
  if (length == 0u || (length % 2u) != 0u || (length / 2u) > (size_t)out_size) {
    return 0;
  }
  for (index = 0; index < length; index += 2u) {
    const int high = nexus_bridge_hex_nibble(hex[index]);
    const int low = nexus_bridge_hex_nibble(hex[index + 1u]);
    if (high < 0 || low < 0) {
      return 0;
    }
    out[index / 2u] = (uint8_t)((high << 4) | low);
  }
  *out_len = (uint32_t)(length / 2u);
  return 1;
}

int nexus_bridge_frame_key_from_slot_config(const NexusWebBridgeSlotStartConfig* config,
                                            uint8_t* key,
                                            uint32_t key_cap,
                                            uint32_t* key_len) {
  if (config == NULL || key == NULL || key_len == NULL) {
    return 0;
  }
  *key_len = 0;
  if (config->frame_auth_token == NULL || config->frame_auth_token[0] == '\0') {
    return 0;
  }
  return nexus_bridge_decode_hex(config->frame_auth_token, key, key_cap, key_len);
}

static int nexus_bridge_constant_time_equals(const char* a, const char* b, size_t length) {
  unsigned char diff = 0;
  size_t index;
  for (index = 0; index < length; index++) {
    diff = (unsigned char)(diff | (unsigned char)(a[index] ^ b[index]));
  }
  return diff == 0;
}

int nexus_bridge_verify_frame_mac(const NexusWindowsCefGpuSlot* slot,
                                  const char* frame_text) {
  const char* marker;
  const char* mac_value;
  size_t body_len;
  size_t mac_len;
  char expected[65];
  if (slot == NULL || frame_text == NULL || slot->frame_key_len == 0u) {
    return 0;
  }
  /* The producer appends "frame_mac=<hex>\n" after a body that always ends with
     a newline. Locating that boundary newline keeps the MAC'd body byte-exact
     with what the helper signed: every byte up to and including the newline. */
  marker = strstr(frame_text, "\nframe_mac=");
  if (marker == NULL) {
    return 0;
  }
  body_len = (size_t)(marker - frame_text) + 1u;  /* include the boundary '\n' */
  mac_value = marker + 11;  /* skip "\n" + "frame_mac" + "=" */
  mac_len = 0;
  while (mac_value[mac_len] != '\0' && mac_value[mac_len] != '\r' &&
         mac_value[mac_len] != '\n') {
    mac_len++;
  }
  if (mac_len != 64u || mac_value[64] != '\n' || mac_value[65] != '\0') {
    return 0;
  }
  if (!nexus_bridge_hmac_sha256_hex(slot->frame_key, slot->frame_key_len, frame_text,
                                    (uint32_t)body_len, expected, (uint32_t)sizeof(expected))) {
    return 0;
  }
  return nexus_bridge_constant_time_equals(expected, mac_value, 64u);
}
