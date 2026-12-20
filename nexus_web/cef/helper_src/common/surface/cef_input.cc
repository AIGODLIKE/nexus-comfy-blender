#include "common/surface/cef_input.h"

#include <algorithm>
#include <string>
#include <vector>

#include "common/contract/control_protocol.h"
#include "include/cef_values.h"
#include "include/wrapper/cef_helpers.h"

namespace nexus_web_helper {
namespace {

struct KeyDefinition {
  const char* name;
  ProtocolKey key;
  int windows_key_code;
  KeyEventCharacters characters;
};

constexpr KeyDefinition kNamedKeys[] = {
    {"backspace", ProtocolKey::kBackspace, 0x08, {}},
    {"tab", ProtocolKey::kTab, 0x09, {}},
    {"enter", ProtocolKey::kEnter, 0x0D, {u'\r', u'\r'}},
    {"space", ProtocolKey::kSpace, 0x20, {u' ', u' '}},
    {"escape", ProtocolKey::kEscape, 0x1B, {}},
    {"delete", ProtocolKey::kDelete, 0x2E, {}},
    {"insert", ProtocolKey::kInsert, 0x2D, {}},
    {"left", ProtocolKey::kLeft, 0x25, {}},
    {"up", ProtocolKey::kUp, 0x26, {}},
    {"right", ProtocolKey::kRight, 0x27, {}},
    {"down", ProtocolKey::kDown, 0x28, {}},
    {"home", ProtocolKey::kHome, 0x24, {}},
    {"end", ProtocolKey::kEnd, 0x23, {}},
    {"page_up", ProtocolKey::kPageUp, 0x21, {}},
    {"page_down", ProtocolKey::kPageDown, 0x22, {}},
    {"0", ProtocolKey::kDigit0, 0x30, {u'0', u')'}},
    {"1", ProtocolKey::kDigit1, 0x31, {u'1', u'!'}},
    {"2", ProtocolKey::kDigit2, 0x32, {u'2', u'@'}},
    {"3", ProtocolKey::kDigit3, 0x33, {u'3', u'#'}},
    {"4", ProtocolKey::kDigit4, 0x34, {u'4', u'$'}},
    {"5", ProtocolKey::kDigit5, 0x35, {u'5', u'%'}},
    {"6", ProtocolKey::kDigit6, 0x36, {u'6', u'^'}},
    {"7", ProtocolKey::kDigit7, 0x37, {u'7', u'&'}},
    {"8", ProtocolKey::kDigit8, 0x38, {u'8', u'*'}},
    {"9", ProtocolKey::kDigit9, 0x39, {u'9', u'('}},
    {"numpad_0", ProtocolKey::kNumpad0, 0x60, {u'0', u'0'}},
    {"numpad_1", ProtocolKey::kNumpad1, 0x61, {u'1', u'1'}},
    {"numpad_2", ProtocolKey::kNumpad2, 0x62, {u'2', u'2'}},
    {"numpad_3", ProtocolKey::kNumpad3, 0x63, {u'3', u'3'}},
    {"numpad_4", ProtocolKey::kNumpad4, 0x64, {u'4', u'4'}},
    {"numpad_5", ProtocolKey::kNumpad5, 0x65, {u'5', u'5'}},
    {"numpad_6", ProtocolKey::kNumpad6, 0x66, {u'6', u'6'}},
    {"numpad_7", ProtocolKey::kNumpad7, 0x67, {u'7', u'7'}},
    {"numpad_8", ProtocolKey::kNumpad8, 0x68, {u'8', u'8'}},
    {"numpad_9", ProtocolKey::kNumpad9, 0x69, {u'9', u'9'}},
    {"numpad_enter", ProtocolKey::kNumpadEnter, 0x0D, {u'\r', u'\r'}},
    {"numpad_period", ProtocolKey::kNumpadPeriod, 0x6E, {u'.', u'.'}},
    {"numpad_slash", ProtocolKey::kNumpadSlash, 0x6F, {u'/', u'/'}},
    {"numpad_asterix", ProtocolKey::kNumpadAsterix, 0x6A, {u'*', u'*'}},
    {"numpad_minus", ProtocolKey::kNumpadMinus, 0x6D, {u'-', u'-'}},
    {"numpad_plus", ProtocolKey::kNumpadPlus, 0x6B, {u'+', u'+'}},
    {"comma", ProtocolKey::kComma, 0xBC, {u',', u'<'}},
    {"period", ProtocolKey::kPeriod, 0xBE, {u'.', u'>'}},
    {"semi_colon", ProtocolKey::kSemiColon, 0xBA, {u';', u':'}},
    {"quote", ProtocolKey::kQuote, 0xDE, {u'\'', u'"'}},
    {"accent_grave", ProtocolKey::kAccentGrave, 0xC0, {u'`', u'~'}},
    {"minus", ProtocolKey::kMinus, 0xBD, {u'-', u'_'}},
    {"equal", ProtocolKey::kEqual, 0xBB, {u'=', u'+'}},
    {"left_bracket", ProtocolKey::kLeftBracket, 0xDB, {u'[', u'{'}},
    {"right_bracket", ProtocolKey::kRightBracket, 0xDD, {u']', u'}'}},
    {"back_slash", ProtocolKey::kBackSlash, 0xDC, {u'\\', u'|'}},
    {"slash", ProtocolKey::kSlash, 0xBF, {u'/', u'?'}},
    {"f1", ProtocolKey::kF1, 0x70, {}},
    {"f2", ProtocolKey::kF2, 0x71, {}},
    {"f3", ProtocolKey::kF3, 0x72, {}},
    {"f4", ProtocolKey::kF4, 0x73, {}},
    {"f5", ProtocolKey::kF5, 0x74, {}},
    {"f6", ProtocolKey::kF6, 0x75, {}},
    {"f7", ProtocolKey::kF7, 0x76, {}},
    {"f8", ProtocolKey::kF8, 0x77, {}},
    {"f9", ProtocolKey::kF9, 0x78, {}},
    {"f10", ProtocolKey::kF10, 0x79, {}},
    {"f11", ProtocolKey::kF11, 0x7A, {}},
    {"f12", ProtocolKey::kF12, 0x7B, {}},
    {"shift_l", ProtocolKey::kShiftLeft, 0xA0, {}},
    {"shift_r", ProtocolKey::kShiftRight, 0xA1, {}},
    {"ctrl_l", ProtocolKey::kControlLeft, 0xA2, {}},
    {"ctrl_r", ProtocolKey::kControlRight, 0xA3, {}},
    {"alt_l", ProtocolKey::kAltLeft, 0xA4, {}},
    {"alt_r", ProtocolKey::kAltRight, 0xA5, {}},
    {"meta", ProtocolKey::kMeta, 0x5B, {}},
};

struct ResolvedKey {
  ProtocolKey key = ProtocolKey::kUnknown;
  char lower_letter = 0;
  int windows_key_code = 0;
  KeyEventCharacters characters;
};

ResolvedKey ResolveProtocolKey(const std::string& name) {
  if (name.size() == 1 && name[0] >= 'a' && name[0] <= 'z') {
    const char lower = name[0];
    return {ProtocolKey::kLetter, lower,
            static_cast<int>('A' + (lower - 'a')),
            {static_cast<char16_t>(lower),
             static_cast<char16_t>(lower - 'a' + 'A')}};
  }
  for (const auto& definition : kNamedKeys) {
    if (name == definition.name) {
      return {definition.key, 0, definition.windows_key_code,
              definition.characters};
    }
  }
  return {};
}

bool SendKeyboardEvent(CefRefPtr<CefBrowserHost> host,
                       cef_key_event_type_t type,
                       int windows_key_code,
                       int native_key_code,
                       std::uint32_t modifiers,
                       char16_t character,
                       char16_t unmodified_character,
                       const char* edit_command = nullptr,
                       const char* edit_dom_code = nullptr) {
  CefKeyEvent event;
  event.type = type;
  event.modifiers = modifiers;
  event.windows_key_code = windows_key_code;
  event.native_key_code = native_key_code;
  event.is_system_key = false;
  event.character = character;
  event.unmodified_character = unmodified_character;
  event.focus_on_editable_field = true;
  if (edit_command) {
    // Supply the default editing command with the key, inside the renderer.
    // A browser-side edit after its key ACK can overtake subsequent input.
    auto params = CefDictionaryValue::Create();
    params->SetString("type", "rawKeyDown");
    params->SetInt("windowsVirtualKeyCode", windows_key_code);
    params->SetInt("nativeVirtualKeyCode", native_key_code);
    params->SetString("code", edit_dom_code ? std::string(edit_dom_code)
                                           : std::string("Key") + static_cast<char>(windows_key_code));
    params->SetString("key", std::string(1, static_cast<char>(character)));
    // The DevTools modifier layout is Alt=1, Control=2, Meta=4, Shift=8.
    params->SetInt("modifiers", 4 | ((modifiers & EVENTFLAG_SHIFT_DOWN) ? 8 : 0));
    auto commands = CefListValue::Create();
    commands->SetString(0, edit_command);
    params->SetList("commands", commands);
    return host->ExecuteDevToolsMethod(0, "Input.dispatchKeyEvent", params) > 0;
  }
  host->SendKeyEvent(event);
  return true;
}

bool HasPrimaryOrAltModifier(std::uint32_t modifiers) {
  return (modifiers & (EVENTFLAG_CONTROL_DOWN | EVENTFLAG_COMMAND_DOWN |
                       EVENTFLAG_ALT_DOWN)) != 0;
}

bool IsHelperSuppliedCharKey(ProtocolKey key) {
  return key == ProtocolKey::kEnter || key == ProtocolKey::kNumpadEnter ||
         key == ProtocolKey::kSpace;
}

const char* BrowserEditCommandForKey(int windows_key_code,
                                     std::uint32_t modifiers) {
  if ((modifiers & EVENTFLAG_COMMAND_DOWN) == 0 ||
      (modifiers & (EVENTFLAG_CONTROL_DOWN | EVENTFLAG_ALT_DOWN)) != 0 ||
      ((modifiers & EVENTFLAG_SHIFT_DOWN) != 0 && windows_key_code != 'Z')) {
    return nullptr;
  }
  switch (windows_key_code) {
    case 'A': return "SelectAll";
    case 'C': return "Copy";
    case 'V': return "Paste";
    case 'X': return "Cut";
    case 'Y': return "Redo";
    case 'Z': return (modifiers & EVENTFLAG_SHIFT_DOWN) ? "Redo" : "Undo";
    default: return nullptr;
  }
}

}  // namespace

int CefEventModifiersForCommand(const ControlCommand& command) {
  int modifiers = 0;
  if ((command.modifiers & kNexusPointerModifierShift) != 0) {
    modifiers |= EVENTFLAG_SHIFT_DOWN;
  }
  if ((command.modifiers & kNexusPointerModifierControl) != 0) {
    modifiers |= EVENTFLAG_CONTROL_DOWN;
  }
  if ((command.modifiers & kNexusPointerModifierAlt) != 0) {
    modifiers |= EVENTFLAG_ALT_DOWN;
  }
  if ((command.modifiers & kNexusPointerModifierCommand) != 0) {
    modifiers |= EVENTFLAG_COMMAND_DOWN;
  }

  int buttons = command.buttons;
  if (command.kind == ControlKind::kPointerDown ||
      command.kind == ControlKind::kPointerUp ||
      command.kind == ControlKind::kPointerClick) {
    buttons |= command.button;
  }
  if ((buttons & kNexusPointerButtonLeft) != 0) {
    modifiers |= EVENTFLAG_LEFT_MOUSE_BUTTON;
  }
  if ((buttons & kNexusPointerButtonMiddle) != 0) {
    modifiers |= EVENTFLAG_MIDDLE_MOUSE_BUTTON;
  }
  if ((buttons & kNexusPointerButtonRight) != 0) {
    modifiers |= EVENTFLAG_RIGHT_MOUSE_BUTTON;
  }
  return modifiers;
}

CefInputDispatcher::CefInputDispatcher(
    PlatformKeyResolver platform_key_resolver)
    : platform_key_resolver_(platform_key_resolver) {}

bool CefInputDispatcher::DispatchKeyDown(CefRefPtr<CefBrowser> browser,
                                         const std::string& name,
                                         std::uint32_t modifiers) {
  CEF_REQUIRE_UI_THREAD();
  if (!browser || name.empty()) {
    return false;
  }
  CefRefPtr<CefBrowserHost> host = browser->GetHost();
  if (!host) {
    return false;
  }
  host->SetFocus(true);
  return SendNamedKey(host, name, modifiers, false);
}

bool CefInputDispatcher::DispatchKeyUp(CefRefPtr<CefBrowser> browser,
                                       const std::string& name,
                                       std::uint32_t modifiers) {
  CEF_REQUIRE_UI_THREAD();
  if (!browser || name.empty()) {
    return false;
  }
  CefRefPtr<CefBrowserHost> host = browser->GetHost();
  if (!host) {
    return false;
  }
  host->SetFocus(true);
  return SendNamedKey(host, name, modifiers, true);
}

bool CefInputDispatcher::SendPlainText(CefRefPtr<CefBrowserHost> host,
                                       const std::string& text) {
  CEF_REQUIRE_UI_THREAD();
  if (!host) {
    return false;
  }
  const std::u16string characters = CefString(text).ToString16();
  if (characters.empty()) {
    return false;
  }
  host->SetFocus(true);
  for (const char16_t character : characters) {
    SendKeyboardEvent(host, KEYEVENT_CHAR, static_cast<int>(character), 0, 0,
                      character, character);
  }
  return true;
}

bool CefInputDispatcher::CommitImeText(CefRefPtr<CefBrowserHost> host,
                                       const std::string& text) {
  CEF_REQUIRE_UI_THREAD();
  if (!host || text.empty()) {
    return false;
  }
  host->SetFocus(true);
  host->ImeCommitText(CefString(text), CefRange::InvalidRange(), 0);
  return true;
}

ImeCompositionResult CefInputDispatcher::SetImeComposition(
    CefRefPtr<CefBrowserHost> host,
    const std::string& text,
    bool has_selection,
    int selection_from,
    int selection_to) {
  CEF_REQUIRE_UI_THREAD();
  if (!host) {
    return {};
  }
  CefString cef_text(text);
  const int length = static_cast<int>(cef_text.ToString16().size());
  if (!has_selection) {
    selection_from = length;
    selection_to = length;
  }
  const int from = std::max(0, std::min(selection_from, length));
  const int to = std::max(0, std::min(selection_to, length));
  std::vector<CefCompositionUnderline> underlines;
  if (length > 0) {
    CefCompositionUnderline underline;
    underline.range = CefRange(0, static_cast<std::uint32_t>(length));
    underline.color = 0xFF000000;
    underline.background_color = 0;
    underline.thick = false;
    underline.style = CEF_CUS_SOLID;
    underlines.push_back(underline);
  }
  host->SetFocus(true);
  host->ImeSetComposition(
      cef_text, underlines, CefRange::InvalidRange(),
      CefRange(static_cast<std::uint32_t>(std::min(from, to)),
               static_cast<std::uint32_t>(std::max(from, to))));
  return {true, std::max(from, to)};
}

bool CefInputDispatcher::FinishImeComposition(
    CefRefPtr<CefBrowserHost> host) {
  CEF_REQUIRE_UI_THREAD();
  if (!host) {
    return false;
  }
  host->SetFocus(true);
  host->ImeFinishComposingText(false);
  return true;
}

bool CefInputDispatcher::CancelImeComposition(
    CefRefPtr<CefBrowserHost> host) {
  CEF_REQUIRE_UI_THREAD();
  if (!host) {
    return false;
  }
  host->SetFocus(true);
  host->ImeCancelComposition();
  return true;
}

bool CefInputDispatcher::SendNamedKey(CefRefPtr<CefBrowserHost> host,
                                      const std::string& name,
                                      std::uint32_t modifiers,
                                      bool is_key_up) {
  const ResolvedKey resolved = ResolveProtocolKey(name);
  if (resolved.windows_key_code == 0 || !platform_key_resolver_) {
    return false;
  }
  const PlatformKeyEvent platform = platform_key_resolver_(
      resolved.key, resolved.lower_letter, resolved.windows_key_code);
  const KeyEventCharacters characters =
      platform.overrides_characters ? platform.characters : resolved.characters;
  const bool shifted = (modifiers & EVENTFLAG_SHIFT_DOWN) != 0;
  const char16_t character =
      shifted ? characters.shifted : characters.unmodified;
  const char* edit_command = is_key_up ? nullptr :
      BrowserEditCommandForKey(resolved.windows_key_code, modifiers);
  if (!SendKeyboardEvent(host, is_key_up ? KEYEVENT_KEYUP : KEYEVENT_RAWKEYDOWN,
                         resolved.windows_key_code, platform.native_key_code,
                         modifiers, character, characters.unmodified, edit_command,
                         platform.edit_dom_code)) {
    return false;
  }
  if (!is_key_up && character != 0 && IsHelperSuppliedCharKey(resolved.key) &&
      !HasPrimaryOrAltModifier(modifiers)) {
    SendKeyboardEvent(host, KEYEVENT_CHAR, resolved.windows_key_code,
                      platform.native_key_code, modifiers, character,
                      characters.unmodified);
  }
  return true;
}

}  // namespace nexus_web_helper
