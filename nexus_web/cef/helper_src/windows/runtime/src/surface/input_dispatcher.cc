#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "surface/input_dispatcher.h"

#include "common/contract/control_protocol.h"

namespace {

// Used on the CEF UI thread. Forced releases can arrive after Blender loses focus.
HKL g_host_keyboard_layout = nullptr;

// DevTools editing commands require an explicit W3C code. A logical editing
// letter can occupy a punctuation or digit position on another layout.
const char* EditDomCodeForScanCode(UINT scan) {
  static constexpr const char* codes[] = {
      "", "", "Digit1", "Digit2", "Digit3", "Digit4", "Digit5", "Digit6",
      "Digit7", "Digit8", "Digit9", "Digit0", "Minus", "Equal", "", "",
      "KeyQ", "KeyW", "KeyE", "KeyR", "KeyT", "KeyY", "KeyU", "KeyI",
      "KeyO", "KeyP", "BracketLeft", "BracketRight", "", "", "KeyA", "KeyS",
      "KeyD", "KeyF", "KeyG", "KeyH", "KeyJ", "KeyK", "KeyL", "Semicolon",
      "Quote", "Backquote", "", "Backslash", "KeyZ", "KeyX", "KeyC", "KeyV",
      "KeyB", "KeyN", "KeyM", "Comma", "Period", "Slash",
  };
  if (scan == 0x56) return "IntlBackslash";
  return scan < sizeof(codes) / sizeof(codes[0]) ? codes[scan] : "";
}

bool IsExtendedKey(nexus_web_helper::ProtocolKey key) {
  using nexus_web_helper::ProtocolKey;
  switch (key) {
    case ProtocolKey::kNumpadEnter:
    case ProtocolKey::kInsert:
    case ProtocolKey::kDelete:
    case ProtocolKey::kHome:
    case ProtocolKey::kEnd:
    case ProtocolKey::kPageUp:
    case ProtocolKey::kPageDown:
    case ProtocolKey::kLeft:
    case ProtocolKey::kRight:
    case ProtocolKey::kUp:
    case ProtocolKey::kDown:
      return true;
    default:
      return false;
  }
}

nexus_web_helper::PlatformKeyEvent ResolveWindowsKeyEvent(
    nexus_web_helper::ProtocolKey key,
    char lower_letter,
    int windows_key_code) {
  UINT scan = g_host_keyboard_layout
      ? MapVirtualKeyExW(static_cast<UINT>(windows_key_code), MAPVK_VK_TO_VSC_EX,
                         g_host_keyboard_layout)
      : 0;
  if (scan && IsExtendedKey(key)) {
    scan |= 0xe000;
  }
  return {static_cast<int>(scan), false, {},
          lower_letter ? EditDomCodeForScanCode(scan) : nullptr};
}

nexus_web_helper::CefInputDispatcher g_input_dispatcher(
    ResolveWindowsKeyEvent);

}  // namespace

nexus_web_helper::CefInputDispatcher& WindowsInputDispatcher(int host_pid) {
  DWORD foreground_pid = 0;
  const DWORD thread = GetWindowThreadProcessId(GetForegroundWindow(), &foreground_pid);
  if (thread && host_pid > 0 && foreground_pid == static_cast<DWORD>(host_pid)) {
    g_host_keyboard_layout = GetKeyboardLayout(thread);
  } else if (host_pid == 0) {
    g_host_keyboard_layout = GetKeyboardLayout(0);
  }
  return g_input_dispatcher;
}

cef_mouse_button_type_t MouseButton(int button) {
  if ((button & kNexusPointerButtonRight) != 0) {
    return MBT_RIGHT;
  }
  if ((button & kNexusPointerButtonMiddle) != 0) {
    return MBT_MIDDLE;
  }
  return MBT_LEFT;
}
