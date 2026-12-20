#include "surface/surface_resource_handler.h"

#include <string>

#include "common/surface/local_document_resource.h"
#include "include/cef_parser.h"
#include "include/wrapper/cef_helpers.h"

namespace {

bool LocalFilePathFromUrl(const std::string& url, std::string& path) {
  CefURLParts parts;
  if (!CefParseURL(url, parts)) {
    return false;
  }
  if (CefString(&parts.scheme).ToString() != "file") {
    return false;
  }
  path = CefURIDecode(
             CefString(&parts.path), true,
             static_cast<cef_uri_unescape_rule_t>(
                 UU_NORMAL | UU_SPACES |
                 UU_URL_SPECIAL_CHARS_EXCEPT_PATH_SEPARATORS))
             .ToString();
  return true;
}

}  // namespace

bool SurfaceResourceRequestHandler::ShouldHandleRequest(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    bool is_navigation,
    bool is_download,
    const CefString& request_initiator,
    bool& disable_default_handling) {
  CEF_REQUIRE_IO_THREAD();

  (void)browser;
  (void)request_initiator;
  disable_default_handling = false;
  return nexus_web_helper::ShouldHandleLocalDocumentRequest(
      frame, request, is_navigation, is_download, &LocalFilePathFromUrl);
}

CefRefPtr<CefResourceHandler>
SurfaceResourceRequestHandler::GetResourceHandler(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request) {
  CEF_REQUIRE_IO_THREAD();

  (void)browser;
  return nexus_web_helper::CreateLocalDocumentResourceHandler(
      frame, request, &LocalFilePathFromUrl);
}
