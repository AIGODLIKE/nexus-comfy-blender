#ifndef NEXUS_WEB_BRIDGE_WINDOWS_VK_OWNER_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_VK_OWNER_H_

#include "nexus_web_bridge_windows_internal.h"
#include "nexus_web_bridge_windows_raii.h"

#include <cstdint>
#include <cstring>
#include <type_traits>
#include <utility>

namespace nexus_web::windows {

template<typename DeviceResources>
class BasicImportedImageOwner {
 public:
  static_assert(std::is_nothrow_move_constructible_v<DeviceResources>);
  static_assert(noexcept(
      std::declval<DeviceResources&>().DestroyImage(std::uint64_t{})));
  static_assert(noexcept(
      std::declval<DeviceResources&>().FreeMemory(std::uint64_t{})));

  explicit BasicImportedImageOwner(DeviceResources resources) noexcept
      : resources_(std::move(resources)) {
    std::memset(&entry_, 0, sizeof(entry_));
  }
  ~BasicImportedImageOwner() noexcept {
    if (entry_.image != 0u) {
      resources_.DestroyImage(entry_.image);
    }
    if (entry_.memory != 0u) {
      resources_.FreeMemory(entry_.memory);
    }
  }

  BasicImportedImageOwner(const BasicImportedImageOwner&) = delete;
  BasicImportedImageOwner& operator=(const BasicImportedImageOwner&) = delete;
  BasicImportedImageOwner(BasicImportedImageOwner&&) = delete;
  BasicImportedImageOwner& operator=(BasicImportedImageOwner&&) = delete;

  NexusWindowsRingImport* Out() noexcept { return &entry_; }

  void SetSourceHandle(HANDLE handle) noexcept {
    retained_source_.Reset(handle);
  }

  [[nodiscard]] bool Complete() const noexcept {
    return entry_.image != 0u && entry_.memory != 0u &&
           retained_source_.IsValid();
  }

  [[nodiscard]] NexusWindowsRingImport Release() noexcept {
    entry_.source_handle = static_cast<std::uint64_t>(
        reinterpret_cast<std::uintptr_t>(retained_source_.Release()));
    const NexusWindowsRingImport entry = entry_;
    std::memset(&entry_, 0, sizeof(entry_));
    return entry;
  }

 private:
  DeviceResources resources_;
  NexusWindowsRingImport entry_{};
  UniqueWinHandle retained_source_;
};

}  // namespace nexus_web::windows

#endif  // NEXUS_WEB_BRIDGE_WINDOWS_VK_OWNER_H_
