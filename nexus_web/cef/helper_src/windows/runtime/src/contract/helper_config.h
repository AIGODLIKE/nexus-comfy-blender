#ifndef NEXUS_WEB_UI_RUNTIME_HELPER_CONFIG_H_
#define NEXUS_WEB_UI_RUNTIME_HELPER_CONFIG_H_

#include <cstdint>
#include <string>
#include <vector>

#include "common/contract/protocol_versions.h"

struct HelperProcessOptions {
  std::wstring result_dir;
  std::uintptr_t control_handle = 0;
  std::wstring control_ack_file;
  std::wstring cef_root_dir;
  std::wstring cache_dir;
  std::wstring resource_cache_dir;
  std::string runtime_id;
  std::string helper_key = "shared";
  int helper_protocol = 0;
  int timeout_ms = 86400000;
  int host_pid = 0;
  std::uintptr_t host_watchdog_handle = 0;
  // Inherited file-mapping handle carrying the control/frame keys. Parsed from
  // the command line; the main process reads the blob into the key vectors
  // below early in startup and then zeroes this handle value.
  std::uintptr_t key_mapping_handle = 0;
  // Inherited auto-reset event the host signals after writing a control command,
  // letting the reader wake at once instead of only on its polling interval. Non
  // secret: signaling it cannot inject a command, only prompt an earlier read.
  // Zero when no wakeup channel was delivered; the reader then relies on polling.
  std::uintptr_t control_event_handle = 0;
  std::uintptr_t upstream_mapping_handle = 0;
  std::uint32_t upstream_slot_count = 0;
  std::uint32_t upstream_payload_capacity = 0;
  std::uint64_t upstream_epoch = 0;
  // HMAC keys delivered out-of-band (never on the command line/environment).
  // control_key authenticates control commands; frame_master_key derives each
  // surface's frame key. Empty when no key channel was provided.
  std::vector<std::uint8_t> control_key;
  std::vector<std::uint8_t> frame_master_key;
  // Named shared textures are off by default. When enabled, the randomized name
  // is diagnostic allocation identity only: it is never published on the wire
  // or accepted as an import fallback. The formal path publishes an authenticated
  // Helper source token which the host claims before duplicating the handle.
  bool enable_named_shared_texture = false;
};

#endif  // NEXUS_WEB_UI_RUNTIME_HELPER_CONFIG_H_
