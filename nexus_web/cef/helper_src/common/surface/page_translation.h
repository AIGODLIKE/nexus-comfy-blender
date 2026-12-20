#pragma once

#include <functional>
#include <string>

#include "include/cef_browser.h"
#include "include/cef_devtools_message_observer.h"
#include "include/cef_registration.h"

namespace nexus_web_helper {

class TranslationObserver;

class PageTranslation {
 public:
  using Deliver = std::function<bool(const std::string&)>;

  PageTranslation();
  ~PageTranslation();
  PageTranslation(const PageTranslation&) = delete;
  PageTranslation& operator=(const PageTranslation&) = delete;
  PageTranslation(PageTranslation&&) noexcept;
  PageTranslation& operator=(PageTranslation&&) noexcept;

  void Loaded(CefRefPtr<CefBrowser> browser, const std::string& source, Deliver deliver);
  bool Submit(const std::string& payload);
  void Close();

 private:
  CefRefPtr<CefRegistration> registration_;
  CefRefPtr<TranslationObserver> observer_;
};

}  // namespace nexus_web_helper
