#ifndef NEXUS_WEB_UI_RUNTIME_WIN_POWER_THROTTLING_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_POWER_THROTTLING_H_

namespace nexus_web_helper {

// Best-effort opt-out of Windows 11 non-visible timer-resolution throttling
// and EcoQoS execution-speed throttling for the current process.
void DisableProcessPowerThrottling() noexcept;

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_POWER_THROTTLING_H_
