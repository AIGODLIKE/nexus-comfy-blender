#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "surface/cef_surface_client.h"

#include <cctype>
#include <string>
#include <utility>

#include "common/surface/framework_permission_policy.h"
#include "common/surface/local_document_resource.h"
#include "include/cef_parser.h"
#include "surface/surface_delegate.h"

namespace {

bool LocalFilePathFromUrl(const std::string& url, std::string& resolved_path) {
  CefURLParts parts;
  if (!CefParseURL(url, parts)) {
    return false;
  }
  if (CefString(&parts.scheme).ToString() != "file") {
    return false;
  }
  std::string path =
      CefURIDecode(CefString(&parts.path), true,
                   static_cast<cef_uri_unescape_rule_t>(
                       UU_NORMAL | UU_SPACES |
                       UU_URL_SPECIAL_CHARS_EXCEPT_PATH_SEPARATORS))
          .ToString();
  const std::string host = CefString(&parts.host).ToString();
  if (!host.empty() && host != "localhost") {
    resolved_path = "//" + host + path;
    return true;
  }
  if (path.size() >= 3 && path[0] == '/' &&
      std::isalpha(static_cast<unsigned char>(path[1])) && path[2] == ':') {
    path.erase(0, 1);
  }
  resolved_path = std::move(path);
  return true;
}

}  // namespace

SurfaceCefClient::SurfaceCefClient(SurfaceDelegate* manager,
                                   std::string surface_id)
    : manager_(manager), surface_id_(std::move(surface_id)),
      popups_(std::make_shared<nexus_web_helper::PopupBrowserOwner>(
          [manager](bool added) { manager->OnPopupActivity(added); })) {}

bool SurfaceCefClient::OnBeforePopup(
    CefRefPtr<CefBrowser> browser, CefRefPtr<CefFrame>, int popup_id,
    const CefString&, const CefString&, CefLifeSpanHandler::WindowOpenDisposition, bool,
    const CefPopupFeatures&, CefWindowInfo&, CefRefPtr<CefClient>& client,
    CefBrowserSettings&, CefRefPtr<CefDictionaryValue>& extra_info, bool*) {
  return nexus_web_helper::PreparePopupBrowser(
      popups_, browser->GetIdentifier(), popup_id, client, extra_info);
}

void SurfaceCefClient::OnBeforePopupAborted(CefRefPtr<CefBrowser> browser, int popup_id) {
  popups_->Retire({browser->GetIdentifier(), popup_id});
}

void SurfaceCefClient::OnAfterCreated(CefRefPtr<CefBrowser> browser) {
  if (manager_ != nullptr) {
    manager_->OnAfterCreatedForSurface(surface_id_, browser);
  }
}

void SurfaceCefClient::OnBeforeClose(CefRefPtr<CefBrowser> browser) {
  popups_->CloseAll();
  if (manager_ != nullptr) {
    manager_->OnBeforeClose(browser);
  }
}

void SurfaceCefClient::OnLoadEnd(CefRefPtr<CefBrowser> browser,
                                 CefRefPtr<CefFrame> frame,
                                 int http_status_code) {
  if (manager_ != nullptr) {
    manager_->OnLoadEnd(browser, frame, http_status_code);
  }
}

void SurfaceCefClient::OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                                            bool isLoading,
                                            bool canGoBack,
                                            bool canGoForward) {
  if (manager_ != nullptr) {
    manager_->OnLoadingStateChange(browser, isLoading, canGoBack,
                                   canGoForward);
  }
}

void SurfaceCefClient::OnLoadError(CefRefPtr<CefBrowser> browser,
                                   CefRefPtr<CefFrame> frame,
                                   ErrorCode error_code,
                                   const CefString& error_text,
                                   const CefString& failed_url) {
  if (manager_ != nullptr) {
    manager_->OnLoadError(browser, frame, error_code, error_text, failed_url);
  }
}

void SurfaceCefClient::OnAddressChange(CefRefPtr<CefBrowser> browser,
                                       CefRefPtr<CefFrame> frame,
                                       const CefString& url) {
  if (manager_ != nullptr) {
    manager_->OnAddressChange(browser, frame, url);
  }
}

void SurfaceCefClient::OnTitleChange(CefRefPtr<CefBrowser> browser,
                                     const CefString& title) {
  if (manager_ != nullptr) {
    manager_->OnTitleChange(browser, title);
  }
}

bool SurfaceCefClient::OnCursorChange(
    CefRefPtr<CefBrowser> browser,
    CefCursorHandle cursor,
    cef_cursor_type_t type,
    const CefCursorInfo& custom_cursor_info) {
  if (manager_ == nullptr) {
    return false;
  }
  return manager_->OnCursorChangeForSurface(
      surface_id_, browser, cursor, type, custom_cursor_info);
}

bool SurfaceCefClient::OnProcessMessageReceived(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  if (manager_ == nullptr) {
    return false;
  }
  return manager_->OnProcessMessageReceived(browser, frame, source_process,
                                            message);
}

bool SurfaceCefClient::OnShowPermissionPrompt(
    CefRefPtr<CefBrowser> browser,
    std::uint64_t prompt_id,
    const CefString& requesting_origin,
    std::uint32_t requested_permissions,
    CefRefPtr<CefPermissionPromptCallback> callback) {
  UNREFERENCED_PARAMETER(browser);
  UNREFERENCED_PARAMETER(prompt_id);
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

CefRefPtr<CefResourceRequestHandler>
SurfaceCefClient::GetResourceRequestHandler(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    bool is_navigation,
    bool is_download,
    const CefString& request_initiator,
    bool& disable_default_handling) {
  UNREFERENCED_PARAMETER(browser);
  UNREFERENCED_PARAMETER(request_initiator);
  disable_default_handling = false;
  if (!nexus_web_helper::ShouldHandleLocalDocumentRequest(
          frame, request, is_navigation, is_download, &LocalFilePathFromUrl)) {
    return nullptr;
  }
  return this;
}

CefRefPtr<CefResourceHandler> SurfaceCefClient::GetResourceHandler(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request) {
  UNREFERENCED_PARAMETER(browser);
  return nexus_web_helper::CreateLocalDocumentResourceHandler(
      frame, request, &LocalFilePathFromUrl);
}

void SurfaceCefClient::GetViewRect(CefRefPtr<CefBrowser> browser,
                                   CefRect& rect) {
  UNREFERENCED_PARAMETER(browser);
  if (manager_ != nullptr) {
    manager_->GetViewRectForSurface(surface_id_, rect);
  }
}

bool SurfaceCefClient::GetRootScreenRect(CefRefPtr<CefBrowser> browser,
                                         CefRect& rect) {
  UNREFERENCED_PARAMETER(browser);
  if (manager_ == nullptr) {
    return false;
  }
  return manager_->GetRootScreenRectForSurface(surface_id_, rect);
}

bool SurfaceCefClient::GetScreenPoint(CefRefPtr<CefBrowser> browser,
                                      int viewX,
                                      int viewY,
                                      int& screenX,
                                      int& screenY) {
  UNREFERENCED_PARAMETER(browser);
  if (manager_ == nullptr) {
    return false;
  }
  return manager_->GetScreenPointForSurface(surface_id_, viewX, viewY,
                                            screenX, screenY);
}

bool SurfaceCefClient::GetScreenInfo(CefRefPtr<CefBrowser> browser,
                                     CefScreenInfo& screen_info) {
  UNREFERENCED_PARAMETER(browser);
  if (manager_ == nullptr) {
    return false;
  }
  return manager_->GetScreenInfoForSurface(surface_id_, screen_info);
}

void SurfaceCefClient::OnPopupShow(CefRefPtr<CefBrowser> browser, bool show) {
  if (manager_ != nullptr) {
    manager_->OnPopupShow(browser, show);
  }
}

void SurfaceCefClient::OnPopupSize(CefRefPtr<CefBrowser> browser,
                                   const CefRect& rect) {
  if (manager_ != nullptr) {
    manager_->OnPopupSize(browser, rect);
  }
}

void SurfaceCefClient::OnPaint(CefRefPtr<CefBrowser> browser,
                               PaintElementType type,
                               const RectList& dirty_rects,
                               const void* buffer,
                               int width,
                               int height) {
  if (manager_ != nullptr) {
    manager_->OnPaint(browser, type, dirty_rects, buffer, width, height);
  }
}

void SurfaceCefClient::OnImeCompositionRangeChanged(
    CefRefPtr<CefBrowser> browser,
    const CefRange& selected_range,
    const RectList& character_bounds) {
  if (manager_ != nullptr) {
    manager_->OnImeCompositionRangeChanged(browser, selected_range,
                                           character_bounds);
  }
}

void SurfaceCefClient::OnAcceleratedPaint(
    CefRefPtr<CefBrowser> browser,
    PaintElementType type,
    const RectList& dirty_rects,
    const CefAcceleratedPaintInfo& info) {
  if (manager_ != nullptr) {
    manager_->OnAcceleratedPaint(browser, type, dirty_rects, info);
  }
}

void SurfaceCefClient::OnLoadStart(CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame, TransitionType transition_type) {
  // Only a committed navigation replaces the document. Cancellation before
  // commit must preserve the current context and its completed initialization.
  if (manager_ && frame && frame->IsMain())
    manager_->OnPageNavigation(browser);
}

void SurfaceCefClient::OnRenderProcessTerminated(CefRefPtr<CefBrowser> browser,
    TerminationStatus status, int error_code, const CefString& error_string) {
  if (manager_) manager_->OnPageRendererTerminated(browser);
}