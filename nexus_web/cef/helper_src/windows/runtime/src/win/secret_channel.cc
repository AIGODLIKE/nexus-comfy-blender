#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win/secret_channel.h"

#include <cstring>

#include "win/scoped_resources.h"

namespace {

// Fixed blob layout shared byte-for-byte with the Python host writer:
//   magic[4] = "NXK1", control_key[32], frame_master_key[32].
constexpr unsigned char kMagic[4] = {'N', 'X', 'K', '1'};
constexpr std::size_t kKeySize = 32;
constexpr std::size_t kBlobSize = sizeof(kMagic) + kKeySize + kKeySize;

}  // namespace

HelperSecretKeys ReadInheritedHelperKeys(std::uintptr_t mapping_handle) {
  HelperSecretKeys keys;
  if (mapping_handle == 0) {
    return keys;
  }
  nexus_web_helper::ScopedKernelHandle handle(
      reinterpret_cast<HANDLE>(mapping_handle));
  nexus_web_helper::ScopedMappedView view(
      MapViewOfFile(handle.Get(), FILE_MAP_READ, 0, 0, kBlobSize));
  if (view.Get() != nullptr) {
    const unsigned char* bytes =
        static_cast<const unsigned char*>(view.Get());
    if (std::memcmp(bytes, kMagic, sizeof(kMagic)) == 0) {
      const unsigned char* control = bytes + sizeof(kMagic);
      const unsigned char* master = control + kKeySize;
      keys.control_key.assign(control, control + kKeySize);
      keys.frame_master_key.assign(master, master + kKeySize);
      keys.ok = true;
    }
  }
  // Close the inherited handle as soon as the keys are copied so it cannot be
  // re-inherited by CEF subprocesses or linger for the helper's lifetime.
  return keys;
}
