#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win/power_throttling.h"

#ifndef PROCESS_POWER_THROTTLING_CURRENT_VERSION
#define PROCESS_POWER_THROTTLING_CURRENT_VERSION 1
#endif

#ifndef PROCESS_POWER_THROTTLING_EXECUTION_SPEED
#define PROCESS_POWER_THROTTLING_EXECUTION_SPEED 0x1
#endif

#ifndef PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION
#define PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION 0x4
#endif

namespace nexus_web_helper {
namespace {

void DisablePowerThrottlingFlag(ULONG flag) noexcept {
  PROCESS_POWER_THROTTLING_STATE state = {};
  state.Version = PROCESS_POWER_THROTTLING_CURRENT_VERSION;
  state.ControlMask = flag;
  state.StateMask = 0;
  SetProcessInformation(GetCurrentProcess(), ProcessPowerThrottling, &state,
                        sizeof(state));
}

}  // namespace

void DisableProcessPowerThrottling() noexcept {
  // Issue separate calls because Windows 10 rejects IGNORE_TIMER_RESOLUTION
  // (0x4) with ERROR_INVALID_PARAMETER while still accepting EXECUTION_SPEED.
  DisablePowerThrottlingFlag(PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION);
  DisablePowerThrottlingFlag(PROCESS_POWER_THROTTLING_EXECUTION_SPEED);
}

}  // namespace nexus_web_helper
