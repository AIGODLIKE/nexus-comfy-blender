#ifndef NEXUS_WEB_UI_RUNTIME_WIN_SCOPED_RESOURCES_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_SCOPED_RESOURCES_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <bcrypt.h>

#include <utility>

namespace nexus_web_helper {

class ScopedKernelHandle {
 public:
  ScopedKernelHandle() = default;
  explicit ScopedKernelHandle(HANDLE handle) : handle_(handle) {}
  ~ScopedKernelHandle() { Reset(); }

  ScopedKernelHandle(ScopedKernelHandle&& other) noexcept
      : handle_(other.Release()) {}
  ScopedKernelHandle& operator=(ScopedKernelHandle&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedKernelHandle(const ScopedKernelHandle&) = delete;
  ScopedKernelHandle& operator=(const ScopedKernelHandle&) = delete;

  bool IsValid() const {
    return handle_ != nullptr && handle_ != INVALID_HANDLE_VALUE;
  }
  HANDLE Get() const { return handle_; }
  HANDLE* Out() {
    Reset();
    return &handle_;
  }
  HANDLE Release() {
    HANDLE handle = handle_;
    handle_ = nullptr;
    return handle;
  }
  void Reset(HANDLE handle = nullptr) {
    if (IsValid()) {
      CloseHandle(handle_);
    }
    handle_ = handle;
  }

 private:
  HANDLE handle_ = nullptr;
};

class ScopedFileHandle {
 public:
  ScopedFileHandle() = default;
  explicit ScopedFileHandle(HANDLE handle) : handle_(handle) {}
  ~ScopedFileHandle() { Reset(); }

  ScopedFileHandle(ScopedFileHandle&& other) noexcept
      : handle_(other.Release()) {}
  ScopedFileHandle& operator=(ScopedFileHandle&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedFileHandle(const ScopedFileHandle&) = delete;
  ScopedFileHandle& operator=(const ScopedFileHandle&) = delete;

  bool IsValid() const {
    return handle_ != nullptr && handle_ != INVALID_HANDLE_VALUE;
  }
  HANDLE Get() const { return handle_; }
  HANDLE get() const { return Get(); }
  HANDLE Release() {
    HANDLE handle = handle_;
    handle_ = INVALID_HANDLE_VALUE;
    return handle;
  }
  void Reset(HANDLE handle = INVALID_HANDLE_VALUE) {
    if (IsValid()) {
      CloseHandle(handle_);
    }
    handle_ = handle;
  }
  void Close() { Reset(); }

 private:
  HANDLE handle_ = INVALID_HANDLE_VALUE;
};

class ScopedMappedView {
 public:
  ScopedMappedView() = default;
  explicit ScopedMappedView(void* view) : view_(view) {}
  ~ScopedMappedView() { Reset(); }

  ScopedMappedView(ScopedMappedView&& other) noexcept
      : view_(other.Release()) {}
  ScopedMappedView& operator=(ScopedMappedView&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedMappedView(const ScopedMappedView&) = delete;
  ScopedMappedView& operator=(const ScopedMappedView&) = delete;

  void* Get() const { return view_; }
  void* Release() {
    void* view = view_;
    view_ = nullptr;
    return view;
  }
  void Reset(void* view = nullptr) {
    if (view_ != nullptr) {
      UnmapViewOfFile(view_);
    }
    view_ = view;
  }

 private:
  void* view_ = nullptr;
};

template <typename T>
class ScopedLocalMemory {
 public:
  ScopedLocalMemory() = default;
  explicit ScopedLocalMemory(T* value) : value_(value) {}
  ~ScopedLocalMemory() { Reset(); }

  ScopedLocalMemory(ScopedLocalMemory&& other) noexcept
      : value_(other.Release()) {}
  ScopedLocalMemory& operator=(ScopedLocalMemory&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedLocalMemory(const ScopedLocalMemory&) = delete;
  ScopedLocalMemory& operator=(const ScopedLocalMemory&) = delete;

  T* Get() const { return value_; }
  T** Out() {
    Reset();
    return &value_;
  }
  T* Release() {
    T* value = value_;
    value_ = nullptr;
    return value;
  }
  void Reset(T* value = nullptr) {
    if (value_ != nullptr) {
      LocalFree(value_);
    }
    value_ = value;
  }

 private:
  T* value_ = nullptr;
};

class ScopedBcryptAlgorithm {
 public:
  ScopedBcryptAlgorithm() = default;
  ~ScopedBcryptAlgorithm() { Reset(); }

  ScopedBcryptAlgorithm(ScopedBcryptAlgorithm&& other) noexcept
      : value_(other.Release()) {}
  ScopedBcryptAlgorithm& operator=(ScopedBcryptAlgorithm&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedBcryptAlgorithm(const ScopedBcryptAlgorithm&) = delete;
  ScopedBcryptAlgorithm& operator=(const ScopedBcryptAlgorithm&) = delete;

  BCRYPT_ALG_HANDLE Get() const { return value_; }
  BCRYPT_ALG_HANDLE* Out() {
    Reset();
    return &value_;
  }
  BCRYPT_ALG_HANDLE Release() {
    BCRYPT_ALG_HANDLE value = value_;
    value_ = nullptr;
    return value;
  }
  void Reset(BCRYPT_ALG_HANDLE value = nullptr) {
    if (value_ != nullptr) {
      BCryptCloseAlgorithmProvider(value_, 0);
    }
    value_ = value;
  }

 private:
  BCRYPT_ALG_HANDLE value_ = nullptr;
};

class ScopedBcryptHash {
 public:
  ScopedBcryptHash() = default;
  ~ScopedBcryptHash() { Reset(); }

  ScopedBcryptHash(ScopedBcryptHash&& other) noexcept
      : value_(other.Release()) {}
  ScopedBcryptHash& operator=(ScopedBcryptHash&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  ScopedBcryptHash(const ScopedBcryptHash&) = delete;
  ScopedBcryptHash& operator=(const ScopedBcryptHash&) = delete;

  BCRYPT_HASH_HANDLE Get() const { return value_; }
  BCRYPT_HASH_HANDLE* Out() {
    Reset();
    return &value_;
  }
  BCRYPT_HASH_HANDLE Release() {
    BCRYPT_HASH_HANDLE value = value_;
    value_ = nullptr;
    return value;
  }
  void Reset(BCRYPT_HASH_HANDLE value = nullptr) {
    if (value_ != nullptr) {
      BCryptDestroyHash(value_);
    }
    value_ = value;
  }

 private:
  BCRYPT_HASH_HANDLE value_ = nullptr;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_SCOPED_RESOURCES_H_
