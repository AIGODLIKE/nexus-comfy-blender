#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_CEF_SURFACE_CLIENT_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_CEF_SURFACE_CLIENT_H_

#include <string>

#include "include/cef_client.h"
#include "include/cef_permission_handler.h"
#include "runtime/helper_runtime.h"
#include "surface/surface_resource_handler.h"
#include "surface/surface_ui_handlers.h"

struct ControlCommand;

class CefSurfaceClient : public CefClient, public CefPermissionHandler {
 public:
  CefSurfaceClient(CefRefPtr<HelperRuntime> manager,
                   std::string surface_id,
                   std::string source_url,
                   int width,
                   int height,
                   FrameChannelConfig frame_channel,
                   double scale_factor);

  CefRefPtr<CefLifeSpanHandler> GetLifeSpanHandler() override;
  CefRefPtr<CefLoadHandler> GetLoadHandler() override;
  CefRefPtr<CefDisplayHandler> GetDisplayHandler() override;
  CefRefPtr<CefPermissionHandler> GetPermissionHandler() override {
    return this;
  }
  CefRefPtr<CefRequestHandler> GetRequestHandler() override;
  CefRefPtr<CefRenderHandler> GetRenderHandler() override;
  bool OnShowPermissionPrompt(
      CefRefPtr<CefBrowser> browser,
      std::uint64_t prompt_id,
      const CefString& requesting_origin,
      std::uint32_t requested_permissions,
      CefRefPtr<CefPermissionPromptCallback> callback) override;
  bool OnProcessMessageReceived(CefRefPtr<CefBrowser> browser,
                                CefRefPtr<CefFrame> frame,
                                CefProcessId source_process,
                                CefRefPtr<CefProcessMessage> message) override;

  CefRefPtr<SurfaceClientContext> context() const { return context_; }

  bool HandleControlCommand(const ControlCommand& command);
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
  CefRefPtr<SurfaceClientContext> context_;
  CefRefPtr<SurfaceLifeSpanHandler> life_span_handler_;
  CefRefPtr<SurfaceLoadHandler> load_handler_;
  CefRefPtr<SurfaceDisplayHandler> display_handler_;
  CefRefPtr<SurfaceResourceRequestHandler> resource_request_handler_;
  CefRefPtr<SurfaceRequestHandler> request_handler_;
  CefRefPtr<SurfaceRenderHandler> render_handler_;

  IMPLEMENT_REFCOUNTING(CefSurfaceClient);
  DISALLOW_COPY_AND_ASSIGN(CefSurfaceClient);
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_CEF_SURFACE_CLIENT_H_
