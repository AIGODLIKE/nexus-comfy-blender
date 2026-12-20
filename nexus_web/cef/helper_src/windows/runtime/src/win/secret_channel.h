#ifndef NEXUS_WEB_UI_RUNTIME_WIN_SECRET_CHANNEL_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_SECRET_CHANNEL_H_

#include <cstdint>
#include <vector>

// Keys the host shares with the helper through an inherited, anonymous
// file-mapping handle. The bytes never travel on the command line or in the
// environment (both are readable by other same-user processes); only the
// non-secret handle value is passed on the command line.
struct HelperSecretKeys {
  std::vector<std::uint8_t> control_key;
  std::vector<std::uint8_t> frame_master_key;
  bool ok = false;
};

// Read the shared key blob from an inherited file-mapping handle (the integer
// value passed via --nexus-web-ui-key-handle). Maps a read-only view, validates
// the fixed magic/version header, copies the two keys out, then unmaps and
// closes the handle so it does not linger or get inherited by CEF subprocesses.
// Returns ok=false (and empty keys) on any failure; callers must fail closed.
HelperSecretKeys ReadInheritedHelperKeys(std::uintptr_t mapping_handle);

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_SECRET_CHANNEL_H_
