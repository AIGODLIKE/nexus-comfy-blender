#include "surface/surface_client_context.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <string>
#include <string_view>
#include <utility>

#if defined(OS_MAC)
#include <IOSurface/IOSurface.h>
#endif

#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"
#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "common/surface/accelerated_view.h"
#include "common/surface/webui_context.h"
#include "common/contract/control_protocol.h"
#include "contract/event_protocol.h"
#include "../../cursor_event_protocol.h"
#include "surface/input_dispatcher.h"

namespace {

int FloorToInt(double value) {
  return static_cast<int>(std::floor(value));
}

CefRect ImeCaretRectForBounds(
    int caret,
    const CefRenderHandler::RectList& character_bounds) {
  if (character_bounds.empty()) {
    return CefRect(0, 0, 1, 1);
  }
  caret = std::max(0, caret);
  const int last_index = static_cast<int>(character_bounds.size()) - 1;
  const int rect_index = std::min(caret, last_index);
  const CefRect anchor = character_bounds[rect_index];
  if (caret <= 0) {
    return CefRect(anchor.x, anchor.y, 1, anchor.height);
  }
  if (caret <= last_index) {
    return CefRect(anchor.x, anchor.y, 1, anchor.height);
  }
  return CefRect(anchor.x + anchor.width, anchor.y, 1, anchor.height);
}

}  // namespace

SurfaceClientContext::SurfaceClientContext(CefRefPtr<HelperRuntime> manager,
                                           std::string surface_id,
                                           std::string source_url,
                                           int width,
                                           int height,
                                           FrameChannelConfig frame_channel,
                                           double scale_factor)
    : manager_(manager),
      surface_id_(std::move(surface_id)),
      source_url_(std::move(source_url)),
      width_(width),
      height_(height),
      scale_factor_(std::max(0.0001, scale_factor)),
      start_time_(std::chrono::steady_clock::now()),
      captured_pointer_synchronizer_(surface_id_),
      frame_transport_(new MacOSFrameTransport(
          std::move(frame_channel),
          [manager, surface_id = surface_id_](std::uint32_t sequence) {
            if (manager) {
              manager->NotifySurfaceFramePublished(surface_id, sequence);
            }
          })) {
}

void SurfaceClientContext::OnAfterCreated(CefRefPtr<CefBrowser> browser) {
  CEF_REQUIRE_UI_THREAD();

  browser_ = browser;
  if (manager_) {
    manager_->OnSurfaceCreated(surface_id_, browser);
  }
  if (close_requested_) RequestClose(browser, nullptr);
  else if (!initialization_.active()) OnPageNavigation(browser);
}

bool SurfaceClientContext::DoClose(CefRefPtr<CefBrowser> browser) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  return false;
}

void SurfaceClientContext::OnBeforeClose(CefRefPtr<CefBrowser> browser) {
  CEF_REQUIRE_UI_THREAD();

  if (frame_transport_) {
    frame_transport_->Close();
  }
  translation_.Close();
  ClearContextIdentity();
  browser_ = nullptr;
  if (manager_) {
    manager_->OnSurfaceClosed(surface_id_, browser);
  }
}

void SurfaceClientContext::OnLoadEnd(CefRefPtr<CefBrowser> browser,
                                     CefRefPtr<CefFrame> frame,
                                     int http_status_code) {
  CEF_REQUIRE_UI_THREAD();

  if (!frame || !frame->IsMain()) {
    return;
  }

  translation_.Loaded(browser, source_url_, [this](const std::string& payload) {
    return manager_ && !close_requested_ && manager_->AppendWebUIEvent(surface_id_, "page_translation", payload, "");
  });
  const std::string url = frame->GetURL().ToString();
  if (manager_) {
    manager_->AppendTimingEvent(
        surface_id_, "page_load_end",
        std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - start_time_)
            .count(),
        ObjectDetail({
            {"http_status", std::to_string(http_status_code)},
            {"url", SanitizedUrl(url)},
        }));
  }
  browser_state_tracker_.SetUrl(url);
  browser_state_tracker_.SetLoadingState(browser, false, browser->CanGoBack(),
                                         browser->CanGoForward());
  AppendBrowserStateEvent();
}

void SurfaceClientContext::OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                                                bool isLoading,
                                                bool canGoBack,
                                                bool canGoForward) {
  CEF_REQUIRE_UI_THREAD();

  browser_state_tracker_.SetLoadingState(browser, isLoading, canGoBack,
                                         canGoForward);
  if (isLoading) {
    AppendDefaultCursorEvent();
  }
  AppendBrowserStateEvent();
}

void SurfaceClientContext::OnLoadError(CefRefPtr<CefBrowser> browser,
                                       CefRefPtr<CefFrame> frame,
                                       cef_errorcode_t error_code,
                                       const CefString& error_text,
                                       const CefString& failed_url) {
  CEF_REQUIRE_UI_THREAD();

  if (!frame || !frame->IsMain() || error_code == ERR_ABORTED) {
    return;
  }

  if (manager_) {
    const std::string failed = failed_url.ToString();
    manager_->AppendTimingEvent(
        surface_id_, "page_load_error",
        std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - start_time_)
            .count(),
        ObjectDetail({
            {"error_code", std::to_string(static_cast<int>(error_code))},
            {"error_text", error_text.ToString()},
            {"url", SanitizedUrl(failed)},
        }));
  }
  browser_state_tracker_.SetUrl(failed_url.ToString());
  browser_state_tracker_.SetLoadingState(
      browser, false, browser ? browser->CanGoBack() : false,
      browser ? browser->CanGoForward() : false);
  AppendBrowserStateEvent();
}

void SurfaceClientContext::OnAddressChange(CefRefPtr<CefBrowser> browser,
                                           CefRefPtr<CefFrame> frame,
                                           const CefString& url) {
  CEF_REQUIRE_UI_THREAD();

  if (!frame || !frame->IsMain()) {
    return;
  }
  browser_state_tracker_.SetUrl(url.ToString());
  if (!nexus_web_helper::IsLocalWebUIFrameUrl(url.ToString())) {
    AppendDefaultCursorEvent();
  }
  browser_state_tracker_.RefreshFromBrowser(browser);
  AppendBrowserStateEvent();
}

bool SurfaceClientContext::OnCursorChange(
    CefRefPtr<CefBrowser> browser,
    CefCursorHandle cursor,
    cef_cursor_type_t type,
    const CefCursorInfo& custom_cursor_info) {
  CEF_REQUIRE_UI_THREAD();

  (void)cursor;
  CefRefPtr<CefFrame> frame = browser ? browser->GetMainFrame() : nullptr;
  if (!frame ||
      !nexus_web_helper::IsLocalWebUIFrameUrl(frame->GetURL().ToString())) {
    return false;
  }
  AppendWebUIEvent(
      "cursor",
      nexus_web_helper::EncodeCursorEvent(type, &custom_cursor_info));
  return true;
}

void SurfaceClientContext::OnTitleChange(CefRefPtr<CefBrowser> browser,
                                         const CefString& title) {
  CEF_REQUIRE_UI_THREAD();

  const std::string value = title.ToString();
  const std::string prefix = "NEXUS_BRIDGE:";
  if (value.rfind(prefix, 0) == 0) {
    WriteBridgeEvent(value.substr(prefix.size()));
    return;
  }
  browser_state_tracker_.SetTitle(value);
  browser_state_tracker_.RefreshFromBrowser(browser);
  AppendBrowserStateEvent();
}

void SurfaceClientContext::GetViewRect(CefRefPtr<CefBrowser> browser,
                                       CefRect& rect) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  const int width = has_screen_geometry_ ? view_width_dip_ : width_;
  const int height = has_screen_geometry_ ? view_height_dip_ : height_;
  // Keep the OSR view local. Screen placement is reported by GetScreenPoint.
  rect = CefRect(0, 0, std::max(1, width), std::max(1, height));
}

bool SurfaceClientContext::GetRootScreenRect(CefRefPtr<CefBrowser> browser,
                                             CefRect& rect) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  if (!has_screen_geometry_) {
    return false;
  }
  const double scale = std::max(0.0001, scale_factor_);
  rect = CefRect(FloorToInt(static_cast<double>(screen_left_px_) / scale),
                 FloorToInt(static_cast<double>(screen_top_px_) / scale),
                 std::max(1, view_width_dip_),
                 std::max(1, view_height_dip_));
  return true;
}

bool SurfaceClientContext::GetScreenPoint(CefRefPtr<CefBrowser> browser,
                                          int viewX,
                                          int viewY,
                                          int& screenX,
                                          int& screenY) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  if (!has_screen_geometry_) {
    return false;
  }
  const double scale = std::max(0.0001, scale_factor_);
  screenX = FloorToInt(static_cast<double>(screen_left_px_) / scale) + viewX;
  screenY = FloorToInt(static_cast<double>(screen_top_px_) / scale) + viewY;
  return true;
}

bool SurfaceClientContext::GetScreenInfo(CefRefPtr<CefBrowser> browser,
                                         CefScreenInfo& screen_info) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  screen_info.device_scale_factor = static_cast<float>(scale_factor_);
  screen_info.depth = 32;
  screen_info.depth_per_component = 8;
  screen_info.is_monochrome = false;
  CefRect view_rect;
  GetViewRect(browser, view_rect);
  screen_info.rect = view_rect;
  screen_info.available_rect = screen_info.rect;
  return true;
}

void SurfaceClientContext::OnPopupShow(CefRefPtr<CefBrowser> browser,
                                       bool show) {
  CEF_REQUIRE_UI_THREAD();

  popup_compositor_.SetPopupVisible(show);
  CefRefPtr<CefBrowserHost> host = browser ? browser->GetHost() : nullptr;
  if (!show) {
    AppendPopupRectEvent(false);
    if (popup_compositor_.ComposeCurrent() && FrameTransportEnabled()) {
      frame_transport_->SendAcceleratedFrame(
          popup_compositor_.OutputSurface(), popup_compositor_.OutputWidth(),
          popup_compositor_.OutputHeight(), paint_count_);
    }
    if (host) {
      host->Invalidate(PET_VIEW);
    }
    return;
  }
  if (host && !popup_compositor_.HasViewLayer()) {
    host->Invalidate(PET_VIEW);
  }
}

void SurfaceClientContext::OnPopupSize(CefRefPtr<CefBrowser> browser,
                                       const CefRect& rect) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  popup_compositor_.SetPopupRectDip(rect.x, rect.y, rect.width, rect.height,
                                    scale_factor_);
  AppendPopupRectEvent(rect.width > 0 && rect.height > 0, rect);
  if (popup_compositor_.ComposeCurrent() && FrameTransportEnabled()) {
    frame_transport_->SendAcceleratedFrame(
        popup_compositor_.OutputSurface(), popup_compositor_.OutputWidth(),
        popup_compositor_.OutputHeight(), paint_count_);
  }
}

void SurfaceClientContext::OnPaint(
    CefRefPtr<CefBrowser> browser,
    CefRenderHandler::PaintElementType type,
    const CefRenderHandler::RectList& dirty_rects,
    const void* buffer,
    int width,
    int height) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  (void)dirty_rects;
  (void)buffer;
  ++paint_count_;
  if (paint_count_ == 1 && manager_) {
    manager_->AppendTimingEvent(
        surface_id_, "helper_first_paint",
        std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - start_time_)
            .count(),
        ObjectDetail({
            {"height", std::to_string(height)},
            {"paint_type", std::to_string(static_cast<int>(type))},
            {"width", std::to_string(width)},
        }));
  }
}

void SurfaceClientContext::OnImeCompositionRangeChanged(
    CefRefPtr<CefBrowser> browser,
    const CefRange& selected_range,
    const CefRenderHandler::RectList& character_bounds) {
  CEF_REQUIRE_UI_THREAD();

  // Range changes stay silent: they arrive per keystroke during IME input,
  // and an stderr line per change floods helper.log.
  (void)browser;
  (void)selected_range;
  if (!character_bounds.empty()) {
    const CefRect caret_rect =
        ImeCaretRectForBounds(ime_composition_caret_, character_bounds);
    const int caret_x = std::max(0, caret_rect.x);
    const int caret_y = std::max(0, caret_rect.y);
    const int caret_height = std::max(1, caret_rect.height);
    WriteBridgeEvent("ime_composition_rect," + std::to_string(caret_x) + "," +
                     std::to_string(caret_y) + ",1," +
                     std::to_string(caret_height));
  }
}

void SurfaceClientContext::OnAcceleratedPaint(
    CefRefPtr<CefBrowser> browser,
    CefRenderHandler::PaintElementType type,
    const CefRenderHandler::RectList& dirty_rects,
    const CefAcceleratedPaintInfo& info) {
  CEF_REQUIRE_UI_THREAD();

  (void)browser;
  (void)dirty_rects;
  // Keep the previous complete image and its popup base during capture resize.
  if (type == PET_VIEW && popup_compositor_.HasOutputFrame() &&
      nexus_web_helper::IsLetterboxedView(info)) {
    return;
  }
  ++paint_count_;

#if defined(OS_MAC)
  IOSurfaceRef surface =
      reinterpret_cast<IOSurfaceRef>(info.shared_texture_io_surface);
  const int width = surface ? static_cast<int>(IOSurfaceGetWidth(surface)) : 0;
  const int height =
      surface ? static_cast<int>(IOSurfaceGetHeight(surface)) : 0;
  if (paint_count_ == 1 && manager_) {
    manager_->AppendTimingEvent(
        surface_id_, "helper_first_paint",
        std::chrono::duration<double, std::milli>(
            std::chrono::steady_clock::now() - start_time_)
            .count(),
        ObjectDetail({
            {"height", std::to_string(height)},
            {"paint_type", std::to_string(static_cast<int>(type))},
            {"width", std::to_string(width)},
        }));
  }
  if (FrameTransportEnabled() && surface) {
    const MacOSPopupCompositor::Layer layer =
        type == PET_POPUP ? MacOSPopupCompositor::Layer::kPopup
                          : MacOSPopupCompositor::Layer::kView;
    if (popup_compositor_.UpdateLayer(layer, surface, width, height) &&
        popup_compositor_.HasOutputFrame()) {
      frame_transport_->SendAcceleratedFrame(
          popup_compositor_.OutputSurface(), popup_compositor_.OutputWidth(),
          popup_compositor_.OutputHeight(), paint_count_);
    }
  }
#endif
}

void SurfaceClientContext::WriteBridgeEvent(
    const std::string& encoded_payload) {
  CEF_REQUIRE_UI_THREAD();

  if (manager_) {
    manager_->WriteBridgeEvent(surface_id_, encoded_payload);
    return;
  }
}

void SurfaceClientContext::AppendWebUIEvent(
    const std::string& kind,
    const std::string& encoded_payload,
    const std::string& coalesce_key) {
  CEF_REQUIRE_UI_THREAD();

  if (manager_) {
    manager_->AppendWebUIEvent(surface_id_, kind, encoded_payload,
                               coalesce_key);
    return;
  }
}

void SurfaceClientContext::AppendBrowserStateEvent() {
  CEF_REQUIRE_UI_THREAD();

  AppendWebUIEvent("browser_state", browser_state_tracker_.EncodedPayload());
}

void SurfaceClientContext::AppendPopupRectEvent(bool visible,
                                               const CefRect& rect) {
  CEF_REQUIRE_UI_THREAD();

  if (!visible) {
    AppendWebUIEvent("popup_rect", "0");
    return;
  }
  AppendWebUIEvent("popup_rect",
                   "1," + std::to_string(rect.x) + "," +
                       std::to_string(rect.y) + "," +
                       std::to_string(rect.width) + "," +
                       std::to_string(rect.height));
}

void SurfaceClientContext::AppendDefaultCursorEvent() {
  AppendWebUIEvent("cursor", nexus_web_helper::EncodeDefaultCursorEvent());
}

bool SurfaceClientContext::FrameTransportEnabled() const {
  CEF_REQUIRE_UI_THREAD();

  return frame_transport_ && frame_transport_->FrameTransportEnabled();
}

FrameTransportCounters SurfaceClientContext::frame_transport_counters() const {
  return frame_transport_ ? frame_transport_->counters()
                          : FrameTransportCounters{};
}

SurfaceWebUICounters SurfaceClientContext::webui_counters() const {
  CEF_REQUIRE_UI_THREAD();

  return SurfaceWebUICounters{
      last_force_close_reason_,
      force_close_reason_counts_,
  };
}

void SurfaceClientContext::RequestClose(CefRefPtr<CefBrowser> browser,
                                        const char* reason) {
  CEF_REQUIRE_UI_THREAD();

  if (reason != nullptr) {
    // In-memory only: the reason is surfaced through the helper status JSON,
    // never written to disk from this hot path.
    last_force_close_reason_ = reason;
    ++force_close_reason_counts_[reason];
  }
  if (!close_requested_) {
    const std::string_view close_reason = reason ? reason : "page_closed";
    // Orderly control requests retire the page without manufacturing a fault.
    if (close_reason != "control_close_surface" &&
        close_reason != "control_reset_surfaces" && close_reason != "control_quit") {
      initialization_.Fail(std::string(close_reason));
    }
    close_requested_ = true;
    ClearContextIdentity();
    if (manager_) manager_->UpdateResourceIdentity(surface_id_, std::string(), std::string());
  }
  if (browser && !browser_close_scheduled_) {
    // CEF still initializes its platform delegate after OnAfterCreated returns.
    // CloseBrowser can synchronously destroy it, so close once outside callbacks.
    browser_close_scheduled_ = CefPostTask(TID_UI, base::BindOnce([](CefRefPtr<CefBrowser> target) {
      if (target->IsValid()) target->GetHost()->CloseBrowser(true);
    }, browser));
  }
}

bool SurfaceClientContext::HandleControlCommand(
    const ControlCommand& command) {
  CEF_REQUIRE_UI_THREAD();
  if (command.kind == ControlKind::kPageTranslation) return !close_requested_ && translation_.Submit(command.payload);
  if (command.kind == ControlKind::kPageData) return DeliverPageData(command);

  CefRefPtr<CefBrowser> browser = browser_;
  if (!browser) {
    return false;
  }
  if (has_screen_geometry_ && captured_pointer_synchronizer_.DeferMove(command)) {
    return true;
  }
  captured_pointer_synchronizer_.FlushBeforeCommand(
      browser, command, &width_, &height_, &scale_factor_);
  // GetViewRect reads these bound dimensions during WasResized itself.
  if (command.kind == ControlKind::kResizeSurface && command.has_resize_size) {
    view_width_dip_ = std::max(1, std::min(command.width, 4096));
    view_height_dip_ = std::max(1, std::min(command.height, 4096));
  }
  const InputDispatchResult result =
      DispatchSurfaceInput(browser, command, &width_, &height_,
                           &scale_factor_, &ime_composition_caret_);

  if (result.handled) {
    captured_pointer_synchronizer_.ObserveHandledCommand(command);
    if (command.kind == ControlKind::kPointerLeave) {
      AppendDefaultCursorEvent();
    }
    if (result.browser_state_changed) {
      browser_state_tracker_.RefreshFromBrowser(browser);
      AppendBrowserStateEvent();
    }
  }
  return result.handled;
}

bool SurfaceClientContext::DispatchDisplaySynchronizedPointerMove(int x_dip,
                                                                  int y_dip) {
  CEF_REQUIRE_UI_THREAD();

  return captured_pointer_synchronizer_.DispatchAtDisplayTick(
      browser_, x_dip, y_dip, &width_, &height_, &scale_factor_);
}

bool SurfaceClientContext::ApplyScreenGeometry(unsigned int geometry_sequence,
                                               int screen_left_px,
                                               int screen_top_px,
                                               int screen_right_px,
                                               int screen_bottom_px,
                                               int view_width_dip,
                                               int view_height_dip,
                                               double scale_factor) {
  CEF_REQUIRE_UI_THREAD();

  CefRefPtr<CefBrowser> browser = browser_;
  if (!browser || geometry_sequence == 0 ||
      screen_right_px <= screen_left_px ||
      screen_bottom_px <= screen_top_px || view_width_dip <= 0 ||
      view_height_dip <= 0 || scale_factor <= 0.0) {
    return false;
  }
  if (geometry_sequence <= geometry_sequence_) {
    return true;
  }
  const bool view_size_changed =
      (has_screen_geometry_ ? view_width_dip_ : width_) != view_width_dip ||
      (has_screen_geometry_ ? view_height_dip_ : height_) != view_height_dip;
  geometry_sequence_ = geometry_sequence;
  has_screen_geometry_ = true;
  screen_left_px_ = screen_left_px;
  screen_top_px_ = screen_top_px;
  screen_right_px_ = screen_right_px;
  screen_bottom_px_ = screen_bottom_px;
  view_width_dip_ = view_width_dip;
  view_height_dip_ = view_height_dip;
  scale_factor_ = std::max(0.0001, scale_factor);
  CefRefPtr<CefBrowserHost> host = browser->GetHost();
  if (host) {
    host->NotifyScreenInfoChanged();
    if (view_size_changed) {
      host->WasResized();
    }
  }
  return true;
}

void SurfaceClientContext::RequestCloseForManager(const char* reason) {
  CEF_REQUIRE_UI_THREAD();

  RequestClose(browser_, reason);
}
