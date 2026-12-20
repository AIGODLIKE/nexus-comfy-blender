#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_CLIENT_CONTEXT_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_CLIENT_CONTEXT_H_

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <map>
#include <string>

#include "include/cef_base.h"
#include "include/cef_browser.h"
#include "include/cef_frame.h"
#include "include/cef_display_handler.h"
#include "include/cef_process_message.h"
#include "include/cef_render_handler.h"
#include "common/surface/browser_state_tracker.h"
#include "common/surface/page_initialization.h"
#include "common/surface/page_translation.h"
#include "common/surface/webui_context.h"
#include "common/runtime/low_latency_demands.h"
#include "runtime/helper_runtime.h"
#include "surface/captured_pointer_synchronizer.h"
#include "surface/macos_frame_transport.h"
#include "surface/macos_popup_compositor.h"

struct ControlCommand;

// In-memory WebUI diagnostics for one surface: force-close reasons.
// Surfaced through the helper status JSON; never written to disk.
struct SurfaceWebUICounters {
  std::string last_force_close_reason;
  std::map<std::string, std::uint64_t> force_close_reasons;
};

class SurfaceClientContext : public CefBaseRefCounted {
 public:
  SurfaceClientContext(CefRefPtr<HelperRuntime> manager,
                       std::string surface_id,
                       std::string source_url,
                       int width,
                       int height,
                       FrameChannelConfig frame_channel,
                       double scale_factor);

  bool OnProcessMessageReceived(CefRefPtr<CefBrowser> browser,
                                CefRefPtr<CefFrame> frame,
                                CefProcessId source_process,
                                CefRefPtr<CefProcessMessage> message);
  void OnPageNavigation(CefRefPtr<CefBrowser> browser);
  void OnPageRendererTerminated(CefRefPtr<CefBrowser> browser);
  void OnAfterCreated(CefRefPtr<CefBrowser> browser);
  bool DoClose(CefRefPtr<CefBrowser> browser);
  void OnBeforeClose(CefRefPtr<CefBrowser> browser);
  void OnLoadEnd(CefRefPtr<CefBrowser> browser,
                 CefRefPtr<CefFrame> frame,
                 int http_status_code);
  void OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                            bool isLoading,
                            bool canGoBack,
                            bool canGoForward);
  void OnLoadError(CefRefPtr<CefBrowser> browser,
                   CefRefPtr<CefFrame> frame,
                   cef_errorcode_t error_code,
                   const CefString& error_text,
                   const CefString& failed_url);
  void OnAddressChange(CefRefPtr<CefBrowser> browser,
                       CefRefPtr<CefFrame> frame,
                       const CefString& url);
  void OnTitleChange(CefRefPtr<CefBrowser> browser, const CefString& title);
  bool OnCursorChange(CefRefPtr<CefBrowser> browser,
                      CefCursorHandle cursor,
                      cef_cursor_type_t type,
                      const CefCursorInfo& custom_cursor_info);

  void GetViewRect(CefRefPtr<CefBrowser> browser, CefRect& rect);
  bool GetRootScreenRect(CefRefPtr<CefBrowser> browser, CefRect& rect);
  bool GetScreenPoint(CefRefPtr<CefBrowser> browser,
                      int viewX,
                      int viewY,
                      int& screenX,
                      int& screenY);
  bool GetScreenInfo(CefRefPtr<CefBrowser> browser,
                     CefScreenInfo& screen_info);
  void OnPopupShow(CefRefPtr<CefBrowser> browser, bool show);
  void OnPopupSize(CefRefPtr<CefBrowser> browser, const CefRect& rect);
  void OnPaint(CefRefPtr<CefBrowser> browser,
               CefRenderHandler::PaintElementType type,
               const CefRenderHandler::RectList& dirty_rects,
               const void* buffer,
               int width,
               int height);
  void OnAcceleratedPaint(CefRefPtr<CefBrowser> browser,
                          CefRenderHandler::PaintElementType type,
                          const CefRenderHandler::RectList& dirty_rects,
                          const CefAcceleratedPaintInfo& info);
  void OnImeCompositionRangeChanged(
      CefRefPtr<CefBrowser> browser,
      const CefRange& selected_range,
      const CefRenderHandler::RectList& character_bounds);

  bool HandleControlCommand(const ControlCommand& command);
  bool DeliverPageData(const ControlCommand& command);
  bool DispatchDisplaySynchronizedPointerMove(int x_dip, int y_dip);
  bool ApplyScreenGeometry(unsigned int geometry_sequence,
                           int screen_left_px,
                           int screen_top_px,
                           int screen_right_px,
                           int screen_bottom_px,
                           int view_width_dip,
                           int view_height_dip,
                           double scale_factor);
  void RequestCloseForManager(const char* reason);
  FrameTransportCounters frame_transport_counters() const;
  SurfaceWebUICounters webui_counters() const;

 private:
  friend class HelperRuntime;

  nexus_web_helper::LowLatencyDemands page_operations_;

  bool FrameTransportEnabled() const;
  void RequestClose(CefRefPtr<CefBrowser> browser, const char* reason);
  void WriteBridgeEvent(const std::string& encoded_payload);
  nexus_web_helper::UpstreamWrite HandleNativeSelectMenuRequest(const std::string& encoded_payload);
  void CompleteNativeSelectMenu(const std::string& token, std::uint64_t sequence,
                                const NativeSelectMenuResult& result);
  void FlushNativeSelectResult();
  void AppendWebUIEvent(const std::string& kind,
                        const std::string& encoded_payload,
                        const std::string& coalesce_key = std::string());
  void AppendBrowserStateEvent();
  void AppendPopupRectEvent(bool visible, const CefRect& rect = CefRect());
  void AppendDefaultCursorEvent();
  bool HandleWebUIContextLifecycle(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefRefPtr<CefProcessMessage> message,
      const std::string& name);
  bool PublishWebUIContextLifecycle(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      const nexus_web_helper::WebUIContextProcessEvent& event,
      bool trusted, bool released);
  bool HandleWebUITextFocusProcessMessage(
      CefRefPtr<CefFrame> frame,
      CefProcessId source_process,
      CefRefPtr<CefProcessMessage> message);
  bool HandleWebUIProcessMessage(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefProcessId source_process,
      CefRefPtr<CefProcessMessage> message);
  bool BeginPageCommunication();
  bool AdmitPageContext(CefRefPtr<CefFrame> frame, const nexus_web_helper::WebUIContextIdentity& identity);
  nexus_web_helper::UpstreamWrite DispatchContextBoundWebUIMessage(
      CefRefPtr<CefFrame> frame, const nexus_web_helper::PageUpstreamMessage& message);
  void CheckPageInitializationDeadline(std::uint64_t generation, bool deferred);
  void ClearContextIdentity();

  CefRefPtr<HelperRuntime> manager_;
  nexus_web_helper::PageTranslation translation_;
  CefRefPtr<CefBrowser> browser_;
  const std::string surface_id_;
  const std::string source_url_;
  int width_;
  int height_;
  double scale_factor_;
  bool has_screen_geometry_ = false;
  unsigned int geometry_sequence_ = 0;
  int screen_left_px_ = 0;
  int screen_top_px_ = 0;
  int screen_right_px_ = 0;
  int screen_bottom_px_ = 0;
  int view_width_dip_ = 0;
  int view_height_dip_ = 0;
  const std::chrono::steady_clock::time_point start_time_;
  bool close_requested_ = false;
  bool browser_close_scheduled_ = false;
  std::string active_document_id_;
  std::string active_context_token_;
  bool active_context_trusted_ = false;
  bool native_select_active_ = false;
  std::uint64_t native_select_sequence_ = 0;
  std::string native_select_key_;
  std::string native_select_result_;
  std::int64_t native_select_deadline_ = 0;
  nexus_web_helper::PageInitialization initialization_;
  std::string last_force_close_reason_;
  std::map<std::string, std::uint64_t> force_close_reason_counts_;
  int paint_count_ = 0;
  int ime_composition_caret_ = 0;
  CapturedPointerSynchronizer captured_pointer_synchronizer_;
  BrowserStateTracker browser_state_tracker_;
  CefRefPtr<MacOSFrameTransport> frame_transport_;
  MacOSPopupCompositor popup_compositor_;

  IMPLEMENT_REFCOUNTING(SurfaceClientContext);
  DISALLOW_COPY_AND_ASSIGN(SurfaceClientContext);
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_CLIENT_CONTEXT_H_
