#include "common/surface/local_document_resource.h"

#include <algorithm>
#include <cctype>
#include <string>

#include "include/cef_stream.h"
#include "include/wrapper/cef_stream_resource_handler.h"

namespace nexus_web_helper {
namespace {

// Local-page CSP for framework-hosted documents. `default-src 'none'` denies
// everything by default; every directive below is an explicit allow-list of
// what a local page legitimately needs. The less-obvious schemes are documented
// because a missing one surfaces only as an opaque page-side failure (e.g.
// "Failed to fetch" / "Could not load image") that is very hard to trace back
// to CSP:
//   - blob: on img/font/media/connect/worker -- pages routinely wrap in-memory
//     bytes as a blob: object URL (URL.createObjectURL) then load or fetch it.
//     A blob: URL is a same-process in-memory handle, not network egress, so it
//     is allowed anywhere a resource is consumed. Omitting it silently breaks
//     standard image/canvas libraries (tldraw, fabric, ...) that decode images
//     through blob:.
//   - worker-src file: blob: -- background threads spawned from a bundled local
//     script or an in-memory blob; workers inherit this document policy.
//   - 'wasm-unsafe-eval' on script-src -- lets WebAssembly modules (whose bytes
//     still come only from the script-src origins) compile and run. It is far
//     narrower than 'unsafe-eval' and does NOT enable JavaScript eval().
//   - http: / https: / ws: / wss: -- network egress is deliberately open. This
//     runtime hosts local plugin UI on the user's own machine, not untrusted
//     web content, and demo pages talk to loopback companion services
//     (e.g. http://127.0.0.1:<port>). CSP here exists to make resource-loading
//     failures predictable, not to firewall the network.
// Still closed: scripts get no 'unsafe-inline'/'unsafe-eval', and
// frame/object/base-uri/form-action stay 'none' (a local UI needs none of them).
constexpr const char* kLocalDocumentIsolationContentSecurityPolicy =
    "default-src 'none'; style-src file: http: https: 'unsafe-inline'; "
    "frame-src 'none'; object-src 'none'; base-uri 'none'; "
    "form-action 'none'; worker-src file: blob:; ";

constexpr const char* kLocalDocumentNetworkContentSecurityPolicy =
    "script-src file: http: https: 'wasm-unsafe-eval'; "
    "img-src file: data: blob: nexus-web: http: https:; "
    "font-src file: data: blob: nexus-web: http: https:; "
    "media-src file: data: blob: nexus-web: http: https:; "
    "connect-src file: data: blob: nexus-web: http: https: ws: wss:; ";

bool IsLocalHtmlDocumentPath(const std::string& path) {
  if (path.empty()) {
    return false;
  }
  const std::string::size_type separator = path.find_last_of("/\\");
  if (separator != std::string::npos && separator + 1 >= path.size()) {
    return false;
  }
  const std::string::size_type dot = path.find_last_of('.');
  if (dot == std::string::npos ||
      (separator != std::string::npos && dot < separator)) {
    return true;
  }
  std::string extension = dot + 1 < path.size() ? path.substr(dot + 1) : "";
  std::transform(extension.begin(), extension.end(), extension.begin(),
                 [](unsigned char ch) {
                   return static_cast<char>(std::tolower(ch));
                 });
  return extension.empty() || extension == "html" || extension == "htm" ||
         extension == "xhtml";
}

bool ResolveLocalHtmlDocumentPath(CefRefPtr<CefFrame> frame,
                                  CefRefPtr<CefRequest> request,
                                  LocalFilePathResolver path_resolver,
                                  std::string& path) {
  if (!frame || !frame->IsMain() || !request || path_resolver == nullptr) {
    return false;
  }
  if (!path_resolver(request->GetURL().ToString(), path)) {
    return false;
  }
  return IsLocalHtmlDocumentPath(path);
}

}  // namespace

bool ShouldHandleLocalDocumentRequest(
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    bool is_navigation,
    bool is_download,
    LocalFilePathResolver path_resolver) {
  if (!is_navigation || is_download) {
    return false;
  }
  std::string path;
  return ResolveLocalHtmlDocumentPath(frame, request, path_resolver, path);
}

CefRefPtr<CefResourceHandler> CreateLocalDocumentResourceHandler(
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefRequest> request,
    LocalFilePathResolver path_resolver) {
  std::string path;
  if (!ResolveLocalHtmlDocumentPath(frame, request, path_resolver, path)) {
    return nullptr;
  }
  CefRefPtr<CefStreamReader> stream = CefStreamReader::CreateForFile(path);
  if (!stream) {
    return nullptr;
  }
  CefResponse::HeaderMap headers;
  const std::string policy =
      std::string(kLocalDocumentIsolationContentSecurityPolicy) +
      kLocalDocumentNetworkContentSecurityPolicy;
  headers.insert(CefResponse::HeaderMap::value_type(
      "Content-Security-Policy", policy));
  return new CefStreamResourceHandler(200, "OK", "text/html", headers, stream);
}

}  // namespace nexus_web_helper
