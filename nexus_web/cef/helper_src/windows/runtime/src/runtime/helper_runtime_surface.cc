#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/helper_runtime.h"

#include <windows.h>

#include <cstring>
#include <sstream>
#include <vector>

#include "common/contract/event_payload.h"
#include "common/surface/webui_context.h"
#include "contract/scale_geometry.h"
#include "frame/windows_frame_channel_id.h"
#include "include/cef_app.h"
#include "include/wrapper/cef_helpers.h"
#include "nexus_web_bridge_contract.h"
#include "surface/cef_surface_client.h"
#include "win/file_io.h"
#include "win/utf8.h"

namespace {

void CloseSurfaceFrameChannel(SurfaceState* surface) {
  if (surface == nullptr) {
    return;
  }
  // The scoped view is the ownership source of truth. Reset it unconditionally
  // so teardown remains correct even if the non-owning typed alias was cleared
  // earlier while recovering from a partial state.
  surface->frame_shared_view.Reset();
  surface->frame_shared_memory = nullptr;
  surface->frame_shared_mapping.Reset();
  surface->frame_shared_memory_name.clear();
}

bool OpenSurfaceFrameChannel(SurfaceState* surface,
                             WindowsFrameService* frame_service,
                             const std::string& slot_suffix,
                             const std::string& epoch) {
  if (surface == nullptr || frame_service == nullptr) {
    return false;
  }
  const std::wstring mapping_name =
      BuildFrameObjectName("Descriptor", slot_suffix, epoch);
  if (surface->frame_shared_memory != nullptr &&
      surface->frame_shared_memory_name == mapping_name) {
    return true;
  }
  nexus_web_helper::ScopedKernelHandle mapping(CreateFileMappingW(
      INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0,
      static_cast<DWORD>(sizeof(NexusWebWindowsFrameSharedMemory)),
      mapping_name.c_str()));
  if (!mapping.IsValid()) {
    return false;
  }
  nexus_web_helper::ScopedMappedView view(MapViewOfFile(
      mapping.Get(), FILE_MAP_READ | FILE_MAP_WRITE, 0, 0,
      sizeof(NexusWebWindowsFrameSharedMemory)));
  if (view.Get() == nullptr) {
    return false;
  }
  auto* shared =
      static_cast<NexusWebWindowsFrameSharedMemory*>(view.Get());
  // Candidate channel creation is complete. Revoke/retire the old ring while
  // its token records are still mapped, then atomically replace the channel.
  if (surface->frame_shared_memory != nullptr) {
    if (!frame_service->ReleaseSurface(surface->surface_id)) {
      return false;
    }
  }
  CloseSurfaceFrameChannel(surface);
  std::memset(shared, 0, sizeof(*shared));
  shared->magic = NEXUS_WEB_WINDOWS_FRAME_SHARED_MAGIC;
  shared->version = NEXUS_WEB_WINDOWS_FRAME_SHARED_VERSION;
  shared->state = NEXUS_WEB_WINDOWS_FRAME_SHARED_STATE_EMPTY;
  surface->frame_shared_mapping = std::move(mapping);
  surface->frame_shared_view = std::move(view);
  surface->frame_shared_memory = shared;
  surface->frame_shared_memory_name = mapping_name;
  return true;
}

}  // namespace

bool HelperRuntime::CreateOrUpdateSurface(
    const std::string& surface_id,
    const std::string& url,
    int width,
    int height,
    double scale_factor,
    int cef_target_fps,
    const std::string& frame_channel_id,
    bool transparent,
    const std::string& browser_state_key,
    const std::string& resource_root_path,
    unsigned int create_sequence) {
  if (nexus_web_helper::IsLocalWebUIFrameUrl(url) && !preload_resources_.resources()) {
    return RejectSurfaceCreate(create_sequence, surface_id, "preload resources not prepared");
  }
  if (width <= 0 || height <= 0 || url.empty() ||
      browser_state_key.empty() || cef_target_fps < 30 ||
      cef_target_fps > 144) {
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "invalid create_surface");
  }
  SurfaceState* existing = SurfaceForId(surface_id);
  const double previous_scale_factor =
      existing == nullptr ? NormalizeScaleFactor(scale_factor)
                          : existing->scale_factor;
  const int previous_cef_target_fps =
      existing == nullptr ? cef_target_fps : existing->cef_target_fps;
  if (!ValidateSurfaceUpdate(existing, surface_id, url, browser_state_key,
                             resource_root_path, transparent,
                             create_sequence)) {
    return false;
  }

  SurfaceState* surface = PrepareSurfaceState(surface_id,
                                              url,
                                              width,
                                              height,
                                              scale_factor,
                                              cef_target_fps,
                                              frame_channel_id,
                                              transparent);
  if (surface == nullptr) {
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "surface prepare failed");
  }
  if (existing == nullptr) {
    surface->resource_root_path = resource_root_path;
    surface->browser_state_key = browser_state_key;
    surface->source_url = url;
    surface->browser_state_tracker.SetUrl(url);
    surface->create_sequence = create_sequence;
    surface->surface_sequence = create_sequence;
    // Reserve before creating a CEF request context or acknowledging creation.
    // Pending creations own their slot and cannot overbook the retained area.
    if (nexus_web_helper::IsLocalWebUIFrameUrl(url) &&
        !BeginPageCommunication(surface)) {
      CloseSurfaceResources(surface);
      surfaces_.erase(surface_id);
      return RejectSurfaceCreate(create_sequence, surface_id,
                                 "page communication admission exhausted");
    }
    surface->request_context = RequestContextForBrowserState(browser_state_key);
    if (!surface->request_context) {
      CloseSurfaceResources(surface);
      surfaces_.erase(surface_id);
      return RejectSurfaceCreate(create_sequence, surface_id,
                                 "request context unavailable");
    }
  }
  if (surface->browser) {
    return UpdateLiveSurface(surface, url, width, height,
                             previous_scale_factor,
                             previous_cef_target_fps, create_sequence);
  }
  if (existing == nullptr &&
      !nexus_web_resource_scheme::BindSurfaceLocalOrigin(
          local_origin_registry_.get(), url, surface_id,
          resource_root_path)) {
    AppendLog("surface_create_rejected: local_origin_binding_rejected");
    ReleaseSurfaceBrowserState(surface);
    CloseSurfaceResources(surface);
    surfaces_.erase(surface_id);
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "local origin binding rejected");
  }
  return StartSurfaceBrowser(surface, surface_id, url, width, height,
                             transparent, create_sequence);
}

bool HelperRuntime::ValidateSurfaceUpdate(
    SurfaceState* existing,
    const std::string& surface_id,
    const std::string& url,
    const std::string& browser_state_key,
    const std::string& resource_root_path,
    bool transparent,
    unsigned int create_sequence) {
  if (existing == nullptr) {
    return true;
  }
  if (existing->browser_state_key != browser_state_key) {
    AppendLog("surface_update_rejected: browser_state_key_changed");
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "browser_state_key cannot change");
  }
  if (existing->resource_root_path != resource_root_path) {
    AppendLog("surface_update_rejected: resource_root_path_changed");
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "surface resource root cannot change");
  }
  if (existing->close_requested) {
    AppendLog("surface_update_rejected: close_requested");
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "surface closing");
  }
  if (!existing->browser) {
    AppendLog("surface_update_rejected: create_pending");
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "surface create pending");
  }
  if (existing->transparent != transparent) {
    AppendLog("surface_update_rejected: transparent_policy_changed");
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "transparent policy cannot change");
  }
  // A surface's document is immutable after creation: a create_surface with a
  // different URL is rejected instead of navigating, so the renderer metadata
  // and trust anchor can never drift from source_url.
  if (existing->source_url != url) {
    AppendLog("surface_update_rejected: source_url_changed");
    return RejectSurfaceCreate(create_sequence, surface_id,
                               "surface source url cannot change");
  }
  return true;
}

bool HelperRuntime::UpdateLiveSurface(
    SurfaceState* surface,
    const std::string& url,
    int width,
    int height,
    double previous_scale_factor,
    int previous_cef_target_fps,
    unsigned int create_sequence) {
  CefRefPtr<CefBrowserHost> host = surface->browser->GetHost();
  if (previous_cef_target_fps != surface->cef_target_fps) {
    host->SetWindowlessFrameRate(surface->cef_target_fps);
  }
  if (ScaleFactorChanged(previous_scale_factor, surface->scale_factor)) {
    host->NotifyScreenInfoChanged();
  }
  host->WasResized();
  surface->browser->GetMainFrame()->LoadURL(url);
  AppendLog("surface_updated: " + std::to_string(width) + "x" +
            std::to_string(height) + " scale=" +
            std::to_string(surface->scale_factor) + " expected_pixels=" +
            std::to_string(ExpectedViewFrameDimension(
                surface->width, surface->scale_factor)) +
            "x" + std::to_string(ExpectedViewFrameDimension(
                      surface->height, surface->scale_factor)) +
            " transparent=" + (surface->transparent ? "true" : "false"));
  if (create_sequence > 0) {
    AppendControlAck(create_sequence, surface->surface_id, "create_surface",
                     "ok", "surface updated");
  }
  return true;
}

bool HelperRuntime::StartSurfaceBrowser(
    SurfaceState* surface,
    const std::string& surface_id,
    const std::string& url,
    int width,
    int height,
    bool transparent,
    unsigned int create_sequence) {
  CefWindowInfo window_info;
  window_info.SetAsWindowless(GetDesktopWindow());
  window_info.shared_texture_enabled = true;
  window_info.external_begin_frame_enabled = false;

  CefBrowserSettings browser_settings;
  browser_settings.windowless_frame_rate = surface->cef_target_fps;
  browser_settings.background_color = transparent
                                          ? CefColorSetARGB(0, 0, 0, 0)
                                          : CefColorSetARGB(255, 16, 32, 48);
  surface->surface_client = new SurfaceCefClient(this, surface_id);
  CefRefPtr<CefDictionaryValue> extra_info =
      nexus_web_helper::CreateWebUIBrowserExtraInfo(
          nexus_web_helper::WebUIBrowserMetadata{
              surface_id,
              surface_id,
              url,
              nexus_web_helper::kNexusWebUIBinaryProtocol,
              nexus_web_helper::IsLocalWebUIFrameUrl(url) ? preload_resources_.resources() : nullptr,
          });
  const bool browser_started = CefBrowserHost::CreateBrowser(
      window_info, surface->surface_client, url,
      browser_settings, extra_info, surface->request_context);
  if (!browser_started) {
    AppendTextFile(options_.result_dir + L"\\nexus_web_ui_runtime.log",
                   "create_browser_returned: false\n");
    ReleaseSurfaceBrowserState(surface);
    CloseSurfaceResources(surface);
    surfaces_.erase(surface_id);
    RejectSurfaceCreate(create_sequence, surface_id, "CreateBrowser failed");
    return false;
  }
  AppendTextFile(options_.result_dir + L"\\nexus_web_ui_runtime.log",
                 std::string("create_browser_returned: ") +
                     (browser_started ? "true\n" : "false\n"));
  AppendLog("surface_created: " + std::to_string(width) + "x" +
            std::to_string(height) + " scale=" +
            std::to_string(surface->scale_factor) + " expected_pixels=" +
            std::to_string(ExpectedViewFrameDimension(
                surface->width, surface->scale_factor)) +
            "x" +
            std::to_string(ExpectedViewFrameDimension(
                surface->height, surface->scale_factor)) +
            " transparent=" + (transparent ? "true" : "false"));
  return browser_started;
}

SurfaceState* HelperRuntime::PrepareSurfaceState(
    const std::string& surface_id,
    const std::string& url,
    int width,
    int height,
    double scale_factor,
    int cef_target_fps,
    const std::string& frame_channel_id,
    bool transparent) {
  if (surface_id.empty()) {
    return nullptr;
  }
  std::string selected_epoch;
  std::string slot_suffix;
  std::string channel_epoch;
  if (ParseWindowsFrameChannel(frame_channel_id, &slot_suffix, &channel_epoch)) {
    selected_epoch = channel_epoch;
  } else {
    AppendLog("frame: invalid_windows_shared_memory_channel");
    return nullptr;
  }

  if (!surfaces_.count(surface_id) && surfaces_.size() >= nexus_web_helper::kUpstreamMaxPages) return nullptr;
  auto [cursor, inserted] = surfaces_.try_emplace(surface_id);
  SurfaceState& surface = cursor->second;
  if (inserted) {
    surface.surface_id = surface_id;
  }
  if (!OpenSurfaceFrameChannel(
          &surface, &frame_service_, slot_suffix, selected_epoch)) {
    AppendLog("frame: shared_memory_channel_open_failed");
    if (inserted) {
      surfaces_.erase(surface_id);
    }
    return nullptr;
  }

  surface.url = url;
  surface.frame_channel_id = frame_channel_id;
  surface.width = width;
  surface.height = height;
  surface.scale_factor = NormalizeScaleFactor(scale_factor);
  surface.cef_target_fps = cef_target_fps;
  surface.transparent = transparent;
  surface.close_requested = false;
  surface.close_sequence = 0;
  surface.ime_composition_caret = 0;
  surface.ime_rect_count = 0;
  // Root-cause channel handling: the helper derives the shared-memory object
  // name itself from the channel id's slot suffix and never trusts a host path.
  // The session epoch travels in the same channel id and is folded into the
  // frame key; a changed epoch invalidates the cached key, while a resize keeps
  // it.
  if (surface.frame_epoch != selected_epoch) {
    surface.frame_epoch = selected_epoch;
    surface.frame_key_derived = false;
  }
  return &surface;
}

void HelperRuntime::CloseSurfaceResources(SurfaceState* surface) {
  if (surface == nullptr) {
    return;
  }
  ClearContextIdentity(surface);
  local_origin_registry_->UnbindSurfaceAnywhere(surface->surface_id);
  frame_service_.ReleaseSurface(surface->surface_id);
  CloseSurfaceFrameChannel(surface);
}

CefRefPtr<CefRequestContext> HelperRuntime::RequestContextForBrowserState(
    const std::string& browser_state_key) {
  CefRefPtr<CefRequestContext> context =
      browser_state_store_.RequestContextForBrowserState(browser_state_key);
  if (context) {
    AppendLog("request_context browser_state=" + browser_state_key +
              " cache=" + context->GetCachePath().ToString());
  }
  return context;
}

void HelperRuntime::ReleaseBrowserState(
    const std::string& browser_state_key) {
  browser_state_store_.ReleaseBrowserState(browser_state_key);
}

void HelperRuntime::ReleaseSurfaceBrowserState(SurfaceState* surface) {
  if (surface == nullptr || !surface->request_context) {
    return;
  }
  const std::string browser_state_key = surface->browser_state_key;
  surface->request_context = nullptr;
  if (!browser_state_key.empty()) {
    ReleaseBrowserState(browser_state_key);
  }
}

bool HelperRuntime::RemoveSurfaceForBrowser(CefRefPtr<CefBrowser> browser,
                                            const char* reason) {
  UNREFERENCED_PARAMETER(reason);
  if (!browser) {
    return false;
  }
  const auto id_found = browser_surface_ids_.find(browser->GetIdentifier());
  if (id_found == browser_surface_ids_.end()) {
    return false;
  }
  const std::string surface_id = id_found->second;
  browser_surface_ids_.erase(id_found);
  resource_identities_.Remove(browser->GetIdentifier());
  ClearResourceRejectState(surface_id);
  pointer_sampler_.StopSurface(surface_id);
  interactive_timer_resolution_.ForgetSurface(surface_id);
  webui_event_outbox_.ForgetSurface(surface_id);
  upstream_sink_.page_faults().Release(surface_id, std::string());
  SurfaceState* surface = SurfaceForId(surface_id);
  unsigned int close_sequence = 0;
  if (surface != nullptr) {
    close_sequence = surface->close_sequence;
    CloseSurfaceResources(surface);
    // OnBeforeClose proves CEF can no longer dispatch this browser's work.
    // Ring flights still belong to the host and retain their own receipts.
    page_upstreams_->DestroySurface(surface_id);
    page_downstreams_->DestroySurface(surface_id);
    ReleaseSurfaceBrowserState(surface);
    surface->browser = nullptr;
    surface->surface_client = nullptr;
  }
  surfaces_.erase(surface_id);
  if (close_sequence > 0) {
    AppendControlAck(close_sequence, surface_id, "close_surface", "ok",
                     "surface closed");
  }
  AckResetSurfacesIfComplete();
  return true;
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
  if (quitting_ || finished_ || !control_reader_.HasHandle()) {
    CefQuitMessageLoop();
  }
}

bool HelperRuntime::ResizeSurface(const std::string& surface_id,
                                  int width,
                                  int height,
                                  double scale_factor) {
  if (width <= 0 || height <= 0) {
    return false;
  }
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr || !surface->browser) {
    return false;
  }
  // Preserve command order when geometry and resize share one pipe drain.
  ApplyPendingSurfaceGeometry(*surface);
  const double previous_scale_factor = surface->scale_factor;
  surface->width = width;
  surface->height = height;
  surface->scale_factor = NormalizeScaleFactor(scale_factor);
  if (surface->has_screen_geometry) {
    surface->view_width_dip = width;
    surface->view_height_dip = height;
  }
  CefRefPtr<CefBrowserHost> host = surface->browser->GetHost();
  if (ScaleFactorChanged(previous_scale_factor, surface->scale_factor)) {
    host->NotifyScreenInfoChanged();
  }
  surface->awaiting_resized_view = true;
  host->WasResized();
  RefreshResizedView(*surface);
  AppendLog("surface_resized: " + std::to_string(width) + "x" +
            std::to_string(height) + " scale=" +
            std::to_string(surface->scale_factor) + " expected_pixels=" +
            std::to_string(
                ExpectedViewFrameDimension(surface->width, surface->scale_factor)) +
            "x" +
            std::to_string(ExpectedViewFrameDimension(
                surface->height, surface->scale_factor)));
  return true;
}

bool HelperRuntime::UpdateSurfaceGeometry(const ControlCommand& command) {
  if (!command.has_screen_geometry) {
    return false;
  }
  SurfaceState* surface = SurfaceForId(command.surface_id);
  if (surface == nullptr || !surface->browser) {
    return false;
  }
  if (command.geometry_sequence <= surface->geometry_sequence) {
    AppendControlAck(command.sequence, surface->surface_id,
                     "surface_geometry", "ok", "stale surface geometry");
    return true;
  }
  if (surface->has_pending_screen_geometry &&
      command.geometry_sequence <= surface->pending_geometry_sequence) {
    return true;
  }
  surface->has_pending_screen_geometry = true;
  surface->pending_control_sequence = command.sequence;
  surface->pending_geometry_sequence = command.geometry_sequence;
  surface->pending_screen_left_px = command.screen_left_px;
  surface->pending_screen_top_px = command.screen_top_px;
  surface->pending_screen_right_px = command.screen_right_px;
  surface->pending_screen_bottom_px = command.screen_bottom_px;
  surface->pending_view_width_dip = command.view_width_dip;
  surface->pending_view_height_dip = command.view_height_dip;
  surface->pending_scale_factor = NormalizeScaleFactor(command.scale_factor);
  return true;
}

void HelperRuntime::ApplyPendingSurfaceGeometry(SurfaceState& surface) {
  if (!surface.has_pending_screen_geometry || !surface.browser) {
    return;
  }
  surface.has_pending_screen_geometry = false;
  const bool view_size_changed =
      (surface.has_screen_geometry ? surface.view_width_dip : surface.width) !=
          surface.pending_view_width_dip ||
      (surface.has_screen_geometry ? surface.view_height_dip : surface.height) !=
          surface.pending_view_height_dip;
  const bool geometry_changed = !surface.has_screen_geometry || view_size_changed ||
      surface.screen_left_px != surface.pending_screen_left_px || surface.screen_top_px != surface.pending_screen_top_px ||
      surface.screen_right_px != surface.pending_screen_right_px || surface.screen_bottom_px != surface.pending_screen_bottom_px ||
      ScaleFactorChanged(surface.scale_factor, surface.pending_scale_factor);
  surface.geometry_sequence = surface.pending_geometry_sequence;
  surface.has_screen_geometry = true;
  surface.screen_left_px = surface.pending_screen_left_px;
  surface.screen_top_px = surface.pending_screen_top_px;
  surface.screen_right_px = surface.pending_screen_right_px;
  surface.screen_bottom_px = surface.pending_screen_bottom_px;
  surface.view_width_dip = surface.pending_view_width_dip;
  surface.view_height_dip = surface.pending_view_height_dip;
  surface.scale_factor = surface.pending_scale_factor;
  if (geometry_changed) {
    if (CefRefPtr<CefBrowserHost> host = surface.browser->GetHost()) {
      host->NotifyScreenInfoChanged();
      if (view_size_changed) {
        host->WasResized();
      }
    }
    AppendLog("surface_geometry: surface=" + surface.surface_id + " seq=" + std::to_string(surface.geometry_sequence) +
              " screen=" + std::to_string(surface.screen_left_px) + "," + std::to_string(surface.screen_top_px) + "," +
              std::to_string(surface.screen_right_px) + "," + std::to_string(surface.screen_bottom_px) +
              " scale=" + std::to_string(surface.scale_factor));
  }
  AppendControlAck(surface.pending_control_sequence, surface.surface_id,
                   "surface_geometry", "ok", "surface geometry updated");
}

bool HelperRuntime::CloseSurface(const std::string& surface_id,
                                 unsigned int sequence) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr) {
    AppendControlAck(sequence, surface_id, "close_surface", "failed",
                     "surface not found");
    return false;
  }
  surface->close_sequence = sequence;
  surface->close_requested = true;
  ClearContextIdentity(surface);
  if (!surface->browser) {
    return true;
  }
  surface->browser->GetHost()->CloseBrowser(true);
  return true;
}

bool HelperRuntime::ResetSurfaces(unsigned int sequence) {
  if (surfaces_.empty()) {
    AppendControlAck(sequence, "-", "reset_surfaces", "ok", "surfaces reset");
    return true;
  }
  reset_sequence_ = sequence;
  std::vector<CefRefPtr<CefBrowser>> closing_browsers;
  std::vector<std::string> orphan_surface_ids;
  for (auto& item : surfaces_) {
    item.second.close_sequence = 0;
    item.second.close_requested = true;
    ClearContextIdentity(&item.second);
    if (item.second.browser) {
      closing_browsers.push_back(item.second.browser);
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
      resource_identities_.RemoveBySurface(surface_id);
      ClearResourceRejectState(surface_id);
      pointer_sampler_.StopSurface(surface_id);
      interactive_timer_resolution_.ForgetSurface(surface_id);
      webui_event_outbox_.ForgetSurface(surface_id);
      upstream_sink_.page_faults().Release(surface_id, std::string());
      surfaces_.erase(surface_id);
    }
  }
  for (CefRefPtr<CefBrowser> browser : closing_browsers) {
    if (browser) {
      browser->GetHost()->CloseBrowser(true);
    }
  }
  AckResetSurfacesIfComplete();
  return true;
}

std::string HelperRuntime::StatusJson() const {
  std::ostringstream out;
  out << "{";
  out << "\"pid\":" << GetCurrentProcessId();
  out << ",\"host_pid\":" << options_.host_pid;
  out << ",\"runtime_id\":\"" << JsonEscape(options_.runtime_id) << "\"";
  out << ",\"helper_key\":\"" << JsonEscape(options_.helper_key) << "\"";
  out << ",\"protocol\":" << options_.helper_protocol;
  out << ",\"binary_protocol\":" << nexus_web_helper::kNexusWebUIBinaryProtocol;
  out << ",\"root_cache_path\":\"" << JsonEscape(Narrow(options_.cef_root_dir))
      << "\"";
  const UpstreamCounters upstream = upstream_sink_.counters();
  out << ",\"upstream_enabled\":"
      << (upstream_sink_.enabled() ? "true" : "false");
  out << ",\"upstream_high_watermark\":" << upstream.high_watermark;
  out << ",\"upstream_dropped_lossy\":" << upstream.dropped_lossy;
  out << ",\"upstream_dropped_lossless\":" << upstream.dropped_lossless;
  out << ",\"upstream_oversized\":" << upstream.oversized;
  out << ",\"upstream_coalesced_lossy\":" << upstream.coalesced_lossy;
  out << ",\"upstream_corrupted\":" << upstream.corrupted;
  AppendWebUIStatusJson(out);
  out << ",\"surface_count\":" << surfaces_.size();
  out << ",\"surface_ids\":[";
  bool first = true;
  for (const auto& item : surfaces_) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << "\"" << JsonEscape(item.first) << "\"";
  }
  out << "]";
  out << ",\"browser_state_keys\":[";
  first = true;
  for (const auto& item : surfaces_) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << "\"" << JsonEscape(item.second.browser_state_key) << "\"";
  }
  out << "]";
  out << ",\"surface_frame_rates\":[";
  first = true;
  for (const auto& item : surfaces_) {
    if (!first) {
      out << ",";
    }
    first = false;
    out << item.second.cef_target_fps;
  }
  out << "]";
  out << ",\"healthy\":true}";
  return out.str();
}
