#ifndef NEXUS_WEB_UI_RUNTIME_HOST_LEASE_H_
#define NEXUS_WEB_UI_RUNTIME_HOST_LEASE_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win/scoped_resources.h"

class HostLease {
 public:
  explicit HostLease(HANDLE host_watchdog_handle);
  ~HostLease();

  bool HasHandle() const;
  bool Expired(DWORD* wait_error);
  void Close();

 private:
  nexus_web_helper::ScopedKernelHandle host_watchdog_handle_;
};

#endif  // NEXUS_WEB_UI_RUNTIME_HOST_LEASE_H_
