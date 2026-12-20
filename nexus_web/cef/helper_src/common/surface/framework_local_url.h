#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_FRAMEWORK_LOCAL_URL_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_FRAMEWORK_LOCAL_URL_H_

#include <string>

namespace nexus_web_helper {

// Framework-local document URL identity: scheme, normalized (lowercase) host,
// and path, with query and fragment ignored. Shared by every trust decision
// that previously scattered `scheme == "file"` checks across the platforms.
struct FrameworkLocalDocumentKey {
  std::string scheme;
  std::string host;
  std::string path;
};

// Returns whether |host| matches the strict virtual localhost origin contract
// (`local-<32 lowercase hex>.<32 lowercase hex>.localhost`).
bool IsFrameworkLocalOriginHost(const std::string& host);

// Returns whether |origin| is exactly a framework-owned virtual localhost
// origin (`http://<strict-local-origin-host>`), optionally followed by the
// canonical root slash emitted by Chromium, with no other path, port, or
// userinfo.
bool IsFrameworkLocalOrigin(const std::string& origin);

// Parses a framework-local document URL. Accepts legacy `file` pages and
// `http://<local_origin>/...` local pages; capability URLs, remote
// pages, and unknown schemes are never local documents.
bool ParseFrameworkLocalDocumentUrl(const std::string& url,
                                    FrameworkLocalDocumentKey* key);

// True when |url| is a legacy file page or a virtual localhost page.
bool IsFrameworkLocalUrl(const std::string& url);

// Returns whether both URLs resolve to the same framework-local document
// (same scheme, host, and path; query and fragment ignored).
bool IsSameFrameworkLocalDocument(const std::string& left,
                                  const std::string& right);

// Parses a virtual localhost page URL into its (lowercase) host and raw path.
// Query and fragment are ignored: they never participate in file addressing.
// Returns false for non-framework hosts and malformed URLs. Pure string
// parsing shared by the platforms and the common tests; it does not require a
// running CEF runtime.
bool ParseLocalPageUrl(const std::string& url,
                       std::string* host,
                       std::string* path);

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_FRAMEWORK_LOCAL_URL_H_
