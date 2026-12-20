#ifndef NEXUS_WEB_UI_RUNTIME_SURFACE_DELEGATE_H_
#define NEXUS_WEB_UI_RUNTIME_SURFACE_DELEGATE_H_

#include <string>

#include "include/cef_browser.h"
#include "include/cef_client.h"
#include "include/cef_frame.h"
#include "include/cef_render_handler.h"

class SurfaceDelegate {
 public:
  virtual void OnPopupActivity(bool added) = 0;
  virtual void OnAfterCreatedForSurface(const std::string& surface_id,
                                        CefRefPtr<CefBrowser> browser) = 0;
  virtual void OnPageNavigation(CefRefPtr<CefBrowser> browser) = 0;
  virtual void OnPageRendererTerminated(CefRefPtr<CefBrowser> browser) = 0;
  virtual void OnBeforeClose(CefRefPtr<CefBrowser> browser) = 0;
  virtual void OnLoadEnd(CefRefPtr<CefBrowser> browser,
                         CefRefPtr<CefFrame> frame,
                         int http_status_code) = 0;
  virtual void OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                                    bool isLoading,
                                    bool canGoBack,
                                    bool canGoForward) = 0;
  virtual void OnLoadError(CefRefPtr<CefBrowser> browser,
                           CefRefPtr<CefFrame> frame,
                           cef_errorcode_t error_code,
                           const CefString& error_text,
                           const CefString& failed_url) = 0;
  virtual void OnAddressChange(CefRefPtr<CefBrowser> browser,
                               CefRefPtr<CefFrame> frame,
                               const CefString& url) = 0;
  virtual void OnTitleChange(CefRefPtr<CefBrowser> browser,
                             const CefString& title) = 0;
  virtual bool OnCursorChangeForSurface(
      const std::string& surface_id,
      CefRefPtr<CefBrowser> browser,
      CefCursorHandle cursor,
      cef_cursor_type_t type,
      const CefCursorInfo& custom_cursor_info) = 0;
  virtual bool OnProcessMessageReceived(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefProcessId source_process,
      CefRefPtr<CefProcessMessage> message) = 0;
  virtual void GetViewRectForSurface(const std::string& surface_id,
                                     CefRect& rect) = 0;
  virtual bool GetRootScreenRectForSurface(const std::string& surface_id,
                                           CefRect& rect) = 0;
  virtual bool GetScreenPointForSurface(const std::string& surface_id,
                                        int viewX,
                                        int viewY,
                                        int& screenX,
                                        int& screenY) = 0;
  virtual bool GetScreenInfoForSurface(const std::string& surface_id,
                                       CefScreenInfo& screen_info) = 0;
  virtual void OnPopupShow(CefRefPtr<CefBrowser> browser, bool show) = 0;
  virtual void OnPopupSize(CefRefPtr<CefBrowser> browser,
                           const CefRect& rect) = 0;
  virtual void OnPaint(CefRefPtr<CefBrowser> browser,
                       CefRenderHandler::PaintElementType type,
                       const CefRenderHandler::RectList& dirty_rects,
                       const void* buffer,
                       int width,
                       int height) = 0;
  virtual void OnImeCompositionRangeChanged(
      CefRefPtr<CefBrowser> browser,
      const CefRange& selected_range,
      const CefRenderHandler::RectList& character_bounds) = 0;
  virtual void OnAcceleratedPaint(
      CefRefPtr<CefBrowser> browser,
      CefRenderHandler::PaintElementType type,
      const CefRenderHandler::RectList& dirty_rects,
      const CefAcceleratedPaintInfo& info) = 0;

 protected:
  virtual ~SurfaceDelegate() = default;
};

#endif  // NEXUS_WEB_UI_RUNTIME_SURFACE_DELEGATE_H_
