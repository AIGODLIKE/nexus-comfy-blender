#ifndef NEXUS_WEB_UI_RUNTIME_CONTROL_WAIT_REGISTRATION_H_
#define NEXUS_WEB_UI_RUNTIME_CONTROL_WAIT_REGISTRATION_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win/scoped_resources.h"

class ControlWaitRegistration {
 public:
  explicit ControlWaitRegistration(HANDLE event_handle);
  ~ControlWaitRegistration();

  ControlWaitRegistration(const ControlWaitRegistration&) = delete;
  ControlWaitRegistration& operator=(const ControlWaitRegistration&) = delete;

  bool HasEvent() const;
  bool Start(WAITORTIMERCALLBACK callback, void* context);
  bool Stop();

 private:
  nexus_web_helper::ScopedKernelHandle event_;
  HANDLE registration_ = nullptr;
};

#endif  // NEXUS_WEB_UI_RUNTIME_CONTROL_WAIT_REGISTRATION_H_
