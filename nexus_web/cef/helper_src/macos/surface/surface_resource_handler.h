#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_RESOURCE_HANDLER_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_RESOURCE_HANDLER_H_

#include "include/cef_resource_handler.h"
#include "include/cef_resource_request_handler.h"

class SurfaceResourceRequestHandler : public CefResourceRequestHandler {
 public:
  SurfaceResourceRequestHandler() = default;

  bool ShouldHandleRequest(CefRefPtr<CefBrowser> browser,
                           CefRefPtr<CefFrame> frame,
                           CefRefPtr<CefRequest> request,
                           bool is_navigation,
                           bool is_download,
                           const CefString& request_initiator,
                           bool& disable_default_handling);
  CefRefPtr<CefResourceHandler> GetResourceHandler(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefRefPtr<CefRequest> request) override;

 private:
  IMPLEMENT_REFCOUNTING(SurfaceResourceRequestHandler);
  DISALLOW_COPY_AND_ASSIGN(SurfaceResourceRequestHandler);
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_SURFACE_SURFACE_RESOURCE_HANDLER_H_
