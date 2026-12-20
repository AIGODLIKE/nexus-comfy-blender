#ifndef NEXUS_WEB_MACOS_RESOURCE_H_
#define NEXUS_WEB_MACOS_RESOURCE_H_

#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>

#include <utility>

namespace nexus_web::macos {

class MachSendRight {
 public:
  MachSendRight() = default;
  explicit MachSendRight(mach_port_t name) noexcept : name_(name) {}
  ~MachSendRight() { Reset(); }

  MachSendRight(MachSendRight&& other) noexcept : name_(other.Release()) {}
  MachSendRight& operator=(MachSendRight&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  MachSendRight(const MachSendRight&) = delete;
  MachSendRight& operator=(const MachSendRight&) = delete;

  mach_port_t get() const noexcept { return name_; }
  explicit operator bool() const noexcept { return name_ != MACH_PORT_NULL; }

  mach_port_t Release() noexcept {
    const mach_port_t name = name_;
    name_ = MACH_PORT_NULL;
    return name;
  }

  void Reset(mach_port_t name = MACH_PORT_NULL) noexcept {
    if (name_ != MACH_PORT_NULL) {
      mach_port_deallocate(mach_task_self(), name_);
    }
    name_ = name;
  }

  void Swap(MachSendRight& other) noexcept {
    std::swap(name_, other.name_);
  }

 private:
  mach_port_t name_ = MACH_PORT_NULL;
};

class MachReceiveRight {
 public:
  MachReceiveRight() = default;
  ~MachReceiveRight() { Reset(); }

  MachReceiveRight(MachReceiveRight&& other) noexcept
      : name_(other.name_), owns_send_uref_(other.owns_send_uref_) {
    other.name_ = MACH_PORT_NULL;
    other.owns_send_uref_ = false;
  }

  MachReceiveRight& operator=(MachReceiveRight&& other) noexcept {
    if (this != &other) {
      Reset();
      name_ = other.name_;
      owns_send_uref_ = other.owns_send_uref_;
      other.name_ = MACH_PORT_NULL;
      other.owns_send_uref_ = false;
    }
    return *this;
  }

  MachReceiveRight(const MachReceiveRight&) = delete;
  MachReceiveRight& operator=(const MachReceiveRight&) = delete;

  kern_return_t AllocateWithSendRight() noexcept {
    Reset();
    kern_return_t result = mach_port_allocate(
        mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &name_);
    if (result != KERN_SUCCESS) {
      name_ = MACH_PORT_NULL;
      return result;
    }
    result = mach_port_insert_right(
        mach_task_self(), name_, name_, MACH_MSG_TYPE_MAKE_SEND);
    if (result != KERN_SUCCESS) {
      mach_port_destruct(mach_task_self(), name_, 0, 0);
      name_ = MACH_PORT_NULL;
      return result;
    }
    owns_send_uref_ = true;
    return KERN_SUCCESS;
  }

  mach_port_t get() const noexcept { return name_; }
  explicit operator bool() const noexcept { return name_ != MACH_PORT_NULL; }

  void Reset() noexcept {
    if (name_ != MACH_PORT_NULL) {
      mach_port_destruct(
          mach_task_self(), name_, owns_send_uref_ ? -1 : 0, 0);
    }
    name_ = MACH_PORT_NULL;
    owns_send_uref_ = false;
  }

  void Swap(MachReceiveRight& other) noexcept {
    std::swap(name_, other.name_);
    std::swap(owns_send_uref_, other.owns_send_uref_);
  }

 private:
  mach_port_t name_ = MACH_PORT_NULL;
  bool owns_send_uref_ = false;
};

template <typename T>
class UniqueCFRef {
 public:
  UniqueCFRef() = default;
  explicit UniqueCFRef(T value) noexcept : value_(value) {}
  ~UniqueCFRef() { Reset(); }

  UniqueCFRef(UniqueCFRef&& other) noexcept : value_(other.Release()) {}
  UniqueCFRef& operator=(UniqueCFRef&& other) noexcept {
    if (this != &other) {
      Reset(other.Release());
    }
    return *this;
  }

  UniqueCFRef(const UniqueCFRef&) = delete;
  UniqueCFRef& operator=(const UniqueCFRef&) = delete;

  T get() const noexcept { return value_; }
  explicit operator bool() const noexcept { return value_ != nullptr; }

  T Release() noexcept {
    T value = value_;
    value_ = nullptr;
    return value;
  }

  void Reset(T value = nullptr) noexcept {
    if (value_ != nullptr) {
      CFRelease(value_);
    }
    value_ = value;
  }

  void Swap(UniqueCFRef& other) noexcept {
    std::swap(value_, other.value_);
  }

 private:
  T value_ = nullptr;
};

}  // namespace nexus_web::macos

#endif  // NEXUS_WEB_MACOS_RESOURCE_H_
