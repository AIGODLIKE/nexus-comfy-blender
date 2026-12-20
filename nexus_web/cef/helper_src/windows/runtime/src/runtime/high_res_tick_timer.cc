#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <process.h>

#include "runtime/high_res_tick_timer.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <utility>

#ifndef CREATE_WAITABLE_TIMER_HIGH_RESOLUTION
#define CREATE_WAITABLE_TIMER_HIGH_RESOLUTION 0x00000002
#endif

namespace nexus_web_helper {
namespace {

using SteadyClock = std::chrono::steady_clock;

constexpr std::int64_t kMinIntervalUs = 1000;

bool ProgramRelativeWaitableTimer(HANDLE timer_handle,
                                  std::int64_t wait_100ns) {
  LARGE_INTEGER due_time = {};
  due_time.QuadPart = -std::max<std::int64_t>(1, wait_100ns);
  return SetWaitableTimerEx(timer_handle, &due_time, 0, nullptr, nullptr,
                            nullptr, 0) != FALSE;
}

std::int64_t AdvancePhaseAnchoredWait100ns(SteadyClock::time_point now,
                                           std::chrono::microseconds period,
                                           bool reset_phase,
                                           SteadyClock::time_point* next_due) {
  if (reset_phase) {
    *next_due = now + period;
  } else if (*next_due <= now) {
    // Advance to the next future phase boundary without bursting catch-up ticks.
    const auto overdue = now - *next_due;
    const auto missed = overdue / period + 1;
    *next_due += period * missed;
  }
  const auto wait_ns =
      std::chrono::duration_cast<std::chrono::nanoseconds>(*next_due - now)
          .count();
  return std::max<std::int64_t>(1, (wait_ns + 99) / 100);
}

}  // namespace

HighResTickTimer::~HighResTickTimer() {
  Shutdown();
}

bool HighResTickTimer::Arm(unsigned int generation,
                           std::int64_t interval_us,
                           TickCallback callback) {
  const std::int64_t clamped_us = std::max(kMinIntervalUs, interval_us);
  std::lock_guard<std::mutex> lock(mutex_);
  if (shutdown_) {
    return false;
  }
  const bool was_started = started_;
  if (!EnsureStartedLocked()) {
    return false;
  }
  if (armed_ && generation_ == generation && interval_us_ == clamped_us) {
    return true;
  }
  if (generation_ != generation) {
    tick_in_flight_.store(false, std::memory_order_release);
  }
  generation_ = generation;
  interval_us_ = clamped_us;
  tick_callback_ = std::move(callback);
  armed_ = true;
  config_version_ += 1;
  if (was_started) {
    SetEvent(wake_event_.Get());
  }
  return true;
}

void HighResTickTimer::Disarm() {
  std::lock_guard<std::mutex> lock(mutex_);
  if (!armed_) {
    return;
  }
  armed_ = false;
  config_version_ += 1;
  if (timer_handle_.IsValid()) {
    CancelWaitableTimer(timer_handle_.Get());
  }
  if (wake_event_.IsValid()) {
    SetEvent(wake_event_.Get());
  }
  tick_in_flight_.store(false, std::memory_order_release);
}

void HighResTickTimer::AcknowledgeTickDispatched() {
  tick_in_flight_.store(false, std::memory_order_release);
}

bool HighResTickTimer::Shutdown() {
  HANDLE thread_to_join = nullptr;
  {
    std::lock_guard<std::mutex> lock(mutex_);
    if (worker_thread_.IsValid() &&
        worker_thread_id_ == GetCurrentThreadId()) {
      return false;
    }
    shutdown_ = true;
    armed_ = false;
    config_version_ += 1;
    if (timer_handle_.IsValid()) {
      CancelWaitableTimer(timer_handle_.Get());
    }
    if (wake_event_.IsValid()) {
      SetEvent(wake_event_.Get());
    }
    thread_to_join = worker_thread_.Get();
  }
  if (thread_to_join != nullptr) {
    WaitForSingleObject(thread_to_join, INFINITE);
  }
  {
    std::lock_guard<std::mutex> lock(mutex_);
    worker_thread_.Reset();
    worker_thread_id_ = 0;
    timer_handle_.Reset();
    wake_event_.Reset();
    tick_callback_ = TickCallback();
    started_ = false;
  }
  tick_in_flight_.store(false, std::memory_order_release);
  return true;
}

bool HighResTickTimer::IsStarted() const {
  std::lock_guard<std::mutex> lock(mutex_);
  return started_;
}

bool HighResTickTimer::EnsureStartedLocked() {
  if (started_) {
    return true;
  }
  ScopedKernelHandle wake_event(CreateEventW(nullptr, FALSE, FALSE, nullptr));
  if (!wake_event.IsValid()) {
    return false;
  }
  ScopedKernelHandle timer(CreateWaitableTimerExW(
      nullptr, nullptr, CREATE_WAITABLE_TIMER_HIGH_RESOLUTION,
      TIMER_ALL_ACCESS));
  if (!timer.IsValid()) {
    timer.Reset(CreateWaitableTimerW(nullptr, FALSE, nullptr));
  }
  if (!timer.IsValid()) {
    return false;
  }
  wake_event_ = std::move(wake_event);
  timer_handle_ = std::move(timer);
  unsigned thread_id = 0;
  const std::uintptr_t thread_handle = _beginthreadex(
      nullptr, 0, &HighResTickTimer::WorkerThreadMain, this, 0, &thread_id);
  if (thread_handle == 0) {
    timer_handle_.Reset();
    wake_event_.Reset();
    return false;
  }
  worker_thread_.Reset(reinterpret_cast<HANDLE>(thread_handle));
  worker_thread_id_ = thread_id;
  started_ = true;
  return true;
}

unsigned __stdcall HighResTickTimer::WorkerThreadMain(void* context) {
  auto* timer = static_cast<HighResTickTimer*>(context);
  try {
    timer->RunLoop();
  } catch (...) {
    // _beginthreadex is a C ABI boundary; never let exceptions escape.
  }
  return 0;
}

void HighResTickTimer::RunLoop() {
  SteadyClock::time_point next_due{};
  std::uint64_t applied_version = 0;

  for (;;) {
    bool armed = false;
    std::int64_t interval_us = 0;
    std::uint64_t version = 0;
    HANDLE wake_handle = nullptr;
    HANDLE timer_handle = nullptr;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (shutdown_) {
        return;
      }
      armed = armed_;
      interval_us = interval_us_;
      version = config_version_;
      wake_handle = wake_event_.Get();
      timer_handle = timer_handle_.Get();
    }

    if (!armed) {
      applied_version = version;
      WaitForSingleObject(wake_handle, INFINITE);
      continue;
    }

    const auto period = std::chrono::microseconds(interval_us);
    const bool reset_phase = applied_version != version;
    applied_version = version;
    const std::int64_t wait_100ns = AdvancePhaseAnchoredWait100ns(
        SteadyClock::now(), period, reset_phase, &next_due);
    if (!ProgramRelativeWaitableTimer(timer_handle, wait_100ns)) {
      WaitForSingleObject(
          wake_handle,
          static_cast<DWORD>(std::max<std::int64_t>(1, interval_us / 1000)));
      continue;
    }

    HANDLE handles[2] = {wake_handle, timer_handle};
    const DWORD wait_result =
        WaitForMultipleObjects(2, handles, FALSE, INFINITE);
    if (wait_result == WAIT_OBJECT_0) {
      CancelWaitableTimer(timer_handle);
      continue;
    }
    if (wait_result != WAIT_OBJECT_0 + 1) {
      return;
    }

    TickCallback callback;
    unsigned int generation = 0;
    {
      std::lock_guard<std::mutex> lock(mutex_);
      if (shutdown_ || !armed_ || config_version_ != version) {
        continue;
      }
      callback = tick_callback_;
      generation = generation_;
    }

    next_due += period;
    if (callback &&
        !tick_in_flight_.exchange(true, std::memory_order_acq_rel)) {
      if (!callback(generation)) {
        tick_in_flight_.store(false, std::memory_order_release);
      }
    }
  }
}

}  // namespace nexus_web_helper
