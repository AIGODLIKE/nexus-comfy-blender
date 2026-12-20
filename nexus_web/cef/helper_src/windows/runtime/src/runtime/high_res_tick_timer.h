#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_HIGH_RES_TICK_TIMER_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_HIGH_RES_TICK_TIMER_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <atomic>
#include <cstdint>
#include <functional>
#include <mutex>

#include "win/scoped_resources.h"

namespace nexus_web_helper {

// Single lazily-started worker thread driven by a high-resolution waitable
// timer (CreateWaitableTimerExW with CREATE_WAITABLE_TIMER_HIGH_RESOLUTION and
// fallback to CreateWaitableTimerW). Sleeps idle with 0% CPU between drags and
// coalesces in-flight UI-thread ticks via an atomic guard.
class HighResTickTimer {
 public:
  // Called from the worker thread when a tick fires and no previous UI task is
  // still pending. Returns true if the task was posted to the UI thread.
  using TickCallback = std::function<bool(unsigned int generation)>;

  HighResTickTimer() = default;
  ~HighResTickTimer();

  HighResTickTimer(const HighResTickTimer&) = delete;
  HighResTickTimer& operator=(const HighResTickTimer&) = delete;

  bool Arm(unsigned int generation,
           std::int64_t interval_us,
           TickCallback callback);
  void Disarm();
  void AcknowledgeTickDispatched();
  bool Shutdown();
  bool IsStarted() const;

 private:
  static unsigned __stdcall WorkerThreadMain(void* context);
  void RunLoop();
  bool EnsureStartedLocked();

  mutable std::mutex mutex_;
  ScopedKernelHandle wake_event_;
  ScopedKernelHandle timer_handle_;
  ScopedKernelHandle worker_thread_;
  unsigned worker_thread_id_ = 0;
  TickCallback tick_callback_;
  unsigned int generation_ = 0;
  std::int64_t interval_us_ = 0;
  std::uint64_t config_version_ = 0;
  bool armed_ = false;
  bool started_ = false;
  bool shutdown_ = false;
  std::atomic<bool> tick_in_flight_{false};
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_HIGH_RES_TICK_TIMER_H_
