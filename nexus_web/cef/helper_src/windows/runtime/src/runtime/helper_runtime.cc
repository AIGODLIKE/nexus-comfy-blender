#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/helper_runtime.h"

#include <windows.h>

#include <cstdint>
#include <iomanip>
#include <sstream>
#include <string>

#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "win/file_io.h"
#include "win/hmac.h"
#include "win/path.h"
#include "win/security.h"

namespace {

// Safety-net cadence for the control reader. The wakeup event drives the
// low-latency path; this periodic poll only has to cover a lost/absent signal
// and the host-lease liveness check. Held at 50ms so that even when a wake is
// missed (e.g. the UI thread is busy under heavy input), worst-case command
// latency stays at the pre-event-channel level instead of regressing.
constexpr int kControlPollFallbackMs = 50;

// Length-checked, branch-uniform comparison so control-mac verification does not
// leak the position of the first differing hex digit through timing.
bool ConstantTimeEquals(const std::string& a, const std::string& b) {
  if (a.size() != b.size()) {
    return false;
  }
  unsigned char diff = 0;
  for (std::size_t index = 0; index < a.size(); ++index) {
    diff = static_cast<unsigned char>(
        diff | (static_cast<unsigned char>(a[index]) ^
                static_cast<unsigned char>(b[index])));
  }
  return diff == 0;
}

}  // namespace

std::string Hex32(std::uint32_t value) {
  std::ostringstream stream;
  stream << "0x" << std::uppercase << std::hex << std::setw(8)
         << std::setfill('0') << value;
  return stream.str();
}

std::string HResultHex(HRESULT value) {
  return Hex32(static_cast<std::uint32_t>(value));
}

HelperRuntime::HelperRuntime(const HelperProcessOptions& options)
    : options_(options),
      local_origin_registry_(
          std::make_shared<nexus_web_resource_scheme::LocalOriginRegistry>()),
      browser_state_store_(CreateBrowserStateStoreConfig(
          options.cef_root_dir, options.resource_cache_dir, this,
          local_origin_registry_)),
      control_reader_(options.control_handle),
      host_lease_(reinterpret_cast<HANDLE>(options.host_watchdog_handle)),
      upstream_sink_(UpstreamEventSinkConfig{
          options.upstream_mapping_handle,
          options.upstream_slot_count,
          options.upstream_payload_capacity,
          options.upstream_epoch,
          [this](const std::string& id) {
            const auto* surface=SurfaceForId(id);
            return surface?nexus_web_helper::RingPageIdentity{id,surface->active_context_token,surface->surface_sequence,surface->initialization.generation()}:nexus_web_helper::RingPageIdentity{};
          },
      }),
      interactive_timer_resolution_(
          [this]() { return finished_; },
          [this](unsigned int generation, int delay_ms) {
            CefPostDelayedTask(
                TID_UI,
                base::BindOnce(
                    &HelperRuntime::
                        MaybeReleaseInteractiveTimerResolutionForGeneration,
                    CefRefPtr<HelperRuntime>(this), generation),
                delay_ms);
          }),
      webui_event_outbox_(
          upstream_sink_,
          [this]() { return finished_; },
          [this](unsigned int generation, int delay_ms) {
            CefPostDelayedTask(
                TID_UI,
                base::BindOnce(
                    &HelperRuntime::FlushPendingWebUIEventsForGeneration,
                    CefRefPtr<HelperRuntime>(this), generation),
                delay_ms);
          },
          [this](const std::string& surface_id) {
            auto* surface = SurfaceForId(surface_id);
            if (surface) ForceCloseSurfaceBrowser(surface->browser, "webui_pending_transmission_failed");
          }),
      page_upstreams_(std::make_shared<nexus_web_helper::BrowserUpstreams>(
          [this](const std::string& surface, CefRefPtr<CefFrame> frame,
                 const nexus_web_helper::PageUpstreamMessage& message) {
            return DispatchContextBoundWebUIMessage(surface, frame, message);
          }, [this](const std::string& surface_id, const std::string& token, const char* reason) {
            auto* surface = SurfaceForId(surface_id);
            if (surface && surface->active_context_token == token)
              ForceCloseSurfaceBrowser(surface->browser, reason);
          })),
      page_downstreams_(std::make_shared<nexus_web_helper::BrowserDownstreams>(
          [this](const nexus_web_helper::RingPageIdentity& page, const std::string& payload) {
            return upstream_sink_.AppendDeliveryProgress(page, payload);
          }, [this](const std::string& surface_id, const std::string& token, const char* reason) {
            auto* surface = SurfaceForId(surface_id);
            if (surface && !surface->close_requested && surface->active_context_token == token)
              ForceCloseSurfaceBrowser(surface->browser, reason);
          })),
      resource_reject_throttle_(
          [this](const std::string& surface_id,
                 const std::string& kind,
                 const std::string& encoded_payload) {
            return webui_event_outbox_.AppendWebUIEvent(surface_id, kind,
                                                        encoded_payload);
          },
          [this](const std::string& surface_id,
                 const std::string& reason,
                 unsigned int generation,
                 int delay_ms) {
            CefPostDelayedTask(
                TID_UI,
                base::BindOnce(
                    &HelperRuntime::FlushResourceRejectOnUIForGeneration,
                    CefRefPtr<HelperRuntime>(this), surface_id, reason,
                    generation),
                delay_ms);
          }),
      pointer_sampler_(
          interactive_timer_resolution_,
          [this]() { return finished_; },
          [this](unsigned int generation, std::int64_t interval_us) {
            return ArmPointerTimer(generation, interval_us);
          },
          [this]() { pointer_timer_.Disarm(); }),
      control_wakeup_wait_(
          reinterpret_cast<HANDLE>(options.control_event_handle)) {}

HelperRuntime::~HelperRuntime() {
  // Backstop for any teardown that did not run through Finish(): unregister the
  // wait (blocking on any in-flight callback) and close the event before this
  // object's storage is reclaimed. Idempotent with the Finish() teardown.
  StopPointerSampler();
  resource_reject_throttle_.Stop();
  webui_event_outbox_.Stop();
  interactive_timer_resolution_.Stop();
  StopControlPipeReader();
  StopControlWakeupWait();
}

CefRefPtr<CefLifeSpanHandler> HelperRuntime::GetLifeSpanHandler() {
  return this;
}

CefRefPtr<CefDisplayHandler> HelperRuntime::GetDisplayHandler() {
  return this;
}

CefRefPtr<CefLoadHandler> HelperRuntime::GetLoadHandler() {
  return this;
}

CefRefPtr<CefRenderHandler> HelperRuntime::GetRenderHandler() {
  return this;
}

void HelperRuntime::Start() {
  AppendTextFile(options_.result_dir + L"\\nexus_web_ui_runtime.log",
                 "helper_runtime_start\n");
  // Lock the frame/log/ack root and the control directory to the current user.
  // Best effort: the directories already live under the per-user data root, so a
  // failure here just leaves that inherited protection in place.
  SecureDirectoryForCurrentUser(options_.result_dir);
  if (!control_reader_.HasHandle()) {
    AppendLog("control: missing_control_channel");
    Finish("missing_control_channel", false);
    return;
  }
  StartControlPolling();
  if (finished_) {
    return;
  }
  AppendLog("control: waiting_for_create_surface");
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::OnTimeout, CefRefPtr<HelperRuntime>(this)),
      options_.timeout_ms);
}

void HelperRuntime::OnTimeout() {
  if (finished_) {
    return;
  }
  AppendLog("timeout_ignored_for_persistent_control_helper");
}

void HelperRuntime::StartControlPolling() {
  if (control_reader_.HasHandle()) {
    // This local reference covers the interval in which the new reader thread
    // may execute immediately but Start() has not yet returned. The long-lived
    // member reference is committed only after thread construction succeeds.
    CefRefPtr<HelperRuntime> candidate_self_ref = this;
    const bool started = control_reader_.Start([this]() {
      OnControlPipeLinesAvailable();
    });
    if (!started) {
      AppendLog("control: pipe_reader_start_failed");
      Finish("pipe_reader_start_failed", false);
      return;
    }
    control_pipe_self_ref_.swap(candidate_self_ref);
    AppendLog("control: pipe_reader_started");
  } else if (host_lease_.HasHandle()) {
    AppendLog("host_watchdog: polling_started");
  }
  // Primary low-latency path: the host signals control_wakeup_event_ right after
  // appending a command; a thread-pool thread then marshals a poll onto the UI
  // thread. The periodic poll below stays as a safety net (a lost signal, an
  // event-less helper, and the host-lease check all still ride it), so a missed
  // wake only adds latency and never wedges command handling.
  if (control_wakeup_wait_.HasEvent()) {
    // Keep a local reference before registration: RegisterWaitForSingleObject
    // may dispatch the callback before it returns. Commit the member reference
    // only after the registration owner has committed successfully.
    CefRefPtr<HelperRuntime> candidate_self_ref = this;
    if (control_wakeup_wait_.Start(&HelperRuntime::OnControlWakeupSignaled,
                                   this)) {
      // Keep the runtime alive for exactly as long as the wait can fire, so the
      // callback never AddRefs a destroyed object. Dropped in
      // StopControlWakeupWait() once the wait is unregistered.
      control_wait_self_ref_.swap(candidate_self_ref);
      AppendLog("control: wakeup_event_registered");
    } else {
      AppendLog("control: wakeup_event_register_failed");
    }
  }
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::PollControlChannel,
                     CefRefPtr<HelperRuntime>(this)),
      kControlPollFallbackMs);
}

void HelperRuntime::ApplyPendingSurfaceGeometry() {
  for (auto& item : surfaces_) {
    ApplyPendingSurfaceGeometry(item.second);
  }
}

void HelperRuntime::DrainControlOnce() {
  if (!control_reader_.HasHandle()) {
    return;
  }
  FlushPendingWebUIEvents();
  ControlPipeDrainResult result = control_reader_.DrainLines();
  std::unique_ptr<ControlCommand> pending_move;
  for (const std::string& line : result.lines) {
    HandleControlLine(line, &pending_move);
    if (finished_) {
      break;
    }
  }
  if (!finished_) {
    FlushPendingPointerMove(&pending_move);
  }
  control_reader_.ReleaseLines(result);
  if (finished_) {
    return;
  }
  ApplyPendingSurfaceGeometry();
  page_downstreams_->Poll();
  for (const auto& page : upstream_sink_.Expired(nexus_web_helper::UpstreamNow())) {
    auto* surface = SurfaceForId(page.surface);
    if (surface && !surface->close_requested && page.Matches(surface->surface_sequence, surface->initialization.generation(), surface->active_context_token))
      ForceCloseSurfaceBrowser(surface->browser, "webui_host_upstream_timeout");
  }
  if (result.pipe_closed && !finished_) {
    AppendLog("control: pipe_closed");
    Finish("control_pipe_closed", true);
  }
  if (result.read_failed && !finished_) {
    AppendLog("control: pipe_read_failed " + std::to_string(result.read_error));
    Finish("control_pipe_read_failed", false);
  }
}

void HelperRuntime::PollControlChannel() {
  if (finished_) {
    return;
  }
  if (HostLeaseExpired()) {
    AppendLog("host_lease_expired");
    Finish("host_lease_expired", true);
    return;
  }
  frame_service_.ReapRetiredSurfaces();
  if (frame_service_.terminal()) {
    AppendLog("frame_resource_terminal_during_idle_reap");
    Finish("frame_resource_terminal", false);
    return;
  }
  FlushPendingWebUIEvents();
  DrainControlOnce();
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::PollControlChannel,
                     CefRefPtr<HelperRuntime>(this)),
      kControlPollFallbackMs);
}

void HelperRuntime::OnControlWakeupPoll() {
  // Clear the guard before draining so a command appended while we drain re-arms
  // the wakeup (the next signal queues a fresh drain) instead of waiting out the
  // periodic fallback.
  control_wakeup_poll_pending_.store(false, std::memory_order_release);
  if (finished_) {
    return;
  }
  DrainControlOnce();
}

void HelperRuntime::OnControlPipeLinesAvailable() {
  if (control_wakeup_poll_pending_.exchange(true, std::memory_order_acq_rel)) {
    return;
  }
  CefPostTask(TID_UI, base::BindOnce(&HelperRuntime::OnControlWakeupPoll,
                                     CefRefPtr<HelperRuntime>(this)));
}

bool HelperRuntime::HostLeaseExpired() {
  DWORD wait_error = ERROR_SUCCESS;
  const bool expired = host_lease_.Expired(&wait_error);
  if (expired && wait_error != ERROR_SUCCESS) {
    AppendLog("host_watchdog: wait_failed " + std::to_string(wait_error));
  }
  return expired;
}

void HelperRuntime::CloseHostWatchdog() {
  host_lease_.Close();
}

VOID CALLBACK HelperRuntime::OnControlWakeupSignaled(PVOID context,
                                                     BOOLEAN timed_out) {
  (void)timed_out;
  auto* self = static_cast<HelperRuntime*>(context);
  if (self == nullptr) {
    return;
  }
  // Runs on a thread-pool thread, so it must not touch CEF or control state
  // directly: it only marshals a drain onto the UI thread. Coalesce first: if a
  // drain is already queued or running, this signal is already covered (the drain
  // reads every appended line), so skip posting another task. Without this, a
  // high-frequency input burst (e.g. a fast pointer drag) posts one UI-thread task
  // per command and starves the compositor, which is the interactive lag this
  // guard removes. CefPostTask is thread-safe and the bound CefRefPtr keeps the
  // runtime alive until the posted drain runs.
  if (self->control_wakeup_poll_pending_.exchange(true, std::memory_order_acq_rel)) {
    return;
  }
  CefPostTask(TID_UI, base::BindOnce(&HelperRuntime::OnControlWakeupPoll,
                                     CefRefPtr<HelperRuntime>(self)));
}

void HelperRuntime::StopControlPipeReader() {
  if (!control_reader_.Stop()) {
    AppendLog("control: pipe_reader_self_stop_rejected");
    return;
  }
  CefRefPtr<HelperRuntime> self_ref;
  self_ref.swap(control_pipe_self_ref_);
}

void HelperRuntime::StopControlWakeupWait() {
  if (!control_wakeup_wait_.Stop()) {
    // Keep the registration, event and self-reference together on failure. A
    // partial close would allow a callback to race freed state.
    AppendLog("control: wakeup_wait_unregister_failed " +
              std::to_string(GetLastError()));
    return;
  }
  // Drop the keep-alive last, and via a local, so that if it is somehow the
  // final reference the object is not deleted while this method is still
  // touching members.
  CefRefPtr<HelperRuntime> self_ref;
  self_ref.swap(control_wait_self_ref_);
}

void HelperRuntime::HandleControlLine(
    const std::string& line,
    std::unique_ptr<ControlCommand>* pending_move) {
  std::string command_line = line;
  // Authenticate every control command before parsing. The host signs the v2
  // command line with HMAC(control_key, base_line) and appends the hex mac as a
  // trailing field; a forged or edited command cannot reproduce the mac without
  // the key. control_key is only empty for probe/diagnostic helpers with no host
  // attached, which keep the legacy unsigned behavior.
  if (!options_.control_key.empty()) {
    const std::size_t split = line.rfind(' ');
    if (split == std::string::npos) {
      AppendLog("control: control_mac missing");
      return;
    }
    const std::string base = line.substr(0, split);
    const std::string mac = line.substr(split + 1);
    const std::string expected = HmacSha256Hex(options_.control_key, base);
    if (expected.empty() || !ConstantTimeEquals(expected, mac)) {
      AppendLog("control: control_mac invalid");
      return;
    }
    command_line = base;
  }
  ControlCommand command;
  if (!ParseControlCommandLine(command_line, &command)) {
    AppendLog("control: parse_failed");
    return;
  }
  // The host emits a single strictly increasing control sequence per helper.
  // Reject anything not greater than the last accepted sequence so a captured
  // command line cannot be replayed or reordered against the helper.
  const unsigned int newest_sequence =
      (pending_move != nullptr && *pending_move)
          ? (*pending_move)->sequence
          : last_control_sequence_;
  if (command.sequence <= newest_sequence) {
    if (ShouldWriteControlAck(command.kind)) {
      AppendControlAck(command.sequence, command.target, command.raw_kind,
                       "failed", "stale or replayed control sequence");
    }
    AppendLog("control: stale_sequence " + std::to_string(command.sequence));
    return;
  }
  if (pending_move != nullptr && command.kind == ControlKind::kPointerMove) {
    if (*pending_move && (*pending_move)->target != command.target) {
      FlushPendingPointerMove(pending_move);
    }
    *pending_move = std::make_unique<ControlCommand>(std::move(command));
    return;
  }
  if (pending_move != nullptr) {
    FlushPendingPointerMove(pending_move);
  }
  if (finished_) {
    return;
  }
  last_control_sequence_ = command.sequence;
  HandleControlCommand(command);
}

void HelperRuntime::FlushPendingPointerMove(
    std::unique_ptr<ControlCommand>* pending_move) {
  if (pending_move == nullptr || !*pending_move) {
    return;
  }
  ControlCommand move = std::move(**pending_move);
  pending_move->reset();
  if (finished_ || move.sequence <= last_control_sequence_) {
    return;
  }
  last_control_sequence_ = move.sequence;
  HandleControlCommand(move);
}

SurfaceState* HelperRuntime::SurfaceForId(const std::string& surface_id) {
  const auto found = surfaces_.find(surface_id);
  return found == surfaces_.end() ? nullptr : &found->second;
}

CefRefPtr<CefBrowser> HelperRuntime::BrowserForSurface(
    const std::string& surface_id) {
  SurfaceState* surface = SurfaceForId(surface_id);
  return surface == nullptr ? nullptr : surface->browser;
}

SurfaceState* HelperRuntime::SurfaceForBrowser(CefRefPtr<CefBrowser> browser) {
  if (!browser) {
    return nullptr;
  }
  const auto found = browser_surface_ids_.find(browser->GetIdentifier());
  return found == browser_surface_ids_.end() ? nullptr
                                              : SurfaceForId(found->second);
}

CefRefPtr<CefClient> CreateAndStartHelperRuntime(
    const HelperProcessOptions& options) {
  CefRefPtr<HelperRuntime> runtime = new HelperRuntime(options);
  runtime->Start();
  return runtime;
}
