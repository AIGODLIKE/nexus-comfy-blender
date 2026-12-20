#include "runtime/helper_runtime.h"

#include <utility>

#include "include/wrapper/cef_helpers.h"

NativeSelectMenuOpen HelperRuntime::ShowNativeSelectMenu(
    const std::string& surface_id,
    const NativeSelectMenuRequest& request,
    NativeSelectMenuCallback callback) {
  CEF_REQUIRE_UI_THREAD();

  auto found = surfaces_.find(surface_id);
  if (found == surfaces_.end() || !found->second.parent_view) {
    return NativeSelectMenuOpen::kFailed;
  }
  return found->second.parent_view->ShowNativeSelectMenu(request, std::move(callback));
}

void HelperRuntime::CancelNativeSelectMenu(const std::string& surface_id) {
  CEF_REQUIRE_UI_THREAD();
  const auto found = surfaces_.find(surface_id);
  if (found != surfaces_.end() && found->second.parent_view)
    found->second.parent_view->CancelNativeSelectMenu();
}
