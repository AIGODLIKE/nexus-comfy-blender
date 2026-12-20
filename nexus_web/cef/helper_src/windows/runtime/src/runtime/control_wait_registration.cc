#include "runtime/control_wait_registration.h"

ControlWaitRegistration::ControlWaitRegistration(HANDLE event_handle)
    : event_(event_handle) {}

ControlWaitRegistration::~ControlWaitRegistration() {
  if (!Stop()) {
    // A live registration can still enter its callback. Preserve the event
    // rather than closing the object out from under that registration; the OS
    // reclaims both when this short-lived helper process exits.
    event_.Release();
  }
}

bool ControlWaitRegistration::HasEvent() const {
  return event_.IsValid();
}

bool ControlWaitRegistration::Start(WAITORTIMERCALLBACK callback,
                                    void* context) {
  if (!HasEvent() || registration_ != nullptr || callback == nullptr) {
    return false;
  }
  HANDLE candidate = nullptr;
  if (!RegisterWaitForSingleObject(&candidate, event_.Get(), callback, context,
                                   INFINITE, WT_EXECUTEDEFAULT)) {
    return false;
  }
  registration_ = candidate;
  return true;
}

bool ControlWaitRegistration::Stop() {
  if (registration_ != nullptr) {
    // This owner is stopped only from the CEF UI thread, never from its own
    // wait callback. INVALID_HANDLE_VALUE therefore blocks until every callback
    // has returned and gives a single, observable handoff point.
    if (!UnregisterWaitEx(registration_, INVALID_HANDLE_VALUE)) {
      return false;
    }
    registration_ = nullptr;
  }
  event_.Reset();
  return true;
}
