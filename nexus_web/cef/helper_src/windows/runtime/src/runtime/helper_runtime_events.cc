#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/helper_runtime.h"

#include <windows.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "frame/frame_handoff_sink.h"
#include "include/cef_app.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "runtime/diagnostics_report.h"
#include "win/file_io.h"
#include "win/hmac.h"

namespace {

constexpr std::size_t kMaxPublishDurationSamples = 2048;

double Percentile(std::vector<double> values, double percentile) {
  if (values.empty()) {
    return -1.0;
  }
  std::sort(values.begin(), values.end());
  const double rank =
      std::ceil((percentile / 100.0) * static_cast<double>(values.size())) -
      1.0;
  const auto index = static_cast<std::size_t>(
      std::max(0.0, std::min(rank, static_cast<double>(values.size() - 1))));
  return values[index];
}

}  // namespace

bool HelperRuntime::ShouldWriteControlAck(ControlKind kind) const {
  // Persist ACKs only for low-frequency lifecycle work and the auto-reload
  // handshake. Ordinary browser controls and hot-path input stay fire-and-forget.
  return kind == ControlKind::kPreparePreload || kind == ControlKind::kCreateSurface ||
         kind == ControlKind::kResizeSurface ||
         kind == ControlKind::kSurfaceFrameRate ||
         kind == ControlKind::kSurfaceGeometry ||
         kind == ControlKind::kCloseSurface || kind == ControlKind::kStatus ||
         kind == ControlKind::kResetSurfaces || kind == ControlKind::kQuit ||
         kind == ControlKind::kBrowserReloadIgnoreCache;
}

void HelperRuntime::WriteControlAck(const ControlCommand& command,
                                    const std::string& code,
                                    const std::string& message) {
  if (!ShouldWriteControlAck(command.kind)) {
    return;
  }
  AppendControlAck(command.sequence, command.target, command.raw_kind, code,
                   message);
}

void HelperRuntime::AppendControlAck(unsigned int sequence,
                                     const std::string& target,
                                     const std::string& kind,
                                     const std::string& code,
                                     const std::string& message) {
  if (sequence == 0 || options_.control_ack_file.empty()) {
    return;
  }
  std::ostringstream line;
  const std::string safe_target = target.empty() ? "-" : target;
  // Empty messages ride the wire as "-" (the v2 empty-field sentinel); base64
  // of "" would vanish as a trailing field and break round-trip parsing.
  const std::string encoded = message.empty() ? "-" : EncodeBase64String(message);
  line << "v2_ack " << sequence << " " << safe_target << " "
       << kind << " " << code << " " << encoded
       << "\n";
  AppendTextFile(options_.control_ack_file, line.str());
}

bool HelperRuntime::AppendWebUIEvent(const std::string& surface_id,
                                     const std::string& kind,
                                     const std::string& encoded_payload) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface && surface->close_requested) return false;
  const bool accepted = webui_event_outbox_.AppendWebUIEvent(surface_id, kind,
                                                           encoded_payload);
  if (!accepted && surface) ForceCloseSurfaceBrowser(surface->browser, "webui_upstream_rejected");
  return accepted;
}

void HelperRuntime::UpdateResourceIdentity(const std::string& surface_id,
                                           const std::string& session_id,
                                           const std::string& document_id) {
  resource_identities_.UpdateSurfaceDocument(surface_id, session_id,
                                             document_id);
}

bool HelperRuntime::ResolveBrowserIdentity(
    CefRefPtr<CefBrowser> browser,
    ResourceSurfaceIdentity* identity) {
  return resource_identities_.ResolveBrowser(browser, identity);
}

bool HelperRuntime::ResolveResourceRequest(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    ResourceSurfaceIdentity* identity) {
  return resource_identities_.Resolve(browser, frame, identity);
}

void HelperRuntime::ReportResourceReject(
    const std::string& surface_id,
    const std::string& reason,
    const std::string& token_short_digest) {
  CefPostTask(TID_UI,
              base::BindOnce(&HelperRuntime::ReportResourceRejectOnUI,
                             CefRefPtr<HelperRuntime>(this), surface_id,
                             reason, token_short_digest));
}

void HelperRuntime::ReportResourceRejectOnUI(
    const std::string& surface_id,
    const std::string& reason,
    const std::string& token_short_digest) {
  resource_reject_throttle_.ReportOnUI(surface_id, reason,
                                       token_short_digest);
}

void HelperRuntime::FlushResourceRejectOnUIForGeneration(
    const std::string& surface_id,
    const std::string& reason,
    unsigned int generation) {
  resource_reject_throttle_.FlushOnUI(surface_id, reason, generation);
}

void HelperRuntime::ClearResourceRejectState(const std::string& surface_id) {
  resource_reject_throttle_.ClearSurface(surface_id);
}

void HelperRuntime::FlushPendingWebUIEvents() {
  webui_event_outbox_.Flush();
}

void HelperRuntime::FlushPendingWebUIEventsForGeneration(
    unsigned int generation) {
  webui_event_outbox_.Flush(generation);
}

void HelperRuntime::MaybeReleaseInteractiveTimerResolutionForGeneration(
    unsigned int generation) {
  interactive_timer_resolution_.MaybeRelease(generation);
}

bool HelperRuntime::AppendBrowserStateEvent(SurfaceState* surface) {
  if (surface == nullptr) {
    return false;
  }
  return AppendWebUIEvent(surface->surface_id, "browser_state",
                          surface->browser_state_tracker.EncodedPayload());
}

bool HelperRuntime::AppendPopupRectEvent(SurfaceState* surface, bool visible) {
  if (surface == nullptr) {
    return false;
  }
  if (!visible || !surface->has_popup_rect) {
    return AppendWebUIEvent(surface->surface_id, "popup_rect", "0");
  }
  const CefRect& rect = surface->popup_rect;
  return AppendWebUIEvent(surface->surface_id, "popup_rect",
                          "1," + std::to_string(rect.x) + "," +
                              std::to_string(rect.y) + "," +
                              std::to_string(rect.width) + "," +
                              std::to_string(rect.height));
}

bool HelperRuntime::AppendBridgeEvent(const std::string& surface_id,
                                      const std::string& payload) {
  return webui_event_outbox_.AppendBridgeEvent(surface_id, payload);
}

void HelperRuntime::PublishFrameToHost(SurfaceState* surface,
                                       const FramePublish& frame) {
  if (surface == nullptr || surface->awaiting_resized_view) {
    return;
  }
  // Derive this surface's frame key once and cache it: surface_key =
  // HMAC(frame_master_key, "<surface_id>:<epoch>"). The session epoch makes the
  // key change per slot session, so frames from an earlier session no longer
  // verify; the cache is invalidated when the epoch changes (see
  // PrepareSurfaceState). Both inputs are fixed within a session, so recomputing
  // the HMAC on every accelerated paint is wasted work. The host derives the
  // same key and hands its raw bytes to the native slot.
  if (!surface->frame_key_derived) {
    if (options_.frame_master_key.empty()) {
      // Probe/diagnostic helper with no host keys: legitimately keyless.
      surface->frame_key_derived = true;
    } else {
      std::vector<std::uint8_t> derived = DecodeHexBytes(HmacSha256Hex(
          options_.frame_master_key, surface->surface_id + ":" + surface->frame_epoch));
      // Latch the cache only once derivation succeeds. A transient CNG failure
      // returns an empty key; leaving frame_key_derived false lets the next
      // paint retry instead of bricking the surface with an empty key forever.
      if (!derived.empty()) {
        surface->frame_key = std::move(derived);
        surface->frame_key_derived = true;
      }
    }
  }

  // Bind the ring to the current mapping before publishing. Surface channel
  // replacement releases the old ring while that old mapping is still valid.
  if (!frame_service_.BindSurfaceFrameChannel(
          surface->surface_id, surface->frame_shared_memory,
          surface->frame_shared_mapping.Get())) {
    frame_publish_fail_count_ += 1;
    AppendLog("frame_handoff: frame_channel_binding_mismatch");
    return;
  }
  FrameDescriptor descriptor;
  descriptor.surface_id = surface->surface_id;
  descriptor.shared_memory = surface->frame_shared_memory;
  descriptor.frame = static_cast<std::uint64_t>(surface->accelerated_count);
  descriptor.capture_counter = surface->last_capture_counter;
  descriptor.generation = frame.generation;
  descriptor.ring_slot = frame.ring_slot;
  descriptor.helper_shared_handle = frame.helper_shared_handle;
  descriptor.helper_pid = frame.helper_pid;
  descriptor.helper_session_id = frame.helper_session_id;
  descriptor.helper_creation_time = frame.helper_creation_time;
  descriptor.token_sequence = frame.token_sequence;
  descriptor.host_pid = options_.host_pid;
  descriptor.width = frame.width;
  descriptor.height = frame.height;
  descriptor.format = frame.format;
  descriptor.adapter_luid = frame_service_.diagnostics().adapter_luid;

  const auto publish_started = std::chrono::steady_clock::now();
  const FrameHandoffResult result =
      WriteFrameDescriptor(descriptor, surface->frame_key);
  const auto publish_finished = std::chrono::steady_clock::now();
  const double publish_ms =
      std::chrono::duration<double, std::milli>(publish_finished -
                                               publish_started)
          .count();
  if (!result.log_line.empty()) {
    AppendLog(result.log_line);
  }
  if (result.status == FrameHandoffStatus::kPublished) {
    frame_publish_success_count_ += 1;
    frame_publish_duration_ms_.push_back(publish_ms);
    if (frame_publish_duration_ms_.size() > kMaxPublishDurationSamples) {
      frame_publish_duration_ms_.erase(frame_publish_duration_ms_.begin());
    }
    if (frame_publish_success_count_ == 1) {
      // The full diagnostics report is intentionally written only during
      // orderly shutdown. Publish one live readiness marker so build smoke can
      // prove the accelerated path before it asks the helper to quit.
      AppendTextFile(options_.result_dir + L"\\nexus_web_ui_runtime.log",
                     "frame_handoff: published\n");
    }
    if (frame_publish_success_count_ <= 3) {
      AppendLog("frame_handoff: published");
    }
    AppendWebUIEvent(surface->surface_id, "frame_ready",
                     std::to_string(
                         static_cast<std::uint32_t>(descriptor.frame)));
    return;
  }
  if (result.status == FrameHandoffStatus::kFailed) {
    frame_publish_fail_count_ += 1;
  }
}

void HelperRuntime::AppendLog(const std::string& line) {
  log_ << line << "\n";
}

void HelperRuntime::Finish(const std::string& status, bool ok) {
  if (finished_) {
    return;
  }
  finished_ = true;
  quitting_ = true;
  status_ = status;
  ok_ = ok;
  WriteResults();
  CloseHostWatchdog();
  StopPointerSampler();
  resource_reject_throttle_.Stop();
  webui_event_outbox_.Stop();
  interactive_timer_resolution_.Stop();
  // Tear down the control wakeup wait here, on the UI thread, while this object
  // is still referenced -- the single graceful chokepoint every shutdown path
  // (quit command, timeout, host-lease loss) funnels through. Doing it now means
  // no thread-pool callback can fire against freed state as the object is later
  // released.
  StopControlPipeReader();
  StopControlWakeupWait();
  frame_service_.Shutdown();

  std::vector<CefRefPtr<CefBrowser>> browsers;
  std::vector<std::string> orphan_surface_ids;
  for (auto& item : surfaces_) {
    item.second.close_requested = true;
    if (item.second.browser) {
      browsers.push_back(item.second.browser);
    } else {
      orphan_surface_ids.push_back(item.first);
    }
  }
  for (const std::string& surface_id : orphan_surface_ids) {
    SurfaceState* surface = SurfaceForId(surface_id);
    if (surface != nullptr) {
      CloseSurfaceResources(surface);
      ReleaseSurfaceBrowserState(surface);
      surface->surface_client = nullptr;
      pointer_sampler_.StopSurface(surface_id);
      interactive_timer_resolution_.ForgetSurface(surface_id);
      webui_event_outbox_.ForgetSurface(surface_id);
      surfaces_.erase(surface_id);
    }
  }
  if (browsers.empty()) {
    MaybeQuitMessageLoop();
    return;
  }
  for (const CefRefPtr<CefBrowser>& browser : browsers) {
    if (browser) {
      browser->GetHost()->CloseBrowser(true);
    }
  }
}


void HelperRuntime::WriteResults() {
  DiagnosticsReport report;
  report.result_dir = options_.result_dir;
  report.frame_diagnostics = frame_service_.diagnostics();
  report.status = status_;
  report.ok = ok_;
  for (const auto& item : surfaces_) {
    const SurfaceState& surface = item.second;
    if (surface.width > 0 && surface.height > 0) {
      report.width = surface.width;
      report.height = surface.height;
      report.scale_factor = surface.scale_factor;
    }
  }
  report.load_end_count = load_end_count_;
  report.load_error_count = load_error_count_;
  report.last_http_status = last_http_status_;
  report.paint_count = paint_count_;
  report.accelerated_count = accelerated_count_;
  report.saw_shared_handle = saw_shared_handle_;
  report.copy_success_count = copy_success_count_;
  report.copy_fail_count = copy_fail_count_;
  report.frame_publish_success_count = frame_publish_success_count_;
  report.frame_publish_fail_count = frame_publish_fail_count_;
  report.frame_publish_p50_ms = Percentile(frame_publish_duration_ms_, 50.0);
  report.frame_publish_p95_ms = Percentile(frame_publish_duration_ms_, 95.0);
  report.frame_publish_max_ms =
      frame_publish_duration_ms_.empty()
          ? -1.0
          : *std::max_element(frame_publish_duration_ms_.begin(),
                              frame_publish_duration_ms_.end());
  report.last_cef_format = last_cef_format_;
  report.last_dirty_rect_count = last_dirty_rect_count_;
  report.last_capture_counter = last_capture_counter_;
  report.last_error = last_error_;
  report.log_text = log_.str();
  WriteDiagnosticsReport(report);
}
