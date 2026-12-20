#include "surface/cef_surface_client.h"

#include <utility>

#include "common/surface/framework_permission_policy.h"

CefSurfaceClient::CefSurfaceClient(CefRefPtr<HelperRuntime> manager,
                                   std::string surface_id,
                                   std::string source_url,
                                   int width,
                                   int height,
                                   FrameChannelConfig frame_channel,
                                   double scale_factor)
    : context_(new SurfaceClientContext(
          manager,
          std::move(surface_id),
          std::move(source_url),
          width,
          height,
          std::move(frame_channel),
          scale_factor)),
      life_span_handler_(new SurfaceLifeSpanHandler(context_,
          std::make_shared<nexus_web_helper::PopupBrowserOwner>(
              [manager](bool added) { manager->OnPopupActivity(added); }))),
      load_handler_(new SurfaceLoadHandler(context_)),
      display_handler_(new SurfaceDisplayHandler(context_)),
      resource_request_handler_(new SurfaceResourceRequestHandler()),
      request_handler_(new SurfaceRequestHandler(resource_request_handler_, context_)),
      render_handler_(new SurfaceRenderHandler(context_)) {
}

CefRefPtr<CefLifeSpanHandler> CefSurfaceClient::GetLifeSpanHandler() {
  return life_span_handler_;
}

CefRefPtr<CefLoadHandler> CefSurfaceClient::GetLoadHandler() {
  return load_handler_;
}

CefRefPtr<CefDisplayHandler> CefSurfaceClient::GetDisplayHandler() {
  return display_handler_;
}

CefRefPtr<CefRequestHandler> CefSurfaceClient::GetRequestHandler() {
  return request_handler_;
}

CefRefPtr<CefRenderHandler> CefSurfaceClient::GetRenderHandler() {
  return render_handler_;
}

bool CefSurfaceClient::OnShowPermissionPrompt(
    CefRefPtr<CefBrowser> browser,
    std::uint64_t prompt_id,
    const CefString& requesting_origin,
    std::uint32_t requested_permissions,
    CefRefPtr<CefPermissionPromptCallback> callback) {
  (void)browser;
  (void)prompt_id;
  if (!callback ||
      !nexus_web_helper::ShouldAcceptFrameworkLocalNetworkPermission(
          requesting_origin.ToString(), requested_permissions,
          CEF_PERMISSION_TYPE_LOCAL_NETWORK |
              CEF_PERMISSION_TYPE_LOOPBACK_NETWORK)) {
    return false;
  }
  callback->Continue(CEF_PERMISSION_RESULT_ACCEPT);
  return true;
}

bool CefSurfaceClient::OnProcessMessageReceived(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  if (!context_) {
    return false;
  }
  return context_->OnProcessMessageReceived(browser, frame, source_process,
                                            message);
}

bool CefSurfaceClient::HandleControlCommand(
    const ControlCommand& command) {
  if (!context_) {
    return false;
  }
  return context_->HandleControlCommand(command);
}

bool CefSurfaceClient::DispatchDisplaySynchronizedPointerMove(int x_dip,
                                                              int y_dip) {
  if (!context_) {
    return false;
  }
  return context_->DispatchDisplaySynchronizedPointerMove(x_dip, y_dip);
}

bool CefSurfaceClient::ApplyScreenGeometry(unsigned int geometry_sequence,
                                           int screen_left_px,
                                           int screen_top_px,
                                           int screen_right_px,
                                           int screen_bottom_px,
                                           int view_width_dip,
                                           int view_height_dip,
                                           double scale_factor) {
  if (!context_) {
    return false;
  }
  return context_->ApplyScreenGeometry(
      geometry_sequence, screen_left_px, screen_top_px, screen_right_px,
      screen_bottom_px, view_width_dip, view_height_dip, scale_factor);
}

void CefSurfaceClient::RequestCloseForManager(const char* reason) {
  if (context_) {
    context_->RequestCloseForManager(reason);
  }
}

FrameTransportCounters CefSurfaceClient::frame_transport_counters() const {
  return context_ ? context_->frame_transport_counters()
                  : FrameTransportCounters{};
}

SurfaceWebUICounters CefSurfaceClient::webui_counters() const {
  return context_ ? context_->webui_counters() : SurfaceWebUICounters{};
}
