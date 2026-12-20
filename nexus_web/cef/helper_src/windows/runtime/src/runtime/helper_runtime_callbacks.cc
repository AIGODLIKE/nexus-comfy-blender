#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/helper_runtime.h"

#include <windows.h>

#include <algorithm>
#include <cmath>
#include <sstream>

#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "common/surface/accelerated_view.h"
#include "common/surface/webui_context.h"
#include "../../../../cursor_event_protocol.h"
#include "contract/scale_geometry.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"

namespace {

constexpr int kPopupCloseRefreshFastMs = 16;
constexpr int kPopupCloseRefreshSlowMs = 50;
constexpr int kResizeRefreshMs = 50;

int FloorToInt(double value) {
  return static_cast<int>(std::floor(value));
}

CefRect ScreenDipRectForSurface(const SurfaceState* surface) {
  const double scale = NormalizeScaleFactor(surface->scale_factor);
  const int left = FloorToInt(static_cast<double>(surface->screen_left_px) /
                              scale);
  const int top = FloorToInt(static_cast<double>(surface->screen_top_px) /
                             scale);
  const int width = std::max(1, surface->view_width_dip);
  const int height = std::max(1, surface->view_height_dip);
  return CefRect(left, top, width, height);
}

CefRect ImeCaretRectForSurface(const SurfaceState* surface,
                               const CefRenderHandler::RectList& bounds) {
  if (bounds.empty()) {
    return CefRect(0, 0, 1, 1);
  }
  const int caret = surface == nullptr
                        ? 0
                        : std::max(0, surface->ime_composition_caret);
  const int last_index = static_cast<int>(bounds.size()) - 1;
  const int rect_index = std::min(caret, last_index);
  const CefRect anchor = bounds[rect_index];
  if (caret <= 0) {
    return CefRect(anchor.x, anchor.y, 1, anchor.height);
  }
  if (caret <= last_index) {
    return CefRect(anchor.x, anchor.y, 1, anchor.height);
  }
  return CefRect(anchor.x + anchor.width, anchor.y, 1, anchor.height);
}

}  // namespace

void HelperRuntime::RefreshResizedView(SurfaceState& surface) {
  const auto generation = ++surface.resize_generation;
  surface.browser->GetHost()->Invalidate(PET_VIEW);
  // The first refresh can capture the previous size before the renderer commits.
  CefPostDelayedTask(
      TID_UI,
      base::BindOnce(
          [](CefRefPtr<HelperRuntime> runtime, CefRefPtr<CefBrowser> browser,
             unsigned int generation) {
            if (runtime->finished_ || !browser->IsValid()) {
              return;
            }
            const auto* current = runtime->SurfaceForBrowser(browser);
            if (current && current->resize_generation == generation &&
                !current->close_requested) {
              browser->GetHost()->Invalidate(PET_VIEW);
            }
          },
          CefRefPtr<HelperRuntime>(this), surface.browser, generation),
      kResizeRefreshMs);
}

void HelperRuntime::OnAfterCreated(CefRefPtr<CefBrowser> browser) {
  OnAfterCreatedForSurface(std::string(), browser);
}

void HelperRuntime::OnAfterCreatedForSurface(const std::string& surface_id,
                                             CefRefPtr<CefBrowser> browser) {
  SurfaceState* surface =
      surface_id.empty() ? nullptr : SurfaceForId(surface_id);
  if (surface == nullptr) {
    AppendLog("browser_created_without_surface");
    if (browser) {
      browser->GetHost()->CloseBrowser(true);
    }
    return;
  }
  surface->browser = browser;
  surface->browser_state_tracker.RefreshFromBrowser(browser);
  browser_surface_ids_[browser->GetIdentifier()] = surface->surface_id;
  resource_identities_.Register(
      browser->GetIdentifier(),
      ResourceSurfaceIdentity{surface->surface_id, std::string(), std::string(),
                              surface->browser_state_key, surface->url});
  AppendLog("browser_created: surface=" + surface->surface_id +
            " browser_state=" + surface->browser_state_key);
  CefRefPtr<CefBrowserHost> host = browser->GetHost();
  host->NotifyScreenInfoChanged();
  host->WasResized();
  if (surface->create_sequence > 0) {
    AppendControlAck(surface->create_sequence, surface->surface_id,
                     "create_surface", "ok", "surface created");
    surface->create_sequence = 0;
  }
  if (surface->close_requested) {
    host->CloseBrowser(true);
  } else {
    OnPageNavigation(browser);
  }
}

void HelperRuntime::OnBeforeClose(CefRefPtr<CefBrowser> browser) {
  if (auto* surface = SurfaceForBrowser(browser)) surface->translation.Close();
  const bool removed = RemoveSurfaceForBrowser(browser, "browser_closed");
  if (!removed) {
    AppendLog("browser_closed_without_surface");
  }
  if (frame_service_.terminal()) {
    AppendLog("frame_resource_terminal_on_close");
    Finish("frame_resource_terminal", false);
    return;
  }
  MaybeQuitMessageLoop();
}

void HelperRuntime::OnLoadEnd(CefRefPtr<CefBrowser> browser,
                              CefRefPtr<CefFrame> frame,
                              int http_status_code) {
  if (frame && frame->IsMain()) {
    SurfaceState* surface = SurfaceForBrowser(browser);
    if (surface != nullptr) {
      surface->translation.Loaded(browser, surface->source_url,
          [this, id = surface->surface_id](const std::string& payload) {
            return AppendWebUIEvent(id, "page_translation", payload);
          });
      surface->load_end_count += 1;
      surface->last_http_status = http_status_code;
    }
    load_end_count_ += 1;
    last_http_status_ = http_status_code;
    AppendLog("load_end");
    browser->GetHost()->WasResized();
  }
}

void HelperRuntime::OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                                         bool isLoading,
                                         bool canGoBack,
                                         bool canGoForward) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return;
  }
  surface->browser_state_tracker.SetLoadingState(browser, isLoading,
                                                 canGoBack, canGoForward);
  if (isLoading) {
    AppendWebUIEvent(
        surface->surface_id, "cursor",
        nexus_web_helper::EncodeDefaultCursorEvent());
  }
  AppendBrowserStateEvent(surface);
}

void HelperRuntime::OnTitleChange(CefRefPtr<CefBrowser> browser,
                                  const CefString& title) {
  constexpr char kBridgeTitlePrefix[] = "NEXUS_BRIDGE:";
  const std::string value = title.ToString();
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return;
  }
  if (value.rfind(kBridgeTitlePrefix, 0) == 0) {
    AppendBridgeEvent(surface->surface_id,
                      value.substr(sizeof(kBridgeTitlePrefix) - 1));
    return;
  }
  surface->browser_state_tracker.SetTitle(value);
  surface->browser_state_tracker.RefreshFromBrowser(browser);
  AppendBrowserStateEvent(surface);
}

bool HelperRuntime::OnCursorChangeForSurface(
    const std::string& surface_id,
    CefRefPtr<CefBrowser> browser,
    CefCursorHandle cursor,
    cef_cursor_type_t type,
    const CefCursorInfo& custom_cursor_info) {
  UNREFERENCED_PARAMETER(cursor);
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr || !surface->browser || !browser ||
      !surface->browser->IsSame(browser)) {
    return false;
  }
  if (!nexus_web_helper::IsLocalWebUIFrameUrl(surface->url)) {
    return false;
  }
  AppendWebUIEvent(
      surface_id, "cursor",
      nexus_web_helper::EncodeCursorEvent(type, &custom_cursor_info));
  return true;
}

void HelperRuntime::OnLoadError(CefRefPtr<CefBrowser> browser,
                                CefRefPtr<CefFrame> frame,
                                CefLoadHandler::ErrorCode error_code,
                                const CefString& /*error_text*/,
                                const CefString& failed_url) {
  if (!frame || !frame->IsMain() || error_code == ERR_ABORTED) {
    return;
  }
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface != nullptr) {
    surface->load_error_count += 1;
    surface->url = failed_url.ToString();
    surface->browser_state_tracker.SetLoadingState(
        browser, false, browser ? browser->CanGoBack() : false,
        browser ? browser->CanGoForward() : false);
    surface->browser_state_tracker.SetUrl(surface->url);
    AppendBrowserStateEvent(surface);
  }
  load_error_count_ += 1;
  last_error_ = "load_error " + std::to_string(static_cast<int>(error_code));
  AppendLog(last_error_);
}

void HelperRuntime::OnAddressChange(CefRefPtr<CefBrowser> browser,
                                    CefRefPtr<CefFrame> frame,
                                    const CefString& url) {
  if (!frame || !frame->IsMain()) {
    return;
  }
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return;
  }
  surface->url = url.ToString();
  if (!nexus_web_helper::IsLocalWebUIFrameUrl(surface->url)) {
    AppendWebUIEvent(
        surface->surface_id, "cursor",
        nexus_web_helper::EncodeDefaultCursorEvent());
  }
  surface->browser_state_tracker.RefreshFromBrowser(browser);
  surface->browser_state_tracker.SetUrl(surface->url);
  AppendBrowserStateEvent(surface);
}

void HelperRuntime::GetViewRect(CefRefPtr<CefBrowser> browser, CefRect& rect) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    rect = CefRect(0, 0, 1, 1);
    return;
  }
  if (surface->has_screen_geometry) {
    rect = ScreenDipRectForSurface(surface);
    return;
  }
  rect = CefRect(0, 0, surface->width, surface->height);
}

bool HelperRuntime::GetRootScreenRect(CefRefPtr<CefBrowser> browser,
                                      CefRect& rect) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr || !surface->has_screen_geometry) {
    return false;
  }
  rect = ScreenDipRectForSurface(surface);
  return true;
}

void HelperRuntime::GetViewRectForSurface(const std::string& surface_id,
                                          CefRect& rect) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr) {
    rect = CefRect(0, 0, 1, 1);
    return;
  }
  if (surface->has_screen_geometry) {
    rect = ScreenDipRectForSurface(surface);
    return;
  }
  rect = CefRect(0, 0, surface->width, surface->height);
}

bool HelperRuntime::GetRootScreenRectForSurface(
    const std::string& surface_id,
    CefRect& rect) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr || !surface->has_screen_geometry) {
    return false;
  }
  rect = ScreenDipRectForSurface(surface);
  return true;
}

bool HelperRuntime::GetScreenPoint(CefRefPtr<CefBrowser> browser,
                                   int viewX,
                                   int viewY,
                                   int& screenX,
                                   int& screenY) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr || !surface->has_screen_geometry) {
    return false;
  }
  const double scale = NormalizeScaleFactor(surface->scale_factor);
  screenX = surface->screen_left_px +
            FloorToInt(static_cast<double>(viewX) * scale);
  screenY = surface->screen_top_px +
            FloorToInt(static_cast<double>(viewY) * scale);
  return true;
}

bool HelperRuntime::GetScreenPointForSurface(const std::string& surface_id,
                                             int viewX,
                                             int viewY,
                                             int& screenX,
                                             int& screenY) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr || !surface->has_screen_geometry) {
    return false;
  }
  const double scale = NormalizeScaleFactor(surface->scale_factor);
  screenX = surface->screen_left_px +
            FloorToInt(static_cast<double>(viewX) * scale);
  screenY = surface->screen_top_px +
            FloorToInt(static_cast<double>(viewY) * scale);
  return true;
}

bool HelperRuntime::GetScreenInfo(CefRefPtr<CefBrowser> browser,
                                  CefScreenInfo& screen_info) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return false;
  }
  FillScreenInfo(surface, screen_info);
  return true;
}

bool HelperRuntime::GetScreenInfoForSurface(const std::string& surface_id,
                                            CefScreenInfo& screen_info) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr) {
    return false;
  }
  FillScreenInfo(surface, screen_info);
  return true;
}

void HelperRuntime::OnPopupShow(CefRefPtr<CefBrowser> browser, bool show) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return;
  }
  surface->popup_visible = show;
  unsigned int close_generation = surface->popup_close_generation;
  if (!show) {
    close_generation = ++surface->popup_close_generation;
    surface->has_popup_rect = false;
  }
  frame_service_.SetPopupVisible(surface->surface_id, show);
  if (!show) {
    AppendPopupRectEvent(surface, false);
    const bool create_named = options_.enable_named_shared_texture &&
                              options_.host_pid > 0 &&
                              surface->frame_shared_memory != nullptr;
    const FramePublish frame = frame_service_.ComposeCurrentFrameForSurface(
        surface->surface_id, create_named, options_.host_pid);
    if (frame.ok) {
      surface->accelerated_count += 1;
      accelerated_count_ += 1;
      copy_success_count_ += 1;
      PublishFrameToHost(surface, frame);
    }
  } else if (surface->has_popup_rect) {
    AppendPopupRectEvent(surface, true);
  }
  CefRefPtr<CefBrowserHost> host = browser ? browser->GetHost() : nullptr;
  if (host) {
    host->Invalidate(PET_VIEW);
  }
  if (!show) {
    const std::string surface_id = surface->surface_id;
    CefPostDelayedTask(
        TID_UI,
        base::BindOnce(&HelperRuntime::RefreshClosedPopupFrame,
                       CefRefPtr<HelperRuntime>(this), surface_id,
                       close_generation),
        kPopupCloseRefreshFastMs);
    CefPostDelayedTask(
        TID_UI,
        base::BindOnce(&HelperRuntime::RefreshClosedPopupFrame,
                       CefRefPtr<HelperRuntime>(this), surface_id,
                       close_generation),
        kPopupCloseRefreshSlowMs);
  }
}

void HelperRuntime::RefreshClosedPopupFrame(const std::string& surface_id,
                                            unsigned int generation) {
  if (finished_) {
    return;
  }
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr || surface->popup_visible ||
      surface->popup_close_generation != generation) {
    return;
  }
  frame_service_.SetPopupVisible(surface_id, false);
  CefRefPtr<CefBrowserHost> host =
      surface->browser ? surface->browser->GetHost() : nullptr;
  if (host) {
    host->Invalidate(PET_VIEW);
  }
  const bool create_named = options_.enable_named_shared_texture &&
                            options_.host_pid > 0 &&
                            surface->frame_shared_memory != nullptr;
  const FramePublish frame = frame_service_.ComposeCurrentFrameForSurface(
      surface_id, create_named, options_.host_pid);
  if (frame.ok) {
    surface->accelerated_count += 1;
    accelerated_count_ += 1;
    copy_success_count_ += 1;
    PublishFrameToHost(surface, frame);
  }
}

void HelperRuntime::OnPopupSize(CefRefPtr<CefBrowser> browser,
                                const CefRect& rect) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return;
  }
  surface->popup_rect = rect;
  surface->has_popup_rect = rect.width > 0 && rect.height > 0;
  if (surface->has_popup_rect) {
    const double scale = NormalizeScaleFactor(surface->scale_factor);
    const int x = static_cast<int>(
        std::lround(static_cast<double>(rect.x) * scale));
    const int y = static_cast<int>(
        std::lround(static_cast<double>(rect.y) * scale));
    frame_service_.SetPopupRect(
        surface->surface_id, x, y, ExpectedBackingDimension(rect.width, scale),
        ExpectedBackingDimension(rect.height, scale));
  } else {
    frame_service_.SetPopupRect(surface->surface_id, 0, 0, 0, 0);
  }
  AppendPopupRectEvent(surface, surface->popup_visible &&
                                    surface->has_popup_rect);
  const bool create_named = options_.enable_named_shared_texture &&
                            options_.host_pid > 0 &&
                            surface->frame_shared_memory != nullptr;
  const FramePublish frame = frame_service_.ComposeCurrentFrameForSurface(
      surface->surface_id, create_named, options_.host_pid);
  if (frame.ok) {
    surface->accelerated_count += 1;
    accelerated_count_ += 1;
    copy_success_count_ += 1;
    PublishFrameToHost(surface, frame);
  }
}

void HelperRuntime::FillScreenInfo(SurfaceState* surface,
                                   CefScreenInfo& screen_info) {
  surface->screen_info_count += 1;
  screen_info.device_scale_factor =
      static_cast<float>(NormalizeScaleFactor(surface->scale_factor));
  screen_info.depth = 32;
  screen_info.depth_per_component = 8;
  screen_info.is_monochrome = false;
  screen_info.rect = surface->has_screen_geometry
                         ? ScreenDipRectForSurface(surface)
                         : CefRect(0, 0, surface->width, surface->height);
  screen_info.available_rect = screen_info.rect;
  if (surface->screen_info_count <= 4) {
    AppendLog("screen_info: scale=" +
              std::to_string(surface->scale_factor) + " rect=" +
              std::to_string(surface->width) + "x" +
              std::to_string(surface->height) + " expected_pixels=" +
              std::to_string(ExpectedViewFrameDimension(
                  surface->width, surface->scale_factor)) +
              "x" +
              std::to_string(ExpectedViewFrameDimension(
                  surface->height, surface->scale_factor)));
  }
}

void HelperRuntime::OnPaint(CefRefPtr<CefBrowser> browser,
                            CefRenderHandler::PaintElementType type,
                            const CefRenderHandler::RectList& dirty_rects,
                            const void* buffer,
                            int width,
                            int height) {
  UNREFERENCED_PARAMETER(type);
  UNREFERENCED_PARAMETER(dirty_rects);
  UNREFERENCED_PARAMETER(buffer);
  UNREFERENCED_PARAMETER(width);
  UNREFERENCED_PARAMETER(height);
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface != nullptr) {
    surface->paint_count += 1;
  }
  paint_count_ += 1;
  if (paint_count_ <= 3) {
    AppendLog("on_paint fallback");
  }
}

void HelperRuntime::OnImeCompositionRangeChanged(
    CefRefPtr<CefBrowser> browser,
    const CefRange& selected_range,
    const CefRenderHandler::RectList& character_bounds) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return;
  }
  if (character_bounds.empty()) {
    return;
  }

  const CefRect caret_rect = ImeCaretRectForSurface(surface, character_bounds);
  const int caret_x = std::max(0, caret_rect.x);
  const int caret_y = std::max(0, caret_rect.y);
  const int caret_height = std::max(1, caret_rect.height);
  surface->ime_rect_count += 1;
  if (surface->ime_rect_count <= 12) {
    AppendLog("ime_rect: surface=" + surface->surface_id +
              " caret=" + std::to_string(surface->ime_composition_caret) +
              " selected=" + std::to_string(selected_range.from) + ":" +
              std::to_string(selected_range.to) +
              " bounds=" + std::to_string(character_bounds.size()) +
              " rect=" + std::to_string(caret_x) + "," +
              std::to_string(caret_y) + ",1," +
              std::to_string(caret_height));
  }
  AppendBridgeEvent(surface->surface_id,
                    "ime_composition_rect," + std::to_string(caret_x) + "," +
                        std::to_string(caret_y) + ",1," +
                        std::to_string(caret_height));
}

void HelperRuntime::OnAcceleratedPaint(
    CefRefPtr<CefBrowser> browser,
    CefRenderHandler::PaintElementType type,
    const CefRenderHandler::RectList& dirty_rects,
    const CefAcceleratedPaintInfo& info) {
  if (finished_) {
    return;
  }
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    AppendLog("accelerated_paint_without_surface");
    return;
  }
  // During resize Chromium can center the new page inside an old-size
  // capture. Keep the last complete view (also used by popup composition).
  if (type == PET_VIEW && surface->resize_generation != 0 &&
      nexus_web_helper::IsLetterboxedView(info)) {
    return;
  }

  last_dirty_rect_count_ = static_cast<int>(dirty_rects.size());
  accelerated_count_ += 1;
  surface->accelerated_count += 1;
  saw_shared_handle_ = info.shared_texture_handle != nullptr;
  last_cef_format_ = static_cast<int>(info.format);
  last_capture_counter_ = info.extra.has_capture_counter ? info.extra.capture_counter : 0;
  surface->last_capture_counter = last_capture_counter_;

  bool copied = false;
  const bool create_named = options_.enable_named_shared_texture &&
                            options_.host_pid > 0 &&
                            surface->frame_shared_memory != nullptr;
  const FramePublish frame =
      type == PET_POPUP
          ? frame_service_.CopyCefPopupFrameForSurface(
                surface->surface_id, info.shared_texture_handle, create_named,
                options_.host_pid)
          : frame_service_.CopyCefFrameForSurface(
                surface->surface_id, info.shared_texture_handle, create_named,
                options_.host_pid);
  if (frame.ok) {
    // A popup repaint may reuse the previous main texture at the same size.
    // Only a complete main frame can acknowledge the current resize.
    if (type == PET_VIEW && surface->awaiting_resized_view &&
        frame.width == ExpectedViewFrameDimension(surface->width, surface->scale_factor) &&
        frame.height == ExpectedViewFrameDimension(surface->height, surface->scale_factor)) {
      surface->awaiting_resized_view = false;
    }
    copied = true;
    copy_success_count_ += 1;
    PublishFrameToHost(surface, frame);
  } else {
    copy_fail_count_ += 1;
    if (frame_service_.terminal()) {
      AppendLog("frame_resource_terminal");
      Finish("frame_resource_terminal", false);
      return;
    }
  }

  if (surface->accelerated_count <= 3) {
    std::ostringstream line;
    line << "surface=" << surface->surface_id
         << " frame=" << surface->accelerated_count
         << " copy=" << (copied ? "ok" : "fail")
         << " import=skipped"
         << " hr=" << HResultHex(frame_service_.diagnostics().last_copy_hr);
    AppendLog(line.str());
  }

}
