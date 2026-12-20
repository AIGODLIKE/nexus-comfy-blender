#include "runtime/helper_runtime.h"
#include "common/runtime/resource_manifest.h"
#include "common/surface/framework_local_url.h"

#include <chrono>
#include <memory>
#include <thread>
#include <utility>

#include "include/cef_app.h"
#include "include/cef_browser.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"
#include "common/contract/control_protocol.h"
#include "surface/cef_surface_client.h"

namespace {

// FIFO readability drives the low-latency path. This relaxed tick remains the
// safety net for a failed watcher and also carries host-lease checks.
constexpr int kControlFallbackTickDelayMs = 50;
constexpr int kControlWakeWaitMs = 100;
constexpr int kControlWakePendingSleepMs = 1;

bool ShouldWriteControlAck(ControlKind kind) {
  // Persist ACKs only for low-frequency lifecycle work and the auto-reload
  // handshake. Ordinary browser controls and hot-path input stay fire-and-forget.
  return kind == ControlKind::kPreparePreload || kind == ControlKind::kCreateSurface ||
         kind == ControlKind::kCloseSurface ||
         kind == ControlKind::kStatus ||
         kind == ControlKind::kResetSurfaces ||
         kind == ControlKind::kQuit ||
         kind == ControlKind::kSurfaceFrameRate ||
         kind == ControlKind::kSurfaceGeometry ||
         kind == ControlKind::kResizeSurface ||
         kind == ControlKind::kBrowserReloadIgnoreCache;
}

}  // namespace

void HelperRuntime::StartControlWakeThread() {
  CEF_REQUIRE_UI_THREAD();

  if (control_wake_thread_.joinable() || !control_server_.EnsureOpen()) {
    return;
  }
  control_wake_stop_.store(false, std::memory_order_release);
  control_wake_pending_.store(false, std::memory_order_release);
  control_wake_self_ref_ = this;
  control_wake_thread_ = std::thread(&HelperRuntime::ControlWakeLoop, this);
}

void HelperRuntime::StopControlWakeThread() {
  control_wake_stop_.store(true, std::memory_order_release);
  if (control_wake_thread_.joinable() &&
      control_wake_thread_.get_id() == std::this_thread::get_id()) {
    CefPostTask(
        TID_UI,
        base::BindOnce(&HelperRuntime::StopControlWakeThread,
                       CefRefPtr<HelperRuntime>(this)));
    return;
  }
  if (control_wake_thread_.joinable()) {
    control_wake_thread_.join();
  }
  control_wake_pending_.store(false, std::memory_order_release);
  CefRefPtr<HelperRuntime> self_ref;
  self_ref.swap(control_wake_self_ref_);
}

void HelperRuntime::ControlWakeLoop() {
  while (!control_wake_stop_.load(std::memory_order_acquire)) {
    if (control_wake_pending_.load(std::memory_order_acquire)) {
      std::this_thread::sleep_for(
          std::chrono::milliseconds(kControlWakePendingSleepMs));
      continue;
    }
    if (!control_server_.WaitForInput(kControlWakeWaitMs)) {
      continue;
    }
    bool expected = false;
    if (!control_wake_pending_.compare_exchange_strong(
            expected, true, std::memory_order_acq_rel)) {
      continue;
    }
    const bool posted = CefPostTask(
        TID_UI,
        base::BindOnce(&HelperRuntime::ControlWakeOnUI,
                       CefRefPtr<HelperRuntime>(this)));
    if (!posted) {
      control_wake_pending_.store(false, std::memory_order_release);
    }
  }
}

void HelperRuntime::ControlWakeOnUI() {
  CEF_REQUIRE_UI_THREAD();

  if (!quitting_) {
    PollControlFifo();
  }
  control_wake_pending_.store(false, std::memory_order_release);
}

void HelperRuntime::ScheduleControlTick() {
  if (quitting_) {
    return;
  }
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::ControlTick,
                     CefRefPtr<HelperRuntime>(this)),
      kControlFallbackTickDelayMs);
}

void HelperRuntime::ControlTick() {
  CEF_REQUIRE_UI_THREAD();

  if (quitting_) {
    return;
  }
  if (HostLeaseExpired()) {
    RequestQuit(0, "host_lease_expired");
    return;
  }
  PollPageCommunication();
  FlushPendingWebUIEvents();
  PollControlFifo();
  ScheduleControlTick();
}

void HelperRuntime::CloseControlFifo() {
  StopControlWakeThread();
  control_server_.Close();
}

void HelperRuntime::PollControlFifo() {
  ControlServer::PollResult poll_result = control_server_.PollLines();
  if (poll_result.failed) {
    RequestQuit(0, "control_input_incomplete_or_overflow");
    return;
  }
  std::unique_ptr<ControlCommand> pending_move;
  auto flush_pending_move = [this, &pending_move]() {
    if (!pending_move) {
      return;
    }
    HandleControlCommandInSequence(*pending_move);
    pending_move.reset();
  };
  for (const std::string& line : poll_result.lines) {
    ControlCommand command;
    if (!ParseControlCommandLine(line, &command)) {
      continue;
    }
    const unsigned int newest_sequence =
        pending_move ? pending_move->sequence : last_control_sequence_;
    if (command.sequence <= newest_sequence) {
      continue;
    }
    if (command.kind == ControlKind::kPointerMove) {
      if (pending_move && pending_move->target != command.target) {
        flush_pending_move();
      }
      pending_move = std::make_unique<ControlCommand>(std::move(command));
      continue;
    }
    flush_pending_move();
    HandleControlCommandInSequence(command);
    if (quitting_) {
      return;
    }
  }
  flush_pending_move();
  ApplyPendingSurfaceGeometry();
  if (poll_result.needs_reopen && !quitting_) {
    StopControlWakeThread();
    control_server_.Close();
    StartControlWakeThread();
  }
}

bool HelperRuntime::HandleControlCommandInSequence(
    const ControlCommand& command) {
  if (command.sequence <= last_control_sequence_) {
    return false;
  }
  last_control_sequence_ = command.sequence;
  if (command.kind == ControlKind::kUpstreamConsumed) {
    if (command.fault_epoch == config_.upstream_epoch) {
      PollPageCommunication();
      for (const auto& receipt : command.upstream_receipts) {
        const auto page = upstream().Consume(receipt.first, receipt.second >= 2);
        if (receipt.second >= 2) page_downstreams_->FeedbackConsumed(receipt.first);
        const auto current = PageIdentity(page.surface);
        if ((receipt.second & 1) && page.Matches(current.creation_sequence, current.page_generation, current.token))
          FailPage(page.surface, current.token, "webui_host_upstream_rejected");
      }
      page_upstreams_->Schedule();
    }
    return true;
  }
  if (command.kind == ControlKind::kAckPageFault) {
    event_sink_.page_faults().Acknowledge(command.fault_epoch, command.target,
                                       command.fault_document_id, command.fault_sequence);
    return true;
  }
  if (command.kind == ControlKind::kPreparePreload) {
    const bool ok = preload_resources_.Prepare(command.payload, config_.upstream_epoch,
                                              nexus_web_resource_scheme::Sha256Hex) &&
          browser_state_store_.PublishLocalPageMime(preload_resources_.resources()->local_page_mime);
    AppendControlAck(command.sequence, "-", command.raw_kind, ok ? "ok" : "failed",
                     ok ? "preload prepared" : "invalid or conflicting preload resources");
    return ok;
  }
  return HandleControlCommand(command);
}

bool HelperRuntime::HandleControlCommand(const ControlCommand& command) {
  if (command.kind == ControlKind::kCreateSurface) {
    if (nexus_web_helper::IsFrameworkLocalUrl(command.url) &&
        !preload_resources_.Matches(command.preload_fingerprint)) {
      AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                       "failed", "preload resources not prepared");
      return false;
    }
    if (command.target != "-") {
      AppendControlAck(command.sequence, command.target, command.raw_kind,
                       "failed", "create_surface must target helper");
      return false;
    }
    ProbeSurfaceLaunch launch;
    launch.surface_id = command.surface_id;
    launch.url = command.url;
    launch.frame_channel = command.frame_channel;
    launch.browser_state_key = command.browser_state_key;
    launch.resource_root_path = command.resource_root_path;
    launch.width = command.width;
    launch.height = command.height;
    launch.scale_factor = command.scale_factor;
    launch.cef_target_fps = command.cef_target_fps;
    launch.transparent = command.transparent;
    return CreateSurface(launch, command.sequence);
  }
  if (command.kind == ControlKind::kCloseSurface) {
    return CloseSurface(command.surface_id, command.sequence,
                        "control_close_surface");
  }
  if (command.kind == ControlKind::kStatus) {
    AppendControlAck(command.sequence, "-", command.raw_kind, "ok",
                     StatusJson());
    return true;
  }
  if (command.kind == ControlKind::kResetSurfaces) {
    return ResetSurfaces(command.sequence);
  }
  if (command.kind == ControlKind::kQuit) {
    RequestQuit(command.sequence, "control_quit");
    return true;
  }
  if (command.kind == ControlKind::kSurfaceGeometry) {
    const bool queued = QueueSurfaceGeometry(command);
    if (!queued) {
      AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                       "failed", "surface geometry update failed");
    }
    return queued;
  }
  if (command.kind == ControlKind::kSurfaceFrameRate) {
    auto found = surfaces_.find(command.surface_id);
    if (found == surfaces_.end() || !found->second.browser ||
        command.cef_target_fps < 30 || command.cef_target_fps > 144) {
      AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                       "failed", "surface frame rate update failed");
      return false;
    }
    if (found->second.launch.cef_target_fps != command.cef_target_fps) {
      found->second.browser->GetHost()->SetWindowlessFrameRate(
          command.cef_target_fps);
      UpdateExternalBeginFrameRate(command.surface_id,
                                   command.cef_target_fps);
    }
    AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                     "ok", "surface frame rate updated");
    return true;
  }

  auto found = surfaces_.find(command.surface_id);
  if (found == surfaces_.end() || !found->second.handler) {
    if (ShouldWriteControlAck(command.kind)) {
      AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                       "failed", "surface not found");
    }
    return false;
  }
  const bool handled = found->second.handler->HandleControlCommand(command);
  if (ShouldWriteControlAck(command.kind)) {
    AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                     handled ? "ok" : "failed",
                     handled ? "handled" : "handler rejected command");
  }
  return handled;
}
