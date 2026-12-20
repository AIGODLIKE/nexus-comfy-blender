#include "common/runtime/browser_state_store.h"

#include <utility>

#include "common/contract/browser_state_key.h"
#include "include/cef_request_context_handler.h"

BrowserStateStore::BrowserStateStore(BrowserStateStoreConfig config)
    : resource_store_(std::move(config.resource_store)),
      resource_resolver_(config.resource_resolver),
      cache_path_(std::move(config.cache_path)),
      ensure_directory_(std::move(config.ensure_directory)),
      local_origin_registry_(std::move(config.local_origin_registry)),
      local_page_opener_(std::move(config.local_page_opener)) {}

CefRefPtr<CefRequestContext> BrowserStateStore::RequestContextForBrowserState(
    const std::string& browser_state_key) {
  auto found = request_contexts_.find(browser_state_key);
  if (found != request_contexts_.end()) {
    ++request_context_ref_counts_[browser_state_key];
    return found->second;
  }

  if (!nexus_web_helper::IsValidBrowserStateKey(browser_state_key)) {
    return nullptr;
  }
  CefRequestContextSettings settings;
  // CEF keeps a request context in memory when its cache path is empty.
  if (browser_state_key.rfind("ephemeral/", 0) != 0) {
    const CefString cache_path = cache_path_ ? cache_path_(browser_state_key) : CefString();
    if (cache_path.empty() || !ensure_directory_ || !ensure_directory_(cache_path)) {
      return nullptr;
    }
    CefString(&settings.cache_path) = cache_path;
  }
  CefRefPtr<CefRequestContext> context = CefRequestContext::CreateContext(
      settings, CreateResourceContextHandler(
                    resource_store_, browser_state_key, resource_resolver_,
                    local_origin_registry_, local_page_opener_, local_page_mime_));
  if (!context) {
    return nullptr;
  }
  request_contexts_[browser_state_key] = context;
  request_context_ref_counts_[browser_state_key] = 1;
  return context;
}

bool BrowserStateStore::PublishLocalPageMime(
    std::shared_ptr<const nexus_web_resource_scheme::LocalPageMimeRules> rules) {
  return local_page_mime_->Publish(std::move(rules));
}

void BrowserStateStore::ReleaseBrowserState(
    const std::string& browser_state_key) {
  auto count = request_context_ref_counts_.find(browser_state_key);
  if (count == request_context_ref_counts_.end()) {
    return;
  }
  --count->second;
  if (count->second > 0) {
    return;
  }
  request_context_ref_counts_.erase(count);
  request_contexts_.erase(browser_state_key);
}
