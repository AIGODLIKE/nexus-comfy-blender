#include "runtime/helper_runtime.h"

#include <signal.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <utility>
#include <vector>

#include "include/cef_app.h"
#include "include/cef_browser.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"
#include "common/surface/webui_context.h"
#include "common/contract/control_protocol.h"
#include "contract/event_protocol.h"
#include "surface/cef_surface_client.h"

HelperRuntime::HelperRuntime(HelperRuntimeConfig config)
    : config_(std::move(config)),
      event_sink_(EventSinkConfig{
          config_.runtime_id,
          config_.helper_key,
          config_.control_ack_file,
          config_.timing_file,
          UpstreamEventSinkConfig{
              std::move(config_.upstream_fd),
              config_.upstream_slot_count,
              config_.upstream_payload_capacity,
              config_.upstream_epoch,
              [this](const std::string& surface) { return PageIdentity(surface); },
          },
      }),
      local_origin_registry_(
          std::make_shared<nexus_web_resource_scheme::LocalOriginRegistry>()),
      browser_state_store_(CreateBrowserStateStoreConfig(
          config_.cef_root_dir, config_.resource_cache_dir, this,
          local_origin_registry_)),
      control_server_(config_.control_fifo),
      webui_outbox_(
          event_sink_,
          [this]() { return quitting_; },
          [this](int delay_ms) { SchedulePendingWebUIEventFlush(delay_ms); },
          [this](const std::string& surface_id) { CloseSurface(surface_id, 0, "webui_pending_transmission_failed"); }),
      page_upstreams_(std::make_shared<nexus_web_helper::BrowserUpstreams>(
          [this](const std::string& surface, CefRefPtr<CefFrame> frame,
                 const nexus_web_helper::PageUpstreamMessage& message) {
            const auto found = surfaces_.find(surface);
            return found == surfaces_.end() || found->second.close_requested || !found->second.handler
                ? nexus_web_helper::UpstreamWrite::kFailed
                : found->second.handler->context()->DispatchContextBoundWebUIMessage(frame, message);
          }, [this](const std::string& surface, const std::string& token, const char* reason) {
            FailPage(surface, token, reason);
          })),
      page_downstreams_(std::make_shared<nexus_web_helper::BrowserDownstreams>(
          [this](const nexus_web_helper::RingPageIdentity& page, const std::string& payload) {
            return upstream().AppendDeliveryProgress(page, payload);
          }, [this](const std::string& surface, const std::string& token, const char* reason) {
            FailPage(surface, token, reason);
          })),
      resource_rejects_(
          [this](const std::string& surface_id,
                 const std::string& kind,
                 const std::string& encoded_payload,
                 const std::string& coalesce_key) {
            return webui_outbox_.AppendWebUIEvent(
                surface_id, kind, encoded_payload, coalesce_key);
          },
          [this](const std::string& surface_id,
                 const std::string& reason,
                 int delay_ms) {
            CefPostDelayedTask(
                TID_UI,
                base::BindOnce(&HelperRuntime::FlushResourceRejectOnUI,
                               CefRefPtr<HelperRuntime>(this), surface_id,
                               reason),
                delay_ms);
      }) {}

HelperRuntime::~HelperRuntime() {
  StopControlWakeThread();
  control_server_.Close();
}

void HelperRuntime::Start() {
  CEF_REQUIRE_UI_THREAD();

  StartControlWakeThread();
  ScheduleControlTick();
  if (config_.control_fifo.empty()) {
    RequestQuit(0, "missing_control_channel");
  }
}

void HelperRuntime::OnSurfaceCreated(const std::string& surface_id,
                                           CefRefPtr<CefBrowser> browser) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end() || !browser) {
    return;
  }
  found->second.browser = browser;
  found->second.created = true;
  resource_identities_.Register(
      browser->GetIdentifier(),
      ResourceSurfaceIdentity{surface_id, std::string(), std::string(),
                              found->second.launch.browser_state_key,
                              found->second.launch.url});
  if (found->second.create_sequence > 0) {
    AppendControlAck(found->second.create_sequence, surface_id,
                     "create_surface", "ok", "created");
    const double create_elapsed_ms =
        std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() -
            found->second.create_started_at)
            .count();
    AppendTimingEventForLaunch(
        found->second.launch, "create_surface_ack", create_elapsed_ms,
        ObjectDetail({
            {"browser_id", std::to_string(browser->GetIdentifier())},
            {"sequence", std::to_string(found->second.create_sequence)},
        }));
  }
  if (quitting_ || found->second.close_requested) {
    const char* reason = quitting_ ? "control_quit" : "control_close_surface";
    found->second.handler->RequestCloseForManager(reason);
    return;
  }
  StartExternalBeginFrameDriver(surface_id);
}

void HelperRuntime::OnSurfaceClosed(const std::string& surface_id,
                                    CefRefPtr<CefBrowser> browser) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end()) {
    return;
  }
  const unsigned int close_sequence = found->second.close_sequence;
  const std::string browser_state_key = found->second.launch.browser_state_key;
  StopExternalBeginFrameDriver(found->second);
  if (browser) {
    resource_identities_.Remove(browser->GetIdentifier());
  } else {
    resource_identities_.RemoveBySurface(surface_id);
  }
  UnbindLocalOrigin(surface_id);
  resource_rejects_.ClearSurface(surface_id);
  webui_outbox_.ForgetSurface(surface_id);
  page_upstreams_->DestroySurface(surface_id);
  page_downstreams_->DestroySurface(surface_id);
  event_sink_.page_faults().Release(surface_id, std::string());
  AppendTimingEventForLaunch(found->second.launch, "surface_closed", 0.0,
                             ObjectDetail({{"side", "helper"}}));
  surfaces_.erase(found);
  ReleaseBrowserState(browser_state_key);
  if (close_sequence > 0) {
    AppendControlAck(close_sequence, surface_id, "close_surface", "ok",
                     "closed");
  }
  AckResetSurfacesIfComplete();
  MaybeQuitMessageLoop();
}

void HelperRuntime::UpdateResourceIdentity(
    const std::string& surface_id,
    const std::string& session_id,
    const std::string& document_id) {
  resource_identities_.UpdateSurfaceDocument(surface_id, session_id,
                                             document_id);
}

bool HelperRuntime::AppendWebUIEvent(
    const std::string& surface_id,
    const std::string& kind,
    const std::string& encoded_payload,
    const std::string& coalesce_key) {
  return webui_outbox_.AppendWebUIEvent(surface_id, kind, encoded_payload,
                                        coalesce_key);
}

bool HelperRuntime::WriteBridgeEvent(
    const std::string& surface_id,
    const std::string& encoded_payload) {
  return webui_outbox_.WriteBridgeEvent(surface_id, encoded_payload);
}

bool HelperRuntime::AppendTimingEvent(
    const std::string& surface_id,
    const std::string& event,
    double elapsed_ms,
    const std::string& detail_json) {
  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end()) {
    return false;
  }
  return AppendTimingEventForLaunch(found->second.launch, event, elapsed_ms,
                                    detail_json);
}

bool HelperRuntime::AppendTimingEventForLaunch(
    const ProbeSurfaceLaunch& launch,
    const std::string& event,
    double elapsed_ms,
    const std::string& detail_json) {
  return event_sink_.AppendTimingEvent(launch, event, elapsed_ms, detail_json);
}

bool HelperRuntime::CreateSurface(const ProbeSurfaceLaunch& launch,
                                        unsigned int sequence) {
  CEF_REQUIRE_UI_THREAD();

  if (nexus_web_helper::IsLocalWebUIFrameUrl(launch.url) && !preload_resources_.resources()) {
    AppendControlAck(sequence, launch.surface_id, "create_surface", "failed", "preload resources not prepared");
    return false;
  }

  if (launch.surface_id.empty() || launch.browser_state_key.empty() || launch.width <= 0 ||
      launch.height <= 0 || launch.scale_factor <= 0.0 ||
      launch.cef_target_fps < 30 || launch.cef_target_fps > 144) {
    if (sequence > 0) {
      AppendControlAck(sequence, launch.surface_id.empty() ? "-" : launch.surface_id,
                       "create_surface", "failed", "invalid create_surface");
    }
    return false;
  }
  if (surfaces_.find(launch.surface_id) != surfaces_.end()) {
    if (sequence > 0) {
      AppendControlAck(sequence, launch.surface_id, "create_surface", "failed",
                       "surface already exists");
    }
    return false;
  }
  if (!BindLocalOrigin(launch)) {
    if (sequence > 0) {
      AppendControlAck(sequence, launch.surface_id, "create_surface", "failed",
                       "local origin binding rejected");
    }
    return false;
  }

  BrowserSlot slot;
  slot.launch = launch;
  slot.create_sequence = sequence;
  slot.surface_sequence = sequence;
  slot.create_started_at = std::chrono::steady_clock::now();
  slot.external_begin_frame_generation = ++next_external_begin_frame_generation_;
  CefRefPtr<CefSurfaceClient> handler(new CefSurfaceClient(
      this, launch.surface_id, launch.url, launch.width, launch.height,
      launch.frame_channel, launch.scale_factor));
  slot.handler = handler;
  auto& pending = surfaces_.emplace(launch.surface_id, std::move(slot)).first->second;
  if (nexus_web_helper::IsLocalWebUIFrameUrl(launch.url) &&
      !handler->context()->BeginPageCommunication()) {
    handler->context()->ClearContextIdentity();
    surfaces_.erase(launch.surface_id);
    UnbindLocalOrigin(launch.surface_id);
    AppendControlAck(sequence, launch.surface_id, "create_surface", "failed", "page communication admission exhausted");
    return false;
  }
  const auto request_context = RequestContextForBrowserState(launch.browser_state_key);
  if (!request_context) {
    handler->context()->ClearContextIdentity();
    surfaces_.erase(launch.surface_id);
    UnbindLocalOrigin(launch.surface_id);
    AppendControlAck(sequence, launch.surface_id, "create_surface", "failed", "request context unavailable");
    return false;
  }
  pending.request_context = request_context;
  pending.parent_view = std::make_unique<WindowlessParentView>(
      launch.width, launch.height, launch.scale_factor);

  CefWindowInfo window_info;
  window_info.SetAsWindowless(pending.parent_view->Handle());
  window_info.shared_texture_enabled = true;
  window_info.external_begin_frame_enabled = true;

  CefBrowserSettings browser_settings;
  browser_settings.windowless_frame_rate = launch.cef_target_fps;
  browser_settings.background_color = launch.transparent
                                          ? CefColorSetARGB(0, 0, 0, 0)
                                          : CefColorSetARGB(255, 16, 32, 48);

  const std::string url = launch.url.empty() ? "about:blank" : launch.url;
  CefRefPtr<CefDictionaryValue> extra_info =
      nexus_web_helper::CreateWebUIBrowserExtraInfo(
          nexus_web_helper::WebUIBrowserMetadata{
              launch.surface_id,
              launch.surface_id,
              url,
              nexus_web_helper::kNexusWebUIBinaryProtocol,
              nexus_web_helper::IsLocalWebUIFrameUrl(url) ? preload_resources_.resources() : nullptr,
          });
  const bool created = CefBrowserHost::CreateBrowser(
      window_info, handler, url, browser_settings, extra_info, request_context);
  if (!created) {
    handler->context()->ClearContextIdentity();
    surfaces_.erase(launch.surface_id);
    UnbindLocalOrigin(launch.surface_id);
    ReleaseBrowserState(launch.browser_state_key);
    if (sequence > 0) {
      AppendControlAck(sequence, launch.surface_id, "create_surface", "failed",
                       "CreateBrowser failed");
    }
    return false;
  }
  return true;
}

bool HelperRuntime::BindLocalOrigin(const ProbeSurfaceLaunch& launch) {
  return nexus_web_resource_scheme::BindSurfaceLocalOrigin(
      local_origin_registry_.get(), launch.url, launch.surface_id,
      launch.resource_root_path);
}

void HelperRuntime::UnbindLocalOrigin(const std::string& surface_id) {
  local_origin_registry_->UnbindSurfaceAnywhere(surface_id);
}

bool HelperRuntime::CloseSurface(const std::string& surface_id,
                                 unsigned int sequence,
                                 const char* reason) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end()) {
    AppendControlAck(sequence, surface_id, "close_surface", "failed",
                     "surface not found");
    return false;
  }
  found->second.close_sequence = sequence;
  found->second.close_requested = true;
  StopExternalBeginFrameDriver(found->second);
  if (!found->second.handler) {
    AppendControlAck(sequence, surface_id, "close_surface", "failed",
                     "surface handler missing");
    return false;
  }
  if (!found->second.created) {
    found->second.handler->context()->ClearContextIdentity();
    return true;
  }
  found->second.handler->RequestCloseForManager(reason);
  return true;
}

bool HelperRuntime::ResetSurfaces(unsigned int sequence) {
  CEF_REQUIRE_UI_THREAD();

  if (surfaces_.empty()) {
    reset_sequence_ = sequence;
    AckResetSurfacesIfComplete();
    return true;
  }
  reset_sequence_ = sequence;
  std::vector<CefRefPtr<CefSurfaceClient>> closing_handlers;
  std::vector<std::string> orphan_surface_ids;
  for (auto& item : surfaces_) {
    item.second.close_requested = true;
    item.second.close_sequence = 0;
    StopExternalBeginFrameDriver(item.second);
    if (item.second.handler) item.second.handler->context()->ClearContextIdentity();
    if (!item.second.handler) {
      orphan_surface_ids.push_back(item.first);
      continue;
    }
    if (item.second.browser) closing_handlers.push_back(item.second.handler);
  }
  for (const std::string& surface_id : orphan_surface_ids) {
    auto found = surfaces_.find(surface_id);
    if (found == surfaces_.end()) {
      continue;
    }
    const std::string browser_state_key = found->second.launch.browser_state_key;
    if (found->second.browser) {
      const int browser_id = found->second.browser->GetIdentifier();
      resource_identities_.Remove(browser_id);
    } else {
      resource_identities_.RemoveBySurface(surface_id);
    }
    UnbindLocalOrigin(surface_id);
    resource_rejects_.ClearSurface(surface_id);
    webui_outbox_.ForgetSurface(surface_id);
    page_upstreams_->DestroySurface(surface_id);
    page_downstreams_->DestroySurface(surface_id);
    event_sink_.page_faults().Release(surface_id, std::string());
    surfaces_.erase(found);
    ReleaseBrowserState(browser_state_key);
  }
  AckResetSurfacesIfComplete();
  for (CefRefPtr<CefSurfaceClient> handler : closing_handlers) {
    if (handler) {
      handler->RequestCloseForManager("control_reset_surfaces");
    }
  }
  AckResetSurfacesIfComplete();
  return true;
}

void HelperRuntime::RequestQuit(unsigned int sequence, const char* reason) {
  CEF_REQUIRE_UI_THREAD();

  quitting_ = true;
  if (sequence > 0) {
    AppendControlAck(sequence, "-", "quit", "ok", "quitting");
  }
  std::vector<std::string> surface_ids;
  surface_ids.reserve(surfaces_.size());
  for (const auto& item : surfaces_) {
    surface_ids.push_back(item.first);
  }
  for (const std::string& surface_id : surface_ids) {
    auto found = surfaces_.find(surface_id);
    if (found == surfaces_.end()) {
      continue;
    }
    found->second.close_requested = true;
    StopExternalBeginFrameDriver(found->second);
    if (found->second.handler) {
      found->second.handler->RequestCloseForManager(reason);
    }
  }
  MaybeQuitMessageLoop();
}

bool HelperRuntime::QueueSurfaceGeometry(const ControlCommand& command) {
  if (!command.has_screen_geometry) {
    return false;
  }
  auto found = surfaces_.find(command.surface_id);
  if (found == surfaces_.end() || !found->second.handler) {
    return false;
  }
  BrowserSlot& slot = found->second;
  if (command.geometry_sequence <= slot.applied_geometry_sequence) {
    AppendControlAck(command.sequence, command.surface_id, command.raw_kind,
                     "ok", "stale surface geometry");
    return true;
  }
  if (slot.has_pending_screen_geometry &&
      command.geometry_sequence <= slot.pending_geometry_sequence) {
    return true;
  }
  slot.has_pending_screen_geometry = true;
  slot.pending_control_sequence = command.sequence;
  slot.pending_geometry_sequence = command.geometry_sequence;
  slot.pending_screen_left_px = command.screen_left_px;
  slot.pending_screen_top_px = command.screen_top_px;
  slot.pending_screen_right_px = command.screen_right_px;
  slot.pending_screen_bottom_px = command.screen_bottom_px;
  slot.pending_view_width_dip = command.view_width_dip;
  slot.pending_view_height_dip = command.view_height_dip;
  slot.pending_scale_factor = command.scale_factor;
  return true;
}

void HelperRuntime::ApplyPendingSurfaceGeometry() {
  for (auto& item : surfaces_) {
    BrowserSlot& slot = item.second;
    if (!slot.has_pending_screen_geometry || !slot.handler) {
      continue;
    }
    slot.has_pending_screen_geometry = false;
    const std::uint32_t display_id =
        MacOSDisplayLink::DisplayIdForPixelRect(
            slot.pending_screen_left_px, slot.pending_screen_top_px,
            slot.pending_screen_right_px, slot.pending_screen_bottom_px,
            slot.pending_scale_factor);
    if (display_id != slot.external_begin_frame_display_id) {
      StopExternalBeginFrameDriver(slot);
      slot.external_begin_frame_display_id = display_id;
    }
    if (slot.parent_view) {
      slot.parent_view->UpdateScreenBounds(
          slot.pending_screen_left_px,
          slot.pending_screen_top_px,
          slot.pending_screen_right_px,
          slot.pending_screen_bottom_px,
          slot.pending_scale_factor);
    }
    const bool applied = slot.handler->ApplyScreenGeometry(
        slot.pending_geometry_sequence,
        slot.pending_screen_left_px,
        slot.pending_screen_top_px,
        slot.pending_screen_right_px,
        slot.pending_screen_bottom_px,
        slot.pending_view_width_dip,
        slot.pending_view_height_dip,
        slot.pending_scale_factor);
    StartExternalBeginFrameDriver(item.first);
    if (applied) {
      slot.applied_geometry_sequence = slot.pending_geometry_sequence;
      AppendControlAck(slot.pending_control_sequence, item.first,
                       "surface_geometry", "ok",
                       "surface geometry updated");
    } else {
      AppendControlAck(slot.pending_control_sequence, item.first,
                       "surface_geometry", "failed",
                       "surface geometry update failed");
    }
  }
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
  resource_rejects_.ReportOnUI(surface_id, reason, token_short_digest);
}

void HelperRuntime::FlushResourceRejectOnUI(
    const std::string& surface_id,
    const std::string& reason) {
  resource_rejects_.FlushOnUI(surface_id, reason);
}

void HelperRuntime::SchedulePendingWebUIEventFlush(int delay_ms) {
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(&HelperRuntime::FlushPendingWebUIEvents,
                     CefRefPtr<HelperRuntime>(this)),
      delay_ms);
}

void HelperRuntime::FlushPendingWebUIEvents() {
  webui_outbox_.FlushPendingWebUIEvents();
}

bool HelperRuntime::HostLeaseExpired() {
  if (config_.host_watchdog_fd.IsValid()) {
    char buffer[16];
    const ssize_t read_count =
        ::read(config_.host_watchdog_fd.get(), buffer, sizeof(buffer));
    if (read_count == 0) {
      return true;
    }
    if (read_count < 0 && errno != EAGAIN && errno != EWOULDBLOCK &&
        errno != EINTR) {
      return true;
    }
  }
  if (config_.host_pid > 1 && ::kill(static_cast<pid_t>(config_.host_pid), 0) != 0 &&
      errno == ESRCH) {
    return true;
  }
  return false;
}

void HelperRuntime::CloseHostWatchdog() {
  config_.host_watchdog_fd.Reset();
}

CefRefPtr<CefRequestContext> HelperRuntime::RequestContextForBrowserState(
    const std::string& browser_state_key) {
  return browser_state_store_.RequestContextForBrowserState(browser_state_key);
}

void HelperRuntime::ReleaseBrowserState(
    const std::string& browser_state_key) {
  browser_state_store_.ReleaseBrowserState(browser_state_key);
}

void HelperRuntime::AppendControlAck(unsigned int sequence,
                                           const std::string& target,
                                           const std::string& kind,
                                           const std::string& code,
                                           const std::string& message) {
  if (sequence == 0 || config_.control_ack_file.empty()) {
    return;
  }
  event_sink_.AppendControlAck(sequence, target, kind, code, message);
}

void HelperRuntime::AckResetSurfacesIfComplete() {
  if (reset_sequence_ == 0 || !surfaces_.empty()) {
    return;
  }
  const unsigned int sequence = reset_sequence_;
  reset_sequence_ = 0;
  AppendControlAck(sequence, "-", "reset_surfaces", "ok", "surfaces reset");
}

void HelperRuntime::OnPopupActivity(bool added) {
  CEF_REQUIRE_UI_THREAD();
  if (added) ++popup_count_;
  else {
    --popup_count_;
    MaybeQuitMessageLoop();
  }
}

void HelperRuntime::MaybeQuitMessageLoop() {
  if (!surfaces_.empty() || popup_count_ != 0) {
    return;
  }
  if (!quitting_ && !config_.control_fifo.empty()) {
    return;
  }
  CloseControlFifo();
  CloseHostWatchdog();
  CefQuitMessageLoop();
}
