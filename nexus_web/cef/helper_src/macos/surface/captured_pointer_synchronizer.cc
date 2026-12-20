#include "surface/captured_pointer_synchronizer.h"

#include <utility>

#include "include/wrapper/cef_helpers.h"
#include "common/contract/control_protocol.h"
#include "surface/input_dispatcher.h"

CapturedPointerSynchronizer::CapturedPointerSynchronizer(
    std::string surface_id)
    : surface_id_(std::move(surface_id)) {}

bool CapturedPointerSynchronizer::DeferMove(
    const ControlCommand& command) {
  CEF_REQUIRE_UI_THREAD();

  if (command.kind != ControlKind::kPointerMove || !active_) {
    return false;
  }
  buttons_ = command.buttons;
  modifiers_ = command.modifiers;
  pending_host_x_ = command.x;
  pending_host_y_ = command.y;
  has_pending_host_move_ = true;
  if (buttons_ == 0) {
    Stop();
  }
  return true;
}

void CapturedPointerSynchronizer::FlushBeforeCommand(
    CefRefPtr<CefBrowser> browser,
    const ControlCommand& command,
    int* width,
    int* height,
    double* scale_factor) {
  CEF_REQUIRE_UI_THREAD();

  if (!active_) {
    return;
  }
  if (command.kind == ControlKind::kPointerUp &&
      command.has_pointer_position) {
    modifiers_ = command.modifiers;
    DispatchMove(browser, command.x, command.y, width, height, scale_factor);
  } else if (has_pending_host_move_) {
    DispatchMove(browser, pending_host_x_, pending_host_y_, width, height,
                 scale_factor);
  }
}

void CapturedPointerSynchronizer::ObserveHandledCommand(
    const ControlCommand& command) {
  CEF_REQUIRE_UI_THREAD();

  if (command.kind == ControlKind::kPointerDown) {
    buttons_ = command.buttons | command.button;
    modifiers_ = command.modifiers;
    active_ = buttons_ != 0;
    has_pending_host_move_ = false;
    has_last_move_ = true;
    last_x_ = command.x;
    last_y_ = command.y;
    last_buttons_ = buttons_;
    last_modifiers_ = modifiers_;
  } else if (command.kind == ControlKind::kPointerUp) {
    buttons_ = command.buttons;
    modifiers_ = command.modifiers;
    if (buttons_ == 0) {
      Stop();
    }
  } else if (command.kind == ControlKind::kPointerClick ||
             command.kind == ControlKind::kPointerLeave) {
    Stop();
  }
}

bool CapturedPointerSynchronizer::DispatchAtDisplayTick(
    CefRefPtr<CefBrowser> browser,
    int x_dip,
    int y_dip,
    int* width,
    int* height,
    double* scale_factor) {
  CEF_REQUIRE_UI_THREAD();

  if (!active_ || buttons_ == 0) {
    return false;
  }
  has_pending_host_move_ = false;
  return DispatchMove(browser, x_dip, y_dip, width, height, scale_factor);
}

bool CapturedPointerSynchronizer::DispatchMove(
    CefRefPtr<CefBrowser> browser,
    int x_dip,
    int y_dip,
    int* width,
    int* height,
    double* scale_factor) {
  CEF_REQUIRE_UI_THREAD();

  if (!browser || buttons_ == 0) {
    return false;
  }
  if (has_last_move_ && last_x_ == x_dip && last_y_ == y_dip &&
      last_buttons_ == buttons_ && last_modifiers_ == modifiers_) {
    has_pending_host_move_ = false;
    return false;
  }
  ControlCommand move;
  move.kind = ControlKind::kPointerMove;
  move.surface_id = surface_id_;
  move.x = x_dip;
  move.y = y_dip;
  move.buttons = buttons_;
  move.modifiers = modifiers_;
  move.has_pointer_position = true;
  const InputDispatchResult result =
      DispatchSurfaceInput(browser, move, width, height, scale_factor,
                           nullptr);
  if (!result.handled) {
    return false;
  }
  has_pending_host_move_ = false;
  has_last_move_ = true;
  last_x_ = x_dip;
  last_y_ = y_dip;
  last_buttons_ = buttons_;
  last_modifiers_ = modifiers_;
  return true;
}

void CapturedPointerSynchronizer::Stop() {
  active_ = false;
  buttons_ = 0;
  modifiers_ = 0;
  has_pending_host_move_ = false;
  has_last_move_ = false;
}
