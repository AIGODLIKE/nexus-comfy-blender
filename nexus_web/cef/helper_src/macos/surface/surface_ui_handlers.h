#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_UI_HANDLERS_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_UI_HANDLERS_H_

#include "include/cef_display_handler.h"
#include "include/cef_life_span_handler.h"
#include "include/cef_load_handler.h"
#include "include/cef_render_handler.h"
#include "include/cef_request_handler.h"
#include "surface/surface_client_context.h"
#include "surface/surface_resource_handler.h"
#include "common/surface/popup_browser.h"

class SurfaceLifeSpanHandler : public CefLifeSpanHandler {
 public:
  SurfaceLifeSpanHandler(CefRefPtr<SurfaceClientContext> context,
                        std::shared_ptr<nexus_web_helper::PopupBrowserOwner> popups);

  bool OnBeforePopup(CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame> frame,
      int popup_id, const CefString& target_url, const CefString& target_frame_name,
      WindowOpenDisposition target_disposition, bool user_gesture,
      const CefPopupFeatures& popup_features, CefWindowInfo& window_info,
      CefRefPtr<CefClient>& client, CefBrowserSettings& settings,
      CefRefPtr<CefDictionaryValue>& extra_info, bool* no_javascript_access) override;
  void OnBeforePopupAborted(CefRefPtr<CefBrowser> browser, int popup_id) override;

  void OnAfterCreated(CefRefPtr<CefBrowser> browser) override;
  bool DoClose(CefRefPtr<CefBrowser> browser) override;
  void OnBeforeClose(CefRefPtr<CefBrowser> browser) override;

 private:
  CefRefPtr<SurfaceClientContext> context_;
  std::shared_ptr<nexus_web_helper::PopupBrowserOwner> popups_;

  IMPLEMENT_REFCOUNTING(SurfaceLifeSpanHandler);
  DISALLOW_COPY_AND_ASSIGN(SurfaceLifeSpanHandler);
};

class SurfaceLoadHandler : public CefLoadHandler {
 public:
  explicit SurfaceLoadHandler(CefRefPtr<SurfaceClientContext> context);

  void OnLoadStart(CefRefPtr<CefBrowser> browser,
                   CefRefPtr<CefFrame> frame,
                   TransitionType transition_type) override;
  void OnLoadEnd(CefRefPtr<CefBrowser> browser,
                 CefRefPtr<CefFrame> frame,
                 int http_status_code) override;
  void OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                            bool isLoading,
                            bool canGoBack,
                            bool canGoForward) override;
  void OnLoadError(CefRefPtr<CefBrowser> browser,
                   CefRefPtr<CefFrame> frame,
                   ErrorCode error_code,
                   const CefString& error_text,
                   const CefString& failed_url) override;

 private:
  CefRefPtr<SurfaceClientContext> context_;

  IMPLEMENT_REFCOUNTING(SurfaceLoadHandler);
  DISALLOW_COPY_AND_ASSIGN(SurfaceLoadHandler);
};

class SurfaceDisplayHandler : public CefDisplayHandler {
 public:
  explicit SurfaceDisplayHandler(CefRefPtr<SurfaceClientContext> context);

  void OnAddressChange(CefRefPtr<CefBrowser> browser,
                       CefRefPtr<CefFrame> frame,
                       const CefString& url) override;
  void OnTitleChange(CefRefPtr<CefBrowser> browser,
                     const CefString& title) override;
  bool OnCursorChange(CefRefPtr<CefBrowser> browser,
                      CefCursorHandle cursor,
                      cef_cursor_type_t type,
                      const CefCursorInfo& custom_cursor_info) override;
 private:
  CefRefPtr<SurfaceClientContext> context_;

  IMPLEMENT_REFCOUNTING(SurfaceDisplayHandler);
  DISALLOW_COPY_AND_ASSIGN(SurfaceDisplayHandler);
};

class SurfaceRequestHandler : public CefRequestHandler {
 public:
  explicit SurfaceRequestHandler(
      CefRefPtr<SurfaceResourceRequestHandler> resource_request_handler,
      CefRefPtr<SurfaceClientContext> context);

  void OnRenderProcessTerminated(CefRefPtr<CefBrowser> browser,
                                 TerminationStatus status, int error_code,
                                 const CefString& error_string) override;

  CefRefPtr<CefResourceRequestHandler> GetResourceRequestHandler(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefRefPtr<CefRequest> request,
      bool is_navigation,
      bool is_download,
      const CefString& request_initiator,
      bool& disable_default_handling) override;

 private:
  CefRefPtr<SurfaceResourceRequestHandler> resource_request_handler_;
  CefRefPtr<SurfaceClientContext> context_;

  IMPLEMENT_REFCOUNTING(SurfaceRequestHandler);
  DISALLOW_COPY_AND_ASSIGN(SurfaceRequestHandler);
};

class SurfaceRenderHandler : public CefRenderHandler {
 public:
  explicit SurfaceRenderHandler(CefRefPtr<SurfaceClientContext> context);

  void GetViewRect(CefRefPtr<CefBrowser> browser, CefRect& rect) override;
  bool GetRootScreenRect(CefRefPtr<CefBrowser> browser,
                         CefRect& rect) override;
  bool GetScreenPoint(CefRefPtr<CefBrowser> browser,
                      int viewX,
                      int viewY,
                      int& screenX,
                      int& screenY) override;
  bool GetScreenInfo(CefRefPtr<CefBrowser> browser,
                     CefScreenInfo& screen_info) override;
  void OnPopupShow(CefRefPtr<CefBrowser> browser, bool show) override;
  void OnPopupSize(CefRefPtr<CefBrowser> browser,
                   const CefRect& rect) override;
  void OnPaint(CefRefPtr<CefBrowser> browser,
               PaintElementType type,
               const RectList& dirty_rects,
               const void* buffer,
               int width,
               int height) override;
  void OnAcceleratedPaint(CefRefPtr<CefBrowser> browser,
                          PaintElementType type,
                          const RectList& dirty_rects,
                          const CefAcceleratedPaintInfo& info) override;
  void OnImeCompositionRangeChanged(CefRefPtr<CefBrowser> browser,
                                    const CefRange& selected_range,
                                    const RectList& character_bounds) override;

 private:
  CefRefPtr<SurfaceClientContext> context_;

  IMPLEMENT_REFCOUNTING(SurfaceRenderHandler);
  DISALLOW_COPY_AND_ASSIGN(SurfaceRenderHandler);
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_UI_HANDLERS_H_
