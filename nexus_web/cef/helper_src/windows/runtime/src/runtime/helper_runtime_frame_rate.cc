#include "runtime/helper_runtime.h"

void HelperRuntime::HandleSurfaceFrameRate(const ControlCommand& command) {
  const bool ok = UpdateSurfaceFrameRate(command.surface_id,
                                         command.cef_target_fps);
  WriteControlAck(command, ok ? "ok" : "failed",
                  ok ? "surface frame rate updated"
                     : "surface frame rate update failed");
}

bool HelperRuntime::UpdateSurfaceFrameRate(const std::string& surface_id,
                                           int cef_target_fps) {
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface == nullptr || !surface->browser || cef_target_fps < 30 ||
      cef_target_fps > 144) {
    return false;
  }
  if (surface->cef_target_fps == cef_target_fps) {
    return true;
  }
  surface->browser->GetHost()->SetWindowlessFrameRate(cef_target_fps);
  surface->cef_target_fps = cef_target_fps;
  return true;
}
