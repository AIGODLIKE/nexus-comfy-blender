#include "runtime/host_lease.h"

HostLease::HostLease(HANDLE host_watchdog_handle)
    : host_watchdog_handle_(host_watchdog_handle) {}

HostLease::~HostLease() {
  Close();
}

bool HostLease::HasHandle() const {
  return host_watchdog_handle_.IsValid();
}

bool HostLease::Expired(DWORD* wait_error) {
  if (wait_error != nullptr) {
    *wait_error = ERROR_SUCCESS;
  }
  if (!host_watchdog_handle_.IsValid()) {
    return false;
  }
  const DWORD wait_result = WaitForSingleObject(host_watchdog_handle_.Get(), 0);
  if (wait_result == WAIT_OBJECT_0) {
    return true;
  }
  if (wait_result == WAIT_TIMEOUT) {
    return false;
  }
  if (wait_error != nullptr) {
    *wait_error = GetLastError();
  }
  return true;
}

void HostLease::Close() {
  host_watchdog_handle_.Reset();
}
