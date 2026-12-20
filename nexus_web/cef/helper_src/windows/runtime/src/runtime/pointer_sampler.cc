#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/pointer_sampler.h"

#include <windows.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <utility>

#include "common/contract/control_protocol.h"
#include "common/surface/cef_input.h"
#include "include/cef_browser.h"
#include "include/cef_render_handler.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

int PhysicallyPressedPointerButtons() {
  const bool swapped = GetSystemMetrics(SM_SWAPBUTTON) != 0;
  int physically_held = 0;
  if ((GetAsyncKeyState(swapped ? VK_RBUTTON : VK_LBUTTON) & 0x8000) != 0) {
    physically_held |= kNexusPointerButtonLeft;
  }
  if ((GetAsyncKeyState(swapped ? VK_LBUTTON : VK_RBUTTON) & 0x8000) != 0) {
    physically_held |= kNexusPointerButtonRight;
  }
  if ((GetAsyncKeyState(VK_MBUTTON) & 0x8000) != 0) {
    physically_held |= kNexusPointerButtonMiddle;
  }
  return physically_held;
}

bool PhysicalButtonsStillPressed(int buttons) {
  return (buttons & PhysicallyPressedPointerButtons()) != 0;
}

std::uint32_t BuildCefMoveModifiers(int buttons, int key_modifiers) {
  ControlCommand synthetic;
  synthetic.kind = ControlKind::kPointerMove;
  synthetic.buttons = buttons;
  synthetic.modifiers = key_modifiers;
  return static_cast<std::uint32_t>(CefEventModifiersForCommand(synthetic));
}

}  // namespace

PointerSampler::PointerSampler(InteractiveTimerResolution& timer_resolution,
                               IsFinished is_finished,
                               ArmTickTimer arm_tick_timer,
                               DisarmTickTimer disarm_tick_timer)
    : timer_resolution_(timer_resolution),
      is_finished_(std::move(is_finished)),
      arm_tick_timer_(std::move(arm_tick_timer)),
      disarm_tick_timer_(std::move(disarm_tick_timer)) {}

std::int64_t PointerSampler::SampleIntervalUsForRate(int frame_rate) {
  const int normalized_rate = std::clamp(frame_rate, 30, 144);
  return std::max<std::int64_t>(
      1000,
      static_cast<std::int64_t>(
          std::llround(1000000.0 / (normalized_rate * 2.0))));
}

bool PointerSampler::DeferMove(const ControlCommand& command,
                               bool has_screen_geometry) {
  CEF_REQUIRE_UI_THREAD();
  if (command.kind != ControlKind::kPointerMove || !active_ ||
      surface_id_ != command.surface_id || !has_screen_geometry) {
    return false;
  }
  buttons_ = command.buttons;
  key_modifiers_ = command.modifiers;
  if (buttons_ == 0) {
    DispatchMove(command.x, command.y);
    Stop();
    return true;
  }
  pending_host_x_ = command.x;
  pending_host_y_ = command.y;
  has_pending_host_move_ = true;
  return true;
}

void PointerSampler::FlushBeforeCommand(const ControlCommand& command) {
  CEF_REQUIRE_UI_THREAD();
  if (!active_) {
    if (command.kind == ControlKind::kPointerUp &&
        command.has_pointer_position &&
        release_flush_surface_id_ == command.surface_id) {
      FlushReleaseMove(command.x, command.y, command.modifiers);
    }
    ClearReleaseFlush();
    return;
  }
  if (surface_id_ != command.surface_id) {
    return;
  }
  if (command.kind != ControlKind::kPointerLeave &&
      command.has_pointer_position) {
    key_modifiers_ = command.modifiers;
    DispatchMove(command.x, command.y);
    return;
  }
  if (has_pending_host_move_) {
    DispatchMove(pending_host_x_, pending_host_y_);
  }
}

void PointerSampler::Refresh(const std::string& surface_id,
                             CefRefPtr<CefBrowser> browser,
                             const CefMouseEvent& event,
                             int buttons,
                             int key_modifiers,
                             int frame_rate) {
  CEF_REQUIRE_UI_THREAD();
  ClearReleaseFlush();
  if (buttons == 0 || !browser || is_finished_()) {
    StopSurface(surface_id);
    return;
  }
  if (surface_id_ != surface_id) {
    Stop();
  }
  surface_id_ = surface_id;
  browser_ = browser;
  buttons_ = buttons;
  key_modifiers_ = key_modifiers;
  last_x_ = event.x;
  last_y_ = event.y;
  last_modifiers_ = BuildCefMoveModifiers(buttons_, key_modifiers_);
  has_last_move_ = true;
  has_pending_host_move_ = false;
  if (!active_) {
    active_ = true;
    generation_ += 1;
  }
  if (!ArmForCurrentRate(frame_rate)) {
    Stop();
  }
}

void PointerSampler::Stop() {
  ClearReleaseFlush();
  ResetActiveCapture();
}

void PointerSampler::StopSurface(const std::string& surface_id) {
  if (surface_id_ == surface_id) {
    Stop();
  }
  if (release_flush_surface_id_ == surface_id) {
    ClearReleaseFlush();
  }
}

void PointerSampler::Run(unsigned int generation,
                         const ReadPosition& read_position) {
  CEF_REQUIRE_UI_THREAD();
  if (!active_ || is_finished_() || generation != generation_) {
    return;
  }
  CefRefPtr<CefBrowser> browser = browser_;
  CefRefPtr<CefBrowserHost> host = browser ? browser->GetHost() : nullptr;
  if (!host) {
    Stop();
    return;
  }
  if (!PhysicalButtonsStillPressed(buttons_)) {
    StopForPhysicalRelease();
    return;
  }
  timer_resolution_.RenewPointer(surface_id_);
  CefMouseEvent event;
  int target_frame_rate = frame_rate_;
  const SamplePositionStatus status =
      read_position(surface_id_, event, target_frame_rate);
  if (status == SamplePositionStatus::kStop) {
    Stop();
    return;
  }
  if (status == SamplePositionStatus::kSkipTick) {
    return;
  }
  const int normalized_rate = std::clamp(target_frame_rate, 30, 144);
  if (normalized_rate != frame_rate_ && !ArmForCurrentRate(normalized_rate)) {
    Stop();
    return;
  }
  DispatchMove(event.x, event.y);
}

bool PointerSampler::DispatchMove(int x, int y) {
  CEF_REQUIRE_UI_THREAD();
  CefRefPtr<CefBrowser> browser = browser_;
  CefRefPtr<CefBrowserHost> host = browser ? browser->GetHost() : nullptr;
  if (!host) {
    return false;
  }
  const std::uint32_t cef_modifiers =
      BuildCefMoveModifiers(buttons_, key_modifiers_);
  if (has_last_move_ && x == last_x_ && y == last_y_ &&
      cef_modifiers == last_modifiers_) {
    has_pending_host_move_ = false;
    return false;
  }
  CefMouseEvent event;
  event.x = x;
  event.y = y;
  event.modifiers = cef_modifiers;
  host->SendMouseMoveEvent(event, false);
  has_pending_host_move_ = false;
  has_last_move_ = true;
  last_x_ = x;
  last_y_ = y;
  last_modifiers_ = cef_modifiers;
  return true;
}

bool PointerSampler::ArmForCurrentRate(int frame_rate) {
  if (!active_ || is_finished_()) {
    return false;
  }
  frame_rate_ = std::clamp(frame_rate, 30, 144);
  sample_interval_us_ = SampleIntervalUsForRate(frame_rate_);
  timer_resolution_.RenewPointer(surface_id_);
  return arm_tick_timer_(generation_, sample_interval_us_);
}

void PointerSampler::FlushReleaseMove(int x, int y, int key_modifiers) {
  CEF_REQUIRE_UI_THREAD();
  CefRefPtr<CefBrowser> browser = release_flush_browser_;
  CefRefPtr<CefBrowserHost> host = browser ? browser->GetHost() : nullptr;
  if (!host || release_flush_buttons_ == 0) {
    return;
  }
  const std::uint32_t cef_modifiers =
      BuildCefMoveModifiers(release_flush_buttons_, key_modifiers);
  if (release_flush_has_last_move_ && x == release_flush_last_x_ &&
      y == release_flush_last_y_ &&
      cef_modifiers == release_flush_last_modifiers_) {
    return;
  }
  CefMouseEvent event;
  event.x = x;
  event.y = y;
  event.modifiers = cef_modifiers;
  host->SendMouseMoveEvent(event, false);
}

void PointerSampler::ResetActiveCapture() {
  if (!active_ && !browser_) {
    return;
  }
  disarm_tick_timer_();
  timer_resolution_.ReleasePointer(surface_id_);
  surface_id_.clear();
  browser_ = nullptr;
  buttons_ = 0;
  key_modifiers_ = 0;
  last_modifiers_ = 0;
  active_ = false;
  has_last_move_ = false;
  has_pending_host_move_ = false;
  generation_ += 1;
}

void PointerSampler::StopForPhysicalRelease() {
  if (!active_ || !browser_) {
    Stop();
    return;
  }
  release_flush_surface_id_ = surface_id_;
  release_flush_browser_ = browser_;
  release_flush_buttons_ = buttons_;
  release_flush_last_x_ = last_x_;
  release_flush_last_y_ = last_y_;
  release_flush_last_modifiers_ = last_modifiers_;
  release_flush_has_last_move_ = has_last_move_;
  ResetActiveCapture();
}

void PointerSampler::ClearReleaseFlush() {
  release_flush_surface_id_.clear();
  release_flush_browser_ = nullptr;
  release_flush_buttons_ = 0;
  release_flush_last_x_ = 0;
  release_flush_last_y_ = 0;
  release_flush_last_modifiers_ = 0;
  release_flush_has_last_move_ = false;
}

}  // namespace nexus_web_helper
