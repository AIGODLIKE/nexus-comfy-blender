#include "common/runtime/local_page_handler.h"

#include <algorithm>
#include <cstdint>
#include <sstream>
#include <utility>

#include "common/runtime/local_page_mime.h"
#include "common/runtime/local_page_protocol.h"
#include "common/runtime/resource_scheme.h"
#include "common/runtime/resource_scheme_constants.h"
#include "common/surface/framework_local_url.h"

namespace nexus_web_resource_scheme {
namespace {

constexpr std::size_t kReadChunkBytes = 64 * 1024;

class LocalPageHandler final : public CefResourceHandler,
                               public CefResourceRequestHandler {
 public:
  LocalPageHandler(std::shared_ptr<const LocalOriginRegistry> registry,
                   std::string browser_state_key,
                   ResourceRequestResolver* resolver,
                   CefRefPtr<CefBrowser> browser,
                   CefRefPtr<CefFrame> frame,
                   RootConfinedFileOpener file_opener,
                   std::shared_ptr<const LocalPageMimeRules> mime_rules)
      : registry_(std::move(registry)),
        browser_state_key_(std::move(browser_state_key)),
        resolver_(resolver),
        browser_(browser),
        frame_(frame),
        file_opener_(std::move(file_opener)),
        mime_rules_(std::move(mime_rules)) {}

  ~LocalPageHandler() override = default;

  ReturnValue OnBeforeResourceLoad(CefRefPtr<CefBrowser>,
                                  CefRefPtr<CefFrame>,
                                  CefRefPtr<CefRequest> request,
                                  CefRefPtr<CefCallback>) override {
    // Own range processing completely. CEF otherwise skips again and keeps
    // the requested length even when our response clips the range at EOF.
    range_header_ = request->GetHeaderByName("Range").ToString();
    CefRequest::HeaderMap headers;
    request->GetHeaderMap(headers);
    for (auto it = headers.begin(); it != headers.end();) {
      auto name = it->first.ToString();
      std::transform(name.begin(), name.end(), name.begin(), [](char ch) {
        return ch >= 'A' && ch <= 'Z' ? static_cast<char>(ch + 'a' - 'A') : ch;
      });
      if (name == "range") it = headers.erase(it);
      else ++it;
    }
    request->SetHeaderMap(headers);
    return RV_CONTINUE;
  }

  CefRefPtr<CefResourceHandler> GetResourceHandler(
      CefRefPtr<CefBrowser>, CefRefPtr<CefFrame>, CefRefPtr<CefRequest>) override {
    return this;
  }

  bool Open(CefRefPtr<CefRequest> request,
            bool& handle_request,
            CefRefPtr<CefCallback> callback) override {
    (void)callback;
    handle_request = true;
    Prepare(request);
    return true;
  }

  void GetResponseHeaders(CefRefPtr<CefResponse> response,
                          int64_t& response_length,
                          CefString& redirectUrl) override {
    (void)redirectUrl;
    response->SetStatus(status_);
    response->SetStatusText(status_text_);
    response->SetMimeType(mime_);
    if (mime_rules_ && MimeUsesUtf8Charset(*mime_rules_, mime_)) {
      response->SetCharset("utf-8");
    }
    CefResponse::HeaderMap headers;
    if (status_ == 200 || status_ == 206) {
      headers.insert({"Cache-Control", "no-store"});
      headers.insert({"X-Content-Type-Options", "nosniff"});
      headers.insert({"Accept-Ranges", "bytes"});
      if (status_ == 206) {
        std::ostringstream content_range;
        content_range << "bytes " << range_start_ << "-" << range_end_ << "/"
                      << byte_length_;
        headers.insert({"Content-Range", content_range.str()});
        response_length = range_end_ - range_start_ + 1;
      } else {
        response_length = byte_length_;
      }
      if (!policy_.empty()) {
        headers.insert({"Content-Security-Policy", policy_});
      }
    } else if (status_ == 416) {
      std::ostringstream content_range;
      content_range << "bytes */" << byte_length_;
      headers.insert({"Content-Range", content_range.str()});
      response_length = 0;
    } else if (status_ == 405) {
      headers.insert({"Allow", "GET, HEAD"});
      response_length = 0;
    } else {
      response_length = 0;
    }
    response->SetHeaderMap(headers);
  }

  bool Read(void* data_out,
            int bytes_to_read,
            int& bytes_read,
            CefRefPtr<CefResourceReadCallback> callback) override {
    (void)callback;
    bytes_read = 0;
    if (bytes_to_read <= 0 || head_only_ || !file_ || !file_->IsValid()) {
      return false;
    }
    if (offset_ >= delivery_length_) {
      return false;
    }
    const std::size_t safe_to_read =
        std::min<std::size_t>(
            static_cast<std::size_t>(bytes_to_read),
            std::min<std::size_t>(kReadChunkBytes,
                                  delivery_length_ - offset_));
    std::size_t read_result = 0;
    if (!file_->Read(data_out, safe_to_read, &read_result)) {
      return false;
    }
    bytes_read = static_cast<int>(read_result);
    if (bytes_read <= 0) {
      return false;
    }
    offset_ += static_cast<std::size_t>(bytes_read);
    return true;
  }

  void Cancel() override { file_.reset(); }

 private:
  void Prepare(CefRefPtr<CefRequest> request) {
    if (!request || !mime_rules_) {
      return;
    }
    const std::string method = request->GetMethod().ToString();
    if (method != "GET" && method != "HEAD") {
      status_ = 405;
      status_text_ = "Method Not Allowed";
      mime_ = "text/plain";
      return;
    }
    head_only_ = method == "HEAD";
    const std::string url = request->GetURL().ToString();
    std::string host;
    std::string encoded_path;
    if (!nexus_web_helper::ParseLocalPageUrl(url, &host, &encoded_path)) {
      Reject();
      return;
    }
    std::string root_path;
    if (!registry_ || !registry_->ResolveRoot(host, &root_path)) {
      Reject();
      return;
    }
    if (!AuthorizeRequest(request, host)) {
      Reject();
      return;
    }
    std::string relative;
    if (!DecodeAndValidateLocalPagePath(encoded_path, &relative)) {
      Reject();
      return;
    }
    if (!file_opener_) {
      Reject();
      return;
    }
    std::unique_ptr<ResourceFile> file = file_opener_(root_path, relative);
    if (!file || !file->IsValid()) {
      Reject();
      return;
    }
    std::int64_t size = 0;
    if (!file->GetSize(&size) || size < 0) {
      Reject();
      return;
    }
    byte_length_ = size;
    mime_ = MimeForPath(*mime_rules_, relative, request->GetResourceType() == RT_MAIN_FRAME);
    if (request->GetResourceType() == RT_MAIN_FRAME) {
      policy_ = LocalPageContentSecurityPolicy();
    }
    range_start_ = 0;
    range_end_ = byte_length_ - 1;
    delivery_length_ = static_cast<std::size_t>(byte_length_);
    if (!range_header_.empty()) {
      std::int64_t range_start = 0;
      std::int64_t range_end = 0;
      if (!ParseSingleByteRange(range_header_, byte_length_, &range_start,
                                &range_end)) {
        status_ = 416;
        status_text_ = "Range Not Satisfiable";
        file_.reset();
        return;
      }
      if (range_start >= byte_length_) {
        status_ = 416;
        status_text_ = "Range Not Satisfiable";
        file_.reset();
        return;
      }
      range_start_ = range_start;
      range_end_ = std::min(range_end, byte_length_ - 1);
      delivery_length_ =
          static_cast<std::size_t>(range_end_ - range_start_ + 1);
      status_ = 206;
      status_text_ = "Partial Content";
    } else {
      status_ = 200;
      status_text_ = "OK";
    }
    if (range_start_ > 0 && !file->SeekTo(range_start_)) {
      status_ = 404;
      status_text_ = "Not Found";
      file_.reset();
      return;
    }
    file_ = std::move(file);
  }

  bool AuthorizeRequest(CefRefPtr<CefRequest> request,
                        const std::string& host) {
    if (!resolver_) {
      return false;
    }
    ResourceSurfaceIdentity identity;
    if (resolver_->ResolveBrowserIdentity(browser_, &identity)) {
      if (identity.browser_state_key != browser_state_key_ || !registry_ ||
          !registry_->HasSurface(host, identity.surface_id)) {
        return false;
      }
      if (request->GetResourceType() == RT_MAIN_FRAME) {
        return nexus_web_helper::IsSameFrameworkLocalDocument(
            identity.frame_url, request->GetURL().ToString());
      }
      return frame_ && frame_->IsMain() &&
             nexus_web_helper::IsSameFrameworkLocalDocument(
                 identity.frame_url, frame_->GetURL().ToString());
    }
    // Pre-registration window: only the initial main-frame document of a
    // surface created with this URL is authorized.
    if (request->GetResourceType() != RT_MAIN_FRAME) {
      return false;
    }
    return registry_->HasInitialUrl(host, request->GetURL().ToString());
  }

  void Reject() {
    status_ = 404;
    status_text_ = "Not Found";
    mime_ = "text/plain";
    file_.reset();
  }

  std::shared_ptr<const LocalOriginRegistry> registry_;
  std::string browser_state_key_;
  ResourceRequestResolver* resolver_ = nullptr;
  CefRefPtr<CefBrowser> browser_;
  CefRefPtr<CefFrame> frame_;
  RootConfinedFileOpener file_opener_;
  std::shared_ptr<const LocalPageMimeRules> mime_rules_;
  std::unique_ptr<ResourceFile> file_;
  std::string status_text_ = "Not Found";
  std::string mime_ = "text/plain";
  std::string policy_;
  std::string range_header_;
  std::int64_t byte_length_ = 0;
  std::int64_t range_start_ = 0;
  std::int64_t range_end_ = 0;
  std::size_t delivery_length_ = 0;
  std::size_t offset_ = 0;
  int status_ = 404;
  bool head_only_ = false;

  IMPLEMENT_REFCOUNTING(LocalPageHandler);
  DISALLOW_COPY_AND_ASSIGN(LocalPageHandler);
};

}  // namespace

CefRefPtr<CefResourceRequestHandler> CreateLocalPageRequestHandler(
    std::shared_ptr<const LocalOriginRegistry> registry,
    std::string browser_state_key,
    ResourceRequestResolver* resolver,
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    RootConfinedFileOpener file_opener,
    std::shared_ptr<const LocalPageMimeRules> mime_rules) {
  return new LocalPageHandler(std::move(registry),
                              std::move(browser_state_key), resolver, browser,
                              frame, std::move(file_opener), std::move(mime_rules));
}

}  // namespace nexus_web_resource_scheme
