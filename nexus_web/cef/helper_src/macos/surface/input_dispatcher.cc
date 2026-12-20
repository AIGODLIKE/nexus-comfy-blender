#include "surface/input_dispatcher.h"

#include <algorithm>
#include <cstdint>
#include <string>

#include "common/contract/base64.h"
#include "common/surface/cef_input.h"
#include "contract/event_protocol.h"
#include "include/cef_frame.h"
#include "surface/key_code_table.h"
#include "surface/main_frame_script.h"

namespace {

nexus_web_helper::CefInputDispatcher g_input_dispatcher(ResolveMacKeyEvent);

std::string CanonicalMacKeyName(const std::string& name) {
  // "return" stays as an alias of "enter" for backward tolerance with older
  // callers; the wire protocol itself only ever sends "enter".
  if (name == "return") {
    return "enter";
  }
  if (name == "esc") {
    return "escape";
  }
  return name;
}

cef_mouse_button_type_t CefMouseButtonForCommand(
    const ControlCommand& command) {
  if ((command.button & kNexusPointerButtonMiddle) != 0) {
    return MBT_MIDDLE;
  }
  if ((command.button & kNexusPointerButtonRight) != 0) {
    return MBT_RIGHT;
  }
  return MBT_LEFT;
}

bool HandleScriptInput(CefRefPtr<CefBrowser> browser,
                       const ControlCommand& command) {
  if (command.payload.empty()) {
    return false;
  }
  std::string script = DecodeBase64String(command.payload);
  return ExecuteMainFrameScript(browser, script);
}

bool HandleBrowserInput(CefRefPtr<CefBrowser> browser,
                        const ControlCommand& command) {
  if (!browser) {
    return false;
  }
  if (command.kind == ControlKind::kBrowserNavigate) {
    CefRefPtr<CefFrame> frame = browser->GetMainFrame();
    if (!frame || command.url.empty()) {
      return false;
    }
    frame->LoadURL(command.url);
    return true;
  }
  if (command.kind == ControlKind::kBrowserBack) {
    if (browser->CanGoBack()) {
      browser->GoBack();
    }
    return true;
  }
  if (command.kind == ControlKind::kBrowserForward) {
    if (browser->CanGoForward()) {
      browser->GoForward();
    }
    return true;
  }
  if (command.kind == ControlKind::kBrowserReload) {
    browser->Reload();
    return true;
  }
  if (command.kind == ControlKind::kBrowserReloadIgnoreCache) {
    browser->ReloadIgnoreCache();
    return true;
  }
  if (command.kind == ControlKind::kBrowserStop) {
    browser->StopLoad();
    return true;
  }
  return false;
}

bool HandleTextInput(CefRefPtr<CefBrowser> browser,
                     const ControlCommand& command,
                     int* ime_composition_caret) {
  if (!browser) {
    return false;
  }

  CefRefPtr<CefBrowserHost> host = browser->GetHost();
  if (!host) {
    return false;
  }

  if (command.kind == ControlKind::kImeFinish) {
    if (ime_composition_caret) {
      *ime_composition_caret = 0;
    }
    return g_input_dispatcher.FinishImeComposition(host);
  }

  if (command.kind == ControlKind::kImeCancel) {
    if (ime_composition_caret) {
      *ime_composition_caret = 0;
    }
    return g_input_dispatcher.CancelImeComposition(host);
  }

  if (command.kind == ControlKind::kKeyDown) {
    if (command.payload.empty()) {
      return false;
    }
    const uint32_t modifiers =
        static_cast<uint32_t>(
            nexus_web_helper::CefEventModifiersForCommand(command));
    return g_input_dispatcher.DispatchKeyDown(
        browser, CanonicalMacKeyName(command.payload), modifiers);
  }

  if (command.kind == ControlKind::kKeyUp) {
    if (command.payload.empty()) {
      return false;
    }
    const uint32_t modifiers =
        static_cast<uint32_t>(
            nexus_web_helper::CefEventModifiersForCommand(command));
    return g_input_dispatcher.DispatchKeyUp(
        browser, CanonicalMacKeyName(command.payload), modifiers);
  }

  if (command.payload.empty()) {
    return false;
  }

  const std::string text = DecodeBase64String(command.payload);
  if (command.kind == ControlKind::kImeSetBase64) {
    const nexus_web_helper::ImeCompositionResult result =
        g_input_dispatcher.SetImeComposition(
            host, text, command.has_selection, command.selection_from,
            command.selection_to);
    if (ime_composition_caret) {
      *ime_composition_caret = result.caret;
    }
    return result.handled;
  }

  if (ime_composition_caret) {
    *ime_composition_caret = 0;
  }
  if (command.kind == ControlKind::kTextBase64) {
    return g_input_dispatcher.SendPlainText(host, text);
  }
  if (command.kind == ControlKind::kImeCommitBase64) {
    return g_input_dispatcher.CommitImeText(host, text);
  }
  return false;
}

bool HandleResizeInput(CefRefPtr<CefBrowserHost> host,
                       const ControlCommand& command,
                       int* width,
                       int* height,
                       double* scale_factor) {
  if (!command.has_resize_size || !width || !height) {
    return false;
  }

  int new_width = std::max(1, std::min(command.width, 4096));
  int new_height = std::max(1, std::min(command.height, 4096));
  double new_scale_factor = scale_factor != nullptr ? *scale_factor : 1.0;
  if (command.scale_factor > 0.0) {
    new_scale_factor = command.scale_factor;
  }
  const bool size_changed = new_width != *width || new_height != *height;
  const bool scale_changed =
      scale_factor != nullptr &&
      (new_scale_factor > *scale_factor + 0.001 ||
       new_scale_factor < *scale_factor - 0.001);
  if (size_changed) {
    *width = new_width;
    *height = new_height;
  }
  if (scale_changed) {
    *scale_factor = new_scale_factor;
    host->NotifyScreenInfoChanged();
  }
  if (size_changed || scale_changed) {
    host->WasResized();
  }
  // Resizes stay silent: interactive panel resizing streams these commands
  // at pointer rate, and an stderr line per command floods helper.log.
  return true;
}

bool HandlePointerInput(CefRefPtr<CefBrowserHost> host,
                        const ControlCommand& command) {
  if (!command.has_pointer_position) {
    return false;
  }

  CefMouseEvent event;
  if (command.kind == ControlKind::kPointerLeave) {
    event.x = command.x;
    event.y = command.y;
    event.modifiers = 0;
    host->SendMouseMoveEvent(event, true);
  } else {
    // Unclamped on purpose: captured drags legitimately carry out-of-view
    // coordinates, and page-side pointer capture needs them to keep tracking.
    // The Windows helper already passes coordinates through unclamped.
    event.x = command.x;
    event.y = command.y;
    event.modifiers = nexus_web_helper::CefEventModifiersForCommand(command);
    host->SetFocus(true);
    if (command.kind == ControlKind::kPointerMove) {
      host->SendMouseMoveEvent(event, false);
    } else if (command.kind == ControlKind::kPointerDown) {
      CefMouseEvent hover = event;
      hover.modifiers &= ~(EVENTFLAG_LEFT_MOUSE_BUTTON |
                           EVENTFLAG_MIDDLE_MOUSE_BUTTON |
                           EVENTFLAG_RIGHT_MOUSE_BUTTON);
      host->SendMouseMoveEvent(hover, false);
      host->SendMouseClickEvent(event, CefMouseButtonForCommand(command), false,
                                command.click_count);
    } else if (command.kind == ControlKind::kPointerUp) {
      host->SendMouseClickEvent(event, CefMouseButtonForCommand(command), true,
                                command.click_count);
    } else if (command.kind == ControlKind::kPointerClick) {
      CefMouseEvent hover = event;
      hover.modifiers &= ~(EVENTFLAG_LEFT_MOUSE_BUTTON |
                           EVENTFLAG_MIDDLE_MOUSE_BUTTON |
                           EVENTFLAG_RIGHT_MOUSE_BUTTON);
      host->SendMouseMoveEvent(hover, false);
      host->SendMouseClickEvent(event, CefMouseButtonForCommand(command), false,
                                command.click_count);
      host->SendMouseClickEvent(event, CefMouseButtonForCommand(command), true,
                                command.click_count);
    } else if (command.kind == ControlKind::kPointerWheel) {
      // Keep Ctrl+Wheel as ordinary scrolling on every platform; page scale is
      // controlled by the device scale factor, not browser page zoom.
      CefMouseEvent wheel = event;
      wheel.modifiers &= ~EVENTFLAG_CONTROL_DOWN;
      host->SendMouseMoveEvent(wheel, false);
      host->SendMouseWheelEvent(wheel, command.delta_x, command.delta_y);
    } else {
      return false;
    }
  }

  // No per-event logging here: pointer moves arrive at hundreds per second
  // during drags, and an stderr line per event floods helper.log.
  return true;
}

}  // namespace

InputDispatchResult DispatchSurfaceInput(CefRefPtr<CefBrowser> browser,
                                         const ControlCommand& command,
                                         int* width,
                                         int* height,
                                         double* scale_factor,
                                         int* ime_composition_caret) {
  InputDispatchResult result;
  if (!browser) {
    return result;
  }
  CefRefPtr<CefBrowserHost> host = browser->GetHost();
  if (!host) {
    return result;
  }

  if (command.kind == ControlKind::kJavaScriptBase64) {
    result.handled = HandleScriptInput(browser, command);
  } else if (IsBrowserControlKind(command.kind)) {
    result.handled = HandleBrowserInput(browser, command);
    result.browser_state_changed = result.handled;
  } else if (command.kind == ControlKind::kTextBase64 ||
             command.kind == ControlKind::kImeCommitBase64 ||
             command.kind == ControlKind::kImeSetBase64 ||
             command.kind == ControlKind::kImeFinish ||
             command.kind == ControlKind::kImeCancel ||
             command.kind == ControlKind::kKeyDown ||
             command.kind == ControlKind::kKeyUp) {
    result.handled =
        HandleTextInput(browser, command, ime_composition_caret);
  } else if (command.kind == ControlKind::kResizeSurface) {
    result.handled = HandleResizeInput(host, command, width, height, scale_factor);
  } else if (IsPointerControlKind(command.kind)) {
    result.handled = HandlePointerInput(host, command);
  }
  return result;
}
