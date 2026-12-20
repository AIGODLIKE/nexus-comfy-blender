#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_LOCAL_DOCUMENT_RESOURCE_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_LOCAL_DOCUMENT_RESOURCE_H_

#include <string>

#include "include/cef_frame.h"
#include "include/cef_request.h"
#include "include/cef_resource_handler.h"

namespace nexus_web_helper {

using LocalFilePathResolver = bool (*)(const std::string& url,
                                       std::string& path);

bool ShouldHandleLocalDocumentRequest(
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    bool is_navigation,
    bool is_download,
    LocalFilePathResolver path_resolver);

CefRefPtr<CefResourceHandler> CreateLocalDocumentResourceHandler(
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    LocalFilePathResolver path_resolver);

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_LOCAL_DOCUMENT_RESOURCE_H_
