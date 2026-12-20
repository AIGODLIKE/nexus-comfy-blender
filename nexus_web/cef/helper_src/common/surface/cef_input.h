#ifndef NEXUS_WEB_HELPER_COMMON_SURFACE_CEF_INPUT_H_
#define NEXUS_WEB_HELPER_COMMON_SURFACE_CEF_INPUT_H_

#include <cstdint>
#include <string>

#include "include/cef_browser.h"

struct ControlCommand;

namespace nexus_web_helper {

enum class ProtocolKey {
  kUnknown,
  kLetter,
  kBackspace,
  kTab,
  kEnter,
  kSpace,
  kEscape,
  kDelete,
  kInsert,
  kLeft,
  kUp,
  kRight,
  kDown,
  kHome,
  kEnd,
  kPageUp,
  kPageDown,
  kDigit0,
  kDigit1,
  kDigit2,
  kDigit3,
  kDigit4,
  kDigit5,
  kDigit6,
  kDigit7,
  kDigit8,
  kDigit9,
  kNumpad0,
  kNumpad1,
  kNumpad2,
  kNumpad3,
  kNumpad4,
  kNumpad5,
  kNumpad6,
  kNumpad7,
  kNumpad8,
  kNumpad9,
  kNumpadEnter,
  kNumpadPeriod,
  kNumpadSlash,
  kNumpadAsterix,
  kNumpadMinus,
  kNumpadPlus,
  kComma,
  kPeriod,
  kSemiColon,
  kQuote,
  kAccentGrave,
  kMinus,
  kEqual,
  kLeftBracket,
  kRightBracket,
  kBackSlash,
  kSlash,
  kF1,
  kF2,
  kF3,
  kF4,
  kF5,
  kF6,
  kF7,
  kF8,
  kF9,
  kF10,
  kF11,
  kF12,
  kShiftLeft,
  kShiftRight,
  kControlLeft,
  kControlRight,
  kAltLeft,
  kAltRight,
  kMeta,
};

struct KeyEventCharacters {
  char16_t unmodified = 0;
  char16_t shifted = 0;
};

struct PlatformKeyEvent {
  int native_key_code = 0;
  bool overrides_characters = false;
  KeyEventCharacters characters;
  const char* edit_dom_code = nullptr;
};

using PlatformKeyResolver = PlatformKeyEvent (*)(ProtocolKey key,
                                                  char lower_letter,
                                                  int windows_key_code);

struct ImeCompositionResult {
  bool handled = false;
  int caret = 0;
};

int CefEventModifiersForCommand(const ControlCommand& command);

class CefInputDispatcher {
 public:
  // All dispatch methods are UI-thread-only. The dispatcher does not own
  // the browser or host instances.
  explicit CefInputDispatcher(PlatformKeyResolver platform_key_resolver);

  bool DispatchKeyDown(CefRefPtr<CefBrowser> browser,
                       const std::string& name,
                       std::uint32_t modifiers);
  bool DispatchKeyUp(CefRefPtr<CefBrowser> browser,
                     const std::string& name,
                     std::uint32_t modifiers);
  bool SendPlainText(CefRefPtr<CefBrowserHost> host, const std::string& text);
  bool CommitImeText(CefRefPtr<CefBrowserHost> host, const std::string& text);
  ImeCompositionResult SetImeComposition(CefRefPtr<CefBrowserHost> host,
                                         const std::string& text,
                                         bool has_selection,
                                         int selection_from,
                                         int selection_to);
  bool FinishImeComposition(CefRefPtr<CefBrowserHost> host);
  bool CancelImeComposition(CefRefPtr<CefBrowserHost> host);

 private:
  bool SendNamedKey(CefRefPtr<CefBrowserHost> host,
                    const std::string& name,
                    std::uint32_t modifiers,
                    bool is_key_up);

  PlatformKeyResolver platform_key_resolver_;
};

}  // namespace nexus_web_helper

#endif  // NEXUS_WEB_HELPER_COMMON_SURFACE_CEF_INPUT_H_
