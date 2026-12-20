#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_SCOPED_POSIX_RESOURCE_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_SCOPED_POSIX_RESOURCE_H_

#include <sys/mman.h>
#include <unistd.h>

#include <cstddef>
#include <utility>

namespace nexus_web_helper {

class ScopedFileDescriptor {
 public:
  ScopedFileDescriptor() = default;
  explicit ScopedFileDescriptor(int fd) noexcept : fd_(fd) {}
  ~ScopedFileDescriptor() { Reset(); }

  ScopedFileDescriptor(ScopedFileDescriptor&& other) noexcept
      : fd_(other.Release()) {}
  ScopedFileDescriptor& operator=(ScopedFileDescriptor&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedFileDescriptor(const ScopedFileDescriptor&) = delete;
  ScopedFileDescriptor& operator=(const ScopedFileDescriptor&) = delete;

  bool IsValid() const noexcept { return fd_ >= 0; }
  int get() const noexcept { return fd_; }

  int Release() noexcept {
    const int result = fd_;
    fd_ = -1;
    return result;
  }

  void Reset(int fd = -1) noexcept {
    if (IsValid()) {
      ::close(fd_);
    }
    fd_ = fd;
  }

  void Close() noexcept { Reset(); }

 private:
  int fd_ = -1;
};

class ScopedMmapRegion {
 public:
  ScopedMmapRegion() = default;
  ScopedMmapRegion(void* address, std::size_t size) noexcept
      : address_(address == MAP_FAILED ? nullptr : address), size_(size) {}
  ~ScopedMmapRegion() { Reset(); }

  ScopedMmapRegion(ScopedMmapRegion&& other) noexcept
      : address_(other.address_), size_(other.size_) {
    other.address_ = nullptr;
    other.size_ = 0;
  }
  ScopedMmapRegion& operator=(ScopedMmapRegion&& other) noexcept {
    if (this != &other) {
      Reset();
      address_ = other.address_;
      size_ = other.size_;
      other.address_ = nullptr;
      other.size_ = 0;
    }
    return *this;
  }

  ScopedMmapRegion(const ScopedMmapRegion&) = delete;
  ScopedMmapRegion& operator=(const ScopedMmapRegion&) = delete;

  bool IsValid() const noexcept { return address_ != nullptr; }
  void* get() const noexcept { return address_; }
  std::size_t size() const noexcept { return size_; }

  void Reset() noexcept {
    if (IsValid()) {
      ::munmap(address_, size_);
    }
    address_ = nullptr;
    size_ = 0;
  }

 private:
  void* address_ = nullptr;
  std::size_t size_ = 0;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_SCOPED_POSIX_RESOURCE_H_
