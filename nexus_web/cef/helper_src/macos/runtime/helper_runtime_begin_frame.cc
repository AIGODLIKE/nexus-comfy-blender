#include "runtime/helper_runtime.h"

#include <algorithm>
#include <cmath>
#include <cstdint>

#include "include/base/cef_callback.h"
#include "include/cef_app.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"
#include "surface/cef_surface_client.h"

namespace {

std::chrono::nanoseconds BeginFrameInterval(int frame_rate) {
  const int clamped_rate = std::clamp(frame_rate, 30, 144);
  return std::chrono::nanoseconds(
      static_cast<std::int64_t>(std::llround(1000000000.0 / clamped_rate)));
}

std::int64_t DelayMilliseconds(
    std::chrono::steady_clock::time_point deadline,
    std::chrono::steady_clock::time_point now) {
  if (deadline <= now) {
    return 0;
  }
  const double delay_ms =
      std::chrono::duration<double, std::milli>(deadline - now).count();
  return std::max<std::int64_t>(
      1, static_cast<std::int64_t>(std::ceil(delay_ms)));
}

}  // namespace

void HelperRuntime::NotifySurfaceFramePublished(const std::string& surface_id,
                                                std::uint32_t frame_sequence) {
  CEF_REQUIRE_UI_THREAD();

  AppendWebUIEvent(surface_id, "frame_ready", std::to_string(frame_sequence),
                   std::string());
}

void HelperRuntime::StartExternalBeginFrameDriver(
    const std::string& surface_id) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end() || !found->second.browser ||
      found->second.close_requested) {
    return;
  }
  BrowserSlot& slot = found->second;
  const auto now = std::chrono::steady_clock::now();
  if (slot.external_begin_frame_next_deadline.time_since_epoch().count() == 0 ||
      slot.external_begin_frame_next_deadline < now) {
    slot.external_begin_frame_next_deadline = now;
  }
  ScheduleExternalBeginFrameTick(surface_id, slot, now);
}

void HelperRuntime::UpdateExternalBeginFrameRate(
    const std::string& surface_id,
    int cef_target_fps) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end()) {
    return;
  }
  BrowserSlot& slot = found->second;
  StopExternalBeginFrameDriver(slot);
  slot.launch.cef_target_fps = cef_target_fps;
  StartExternalBeginFrameDriver(surface_id);
}

void HelperRuntime::ScheduleExternalBeginFrameTick(
    const std::string& surface_id,
    BrowserSlot& slot,
    std::chrono::steady_clock::time_point now) {
  if (slot.external_begin_frame_task_scheduled || slot.close_requested ||
      !slot.browser) {
    return;
  }

  if (!slot.external_begin_frame_use_fallback) {
    if (!slot.external_begin_frame_display_link) {
      slot.external_begin_frame_display_link =
          std::make_unique<MacOSDisplayLink>();
    }
    if (slot.external_begin_frame_display_link->running()) {
      return;
    }
    const std::uint64_t generation = slot.external_begin_frame_generation;
    if (slot.external_begin_frame_display_link->Start(
            slot.external_begin_frame_display_id,
            [self = CefRefPtr<HelperRuntime>(this), surface_id,
             generation]() -> bool {
              return self->PostExternalBeginFrameDisplayTick(surface_id,
                                                             generation);
            })) {
      return;
    }
    slot.external_begin_frame_display_link.reset();
    slot.external_begin_frame_use_fallback = true;
  }

  // Keep windowless rendering functional in headless or unusual display
  // states where CoreVideo cannot provide a display link.
  slot.external_begin_frame_task_scheduled = true;
  const std::uint64_t generation = slot.external_begin_frame_generation;
  const std::int64_t delay_ms = DelayMilliseconds(
      slot.external_begin_frame_next_deadline, now);
  const bool posted = CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::RunExternalBeginFrameTick,
                     CefRefPtr<HelperRuntime>(this), surface_id, generation),
      delay_ms);
  if (!posted) {
    slot.external_begin_frame_task_scheduled = false;
  }
}

bool HelperRuntime::PostExternalBeginFrameDisplayTick(
    const std::string& surface_id,
    std::uint64_t generation) {
  return CefPostTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::RunExternalBeginFrameTick,
                     CefRefPtr<HelperRuntime>(this), surface_id, generation));
}

void HelperRuntime::RunExternalBeginFrameTick(
    const std::string& surface_id,
    std::uint64_t generation) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end() ||
      found->second.external_begin_frame_generation != generation) {
    return;
  }
  BrowserSlot& slot = found->second;
  const bool display_link_tick =
      slot.external_begin_frame_display_link &&
      slot.external_begin_frame_display_link->running();
  if (display_link_tick) {
    slot.external_begin_frame_display_link->AcknowledgeTick();
  }
  slot.external_begin_frame_task_scheduled = false;

  const auto now = std::chrono::steady_clock::now();
  if (quitting_ || slot.close_requested || !slot.browser) {
    StopExternalBeginFrameDriver(slot);
    return;
  }

  const auto interval = BeginFrameInterval(slot.launch.cef_target_fps);
  // CVDisplayLink follows the physical display; enforce the surface target
  // rate here so high-refresh displays do not overdrive Chromium.
  if (now < slot.external_begin_frame_next_deadline) {
    if (!display_link_tick) {
      ScheduleExternalBeginFrameTick(surface_id, slot, now);
    }
    return;
  }

  CefRefPtr<CefBrowserHost> host = slot.browser->GetHost();
  if (!host) {
    StopExternalBeginFrameDriver(slot);
    return;
  }
  int pointer_x_dip = 0;
  int pointer_y_dip = 0;
  if (slot.parent_view && slot.handler && slot.applied_geometry_sequence != 0) {
    CefRect viewport;
    slot.handler->GetRenderHandler()->GetViewRect(slot.browser, viewport);
    if (slot.parent_view->CurrentPointerLocation(viewport.width, viewport.height,
                                                 &pointer_x_dip, &pointer_y_dip)) {
      slot.handler->DispatchDisplaySynchronizedPointerMove(pointer_x_dip, pointer_y_dip);
    }
  }
  host->SendExternalBeginFrame();

  do {
    slot.external_begin_frame_next_deadline += interval;
  } while (slot.external_begin_frame_next_deadline <= now);
  if (!display_link_tick) {
    ScheduleExternalBeginFrameTick(surface_id, slot, now);
  }
}

void HelperRuntime::StopExternalBeginFrameDriver(BrowserSlot& slot) {
  if (slot.external_begin_frame_display_link) {
    slot.external_begin_frame_display_link->Stop();
    slot.external_begin_frame_display_link.reset();
  }
  slot.external_begin_frame_generation =
      ++next_external_begin_frame_generation_;
  slot.external_begin_frame_task_scheduled = false;
  slot.external_begin_frame_use_fallback = false;
  slot.external_begin_frame_next_deadline = {};
}
