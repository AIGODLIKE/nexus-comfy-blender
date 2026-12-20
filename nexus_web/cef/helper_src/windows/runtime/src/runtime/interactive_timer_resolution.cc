#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/interactive_timer_resolution.h"

#include <windows.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <mmsystem.h>
#include <utility>

#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

constexpr int kInteractiveTimerResolutionMs = 1;

double MonotonicNowMs() {
  return std::chrono::duration<double, std::milli>(
             std::chrono::steady_clock::now().time_since_epoch())
      .count();
}

}  // namespace

InteractiveTimerResolution::InteractiveTimerResolution(
    IsFinished is_finished,
    PostDelayedRelease post_delayed_release)
    : is_finished_(std::move(is_finished)),
      post_delayed_release_(std::move(post_delayed_release)) {}

bool InteractiveTimerResolution::Update(const std::string& surface,
                                        const std::string& key,
                                        LatencyPhase phase) {
  CEF_REQUIRE_UI_THREAD();
  if (stopped_ || is_finished_()) return false;
  const bool accepted = demands_.Update(surface, key, phase, MonotonicNowMs());
  Reconcile();
  return accepted;
}

void InteractiveTimerResolution::ForgetSurface(const std::string& surface) {
  demands_.ForgetOwner(surface);
  ReleasePointer(surface);
}

void InteractiveTimerResolution::RenewPointer(const std::string& surface) {
  if (stopped_ || is_finished_()) return;
  pointer_owner_ = surface;
  pointer_deadline_ms_ = MonotonicNowMs() + 1000;
  Reconcile();
}

void InteractiveTimerResolution::ReleasePointer(const std::string& surface) {
  if (pointer_owner_ == surface) {
    pointer_owner_.clear();
    pointer_deadline_ms_ = 0;
  }
  Reconcile();
}

void InteractiveTimerResolution::MaybeRelease(unsigned int generation) {
  CEF_REQUIRE_UI_THREAD();
  if (generation != generation_ || stopped_) return;
  release_scheduled_ = false;
  Reconcile();
}

void InteractiveTimerResolution::Release() {
  if (!active_) return;
  timeEndPeriod(kInteractiveTimerResolutionMs);
  active_ = false;
  ++end_count_;
}

void InteractiveTimerResolution::Stop() {
  stopped_ = true;
  ++generation_;
  release_scheduled_ = false;
  demands_.Clear();
  pointer_owner_.clear();
  pointer_deadline_ms_ = 0;
  Release();
}

void InteractiveTimerResolution::Reconcile() {
  const double now = MonotonicNowMs();
  demands_.Expire(now);
  if (pointer_deadline_ms_ <= now) {
    pointer_owner_.clear();
    pointer_deadline_ms_ = 0;
  }
  const bool input = (GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0 ||
                     (GetAsyncKeyState(VK_RBUTTON) & 0x8000) != 0 ||
                     (GetAsyncKeyState(VK_MBUTTON) & 0x8000) != 0;
  const bool wanted = !stopped_ && !is_finished_() && input &&
      (demands_.WantsPrecision(now) || pointer_deadline_ms_ > now);
  if (!wanted) Release();
  else if (!active_ && timeBeginPeriod(kInteractiveTimerResolutionMs) == TIMERR_NOERROR) {
    active_ = true;
    ++begin_count_;
  }
  if (stopped_ || is_finished_() ||
      (demands_.size() == 0 && pointer_owner_.empty())) return;
  int delay = std::min(1000, demands_.NextDelay(now));
  if (pointer_deadline_ms_ > now)
    delay = std::min(delay, static_cast<int>(std::ceil(pointer_deadline_ms_ - now)));
  // Recheck actual input while precision is held, even without another message.
  if (active_) delay = std::min(delay, 50);
  // Keep exactly one pending release task across operation and owner changes.
  if (release_scheduled_) return;
  release_scheduled_ = true;
  post_delayed_release_(generation_, std::max(1, delay));
}

}  // namespace nexus_web_helper
