#ifndef NEXUS_WEB_BRIDGE_WINDOWS_RAII_H_
#define NEXUS_WEB_BRIDGE_WINDOWS_RAII_H_

#include <windows.h>

#include <utility>

namespace nexus_web::windows {

class UniqueWinHandle {
 public:
  UniqueWinHandle() noexcept = default;
  explicit UniqueWinHandle(HANDLE handle) noexcept : handle_(handle) {}
  ~UniqueWinHandle() noexcept { Reset(); }

  UniqueWinHandle(const UniqueWinHandle&) = delete;
  UniqueWinHandle& operator=(const UniqueWinHandle&) = delete;

  UniqueWinHandle(UniqueWinHandle&& other) noexcept
      : handle_(other.Release()) {}
  UniqueWinHandle& operator=(UniqueWinHandle&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  [[nodiscard]] bool IsValid() const noexcept {
    return handle_ != nullptr && handle_ != INVALID_HANDLE_VALUE;
  }
  [[nodiscard]] HANDLE Get() const noexcept { return handle_; }

  HANDLE* Put() noexcept {
    Reset();
    return &handle_;
  }

  [[nodiscard]] HANDLE Release() noexcept {
    return std::exchange(handle_, nullptr);
  }

  void Reset(HANDLE handle = nullptr) noexcept {
    if (IsValid()) {
      CloseHandle(handle_);
    }
    handle_ = handle;
  }

 private:
  HANDLE handle_ = nullptr;
};

}  // namespace nexus_web::windows

#endif  // NEXUS_WEB_BRIDGE_WINDOWS_RAII_H_
