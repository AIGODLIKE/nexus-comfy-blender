#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>

#include <cstdint>
#include <exception>
#include <string>

#include "include/cef_app.h"
#include "include/cef_command_line.h"
#include "include/cef_sandbox_win.h"
#include "include/cef_version_info.h"

#include "app/cef_app.h"
#include "common/runtime/resource_manifest.h"
#include "app/command_line_config.h"
#include "win/file_io.h"
#include "win/path.h"
#include "win/power_throttling.h"
#include "win/secret_channel.h"
#include "win/utf8.h"

namespace {

bool ClearHandleInheritance(std::uintptr_t handle_value) {
  if (handle_value == 0) {
    return true;
  }
  return SetHandleInformation(reinterpret_cast<HANDLE>(handle_value),
                              HANDLE_FLAG_INHERIT, 0) != FALSE;
}

bool ClearMainProcessInheritedHandleFlags(const HelperProcessOptions& options) {
  // Evaluate every owner so a failure cannot leave later handles unnecessarily
  // inheritable, but report one aggregate result to the startup transaction.
  bool ok = true;
  ok = ClearHandleInheritance(options.host_watchdog_handle) && ok;
  ok = ClearHandleInheritance(options.key_mapping_handle) && ok;
  ok = ClearHandleInheritance(options.control_event_handle) && ok;
  ok = ClearHandleInheritance(options.control_handle) && ok;
  ok = ClearHandleInheritance(options.upstream_mapping_handle) && ok;
  return ok;
}

class CefShutdownGuard {
 public:
  CefShutdownGuard() = default;
  ~CefShutdownGuard() {
    if (active_) {
      CefShutdown();
    }
  }
  CefShutdownGuard(const CefShutdownGuard&) = delete;
  CefShutdownGuard& operator=(const CefShutdownGuard&) = delete;

  void Dismiss() { active_ = false; }

 private:
  bool active_ = true;
};

int RunMain(HINSTANCE instance, void* sandbox_info) {
  if (sandbox_info == nullptr) {
    return 2;
  }
  nexus_web_helper::DisableProcessPowerThrottling();
  CefMainArgs main_args(instance);
  CefRefPtr<CefCommandLine> command_line = CefCommandLine::CreateCommandLine();
  command_line->InitFromString(::GetCommandLineW());

  HelperProcessOptions options = ParseOptions(command_line);
  const bool is_cef_subprocess = command_line->HasSwitch("type");
  if (is_cef_subprocess) {
    if (command_line->GetSwitchValue("type") == "renderer" &&
        nexus_web_resource_scheme::Sha256Hex("").empty()) {
      return 2;
    }
    // Initialize CNG before renderer lockdown, without opening browser files.
    // Sandboxed children must enter CEF before any browser-owned file or
    // inherited-handle operations.
    return CefExecuteProcess(main_args, CreateNexusWebUIRuntimeApp(options),
                             sandbox_info);
  }
  bool inheritance_clear_failed = false;
  if (!is_cef_subprocess) {
    inheritance_clear_failed =
        !ClearMainProcessInheritedHandleFlags(options);
  }
  // Only the main browser process inherits the key mapping handle. CEF
  // subprocesses carry "--type=..." and must not touch that handle value (it is
  // not valid in their handle table). Read and consume the keys here, before
  // CefInitialize spawns any subprocess, then drop the handle.
  bool key_channel_failed = false;
  if (!is_cef_subprocess && options.key_mapping_handle != 0) {
    HelperSecretKeys keys = ReadInheritedHelperKeys(options.key_mapping_handle);
    options.key_mapping_handle = 0;
    if (keys.ok) {
      options.control_key = std::move(keys.control_key);
      options.frame_master_key = std::move(keys.frame_master_key);
    } else {
      // A key handle is attached only when the host expects an authenticated
      // helper (it fails closed and refuses to launch otherwise). A present
      // handle that cannot be read is an error or tampering, never a legitimate
      // unsigned mode, so record it and refuse to start below rather than fall
      // back to the unauthenticated legacy path.
      key_channel_failed = true;
    }
  }
  if (options.result_dir.empty()) {
    wchar_t buffer[MAX_PATH] = {};
    GetCurrentDirectoryW(MAX_PATH, buffer);
    options.result_dir = buffer;
  }
  CreateDirectoryW(options.result_dir.c_str(), nullptr);

  const std::wstring module_path = GetModulePath();
  const std::wstring module_dir = ParentDirectory(module_path);
  const std::wstring early_log_path =
      options.result_dir + L"\\nexus_web_ui_runtime.log";
  AppendTextFile(early_log_path, "Nexus UI Web Windows runtime startup\n");
  AppendTextFile(early_log_path, "module_path: " + Narrow(module_path) + "\n");
  AppendTextFile(early_log_path, "module_dir: " + Narrow(module_dir) + "\n");
  AppendTextFile(early_log_path, "command_line: " + Narrow(::GetCommandLineW()) +
                                     "\n");

  // These handles belong to the browser process only. If any inherit-bit update
  // fails, stop before CefExecuteProcess/CefInitialize can create a child with
  // an unintended duplicate in its handle table.
  if (inheritance_clear_failed) {
    AppendTextFile(early_log_path, "handle_inheritance_clear_failed\n");
    WriteTextFile(options.result_dir + L"\\nexus_web_ui_runtime.log",
                  "Nexus UI Web Windows runtime\nstatus: "
                  "handle_inheritance_clear_failed\n");
    return 2;
  }

  // Fail closed: the host attached a key handle but the delivered keys could not
  // be read, so refuse to run unauthenticated. Returning here (before CEF is
  // initialized) surfaces as an early helper exit the host treats as a failed
  // launch.
  if (key_channel_failed) {
    AppendTextFile(early_log_path, "key_channel_unreadable\n");
    WriteTextFile(options.result_dir + L"\\nexus_web_ui_runtime.log",
                  "Nexus UI Web Windows runtime\nstatus: "
                  "key_channel_unreadable\n");
    return 2;
  }

  CefRefPtr<CefApp> app = CreateNexusWebUIRuntimeApp(options);
  const int exit_code = CefExecuteProcess(main_args, app.get(), sandbox_info);
  AppendTextFile(early_log_path, "cef_execute_process_exit_code: " +
                                     std::to_string(exit_code) + "\n");
  if (exit_code >= 0) {
    return exit_code;
  }

  if (options.control_handle == 0) {
    AppendTextFile(early_log_path, "missing_control_channel\n");
    WriteTextFile(options.result_dir + L"\\nexus_web_ui_runtime.log",
                  "Nexus UI Web Windows runtime\nstatus: "
                  "missing_control_channel\n");
    return 2;
  }

  if (options.cef_root_dir.empty() || options.cache_dir.empty()) {
    AppendTextFile(early_log_path,
                   "cef_data_paths_missing: nexus-web-ui-cef-root-dir=" +
                       std::to_string(options.cef_root_dir.size()) +
                       " nexus-web-ui-cache-dir=" +
                       std::to_string(options.cache_dir.size()) + "\n");
    WriteTextFile(options.result_dir + L"\\nexus_web_ui_runtime.log",
                  "Nexus UI Web Windows runtime\nstatus: "
                  "cef_data_paths_missing\n");
    return 2;
  }
  if (!EnsureDirectoryTree(options.cef_root_dir) ||
      !EnsureDirectoryTree(options.cache_dir)) {
    AppendTextFile(early_log_path, "cef_data_paths_create_failed\n");
    WriteTextFile(options.result_dir + L"\\nexus_web_ui_runtime.log",
                  "Nexus UI Web Windows runtime\nstatus: "
                  "cef_data_paths_create_failed\n");
    return 2;
  }

  CefSettings settings;
  settings.no_sandbox = false;
  settings.windowless_rendering_enabled = true;
  settings.log_severity = LOGSEVERITY_WARNING;
  const std::wstring log_path = options.result_dir + L"\\cef_runtime.log";
  CefString(&settings.cache_path) = options.cache_dir;
  CefString(&settings.root_cache_path) = options.cef_root_dir;
  CefString(&settings.log_file) = log_path;
  CefString(&settings.resources_dir_path) = module_dir;
  CefString(&settings.locales_dir_path) = module_dir + L"\\locales";
  CefString(&settings.locale) = "en-US";
  AppendTextFile(early_log_path, "cef_initialize_begin\n");

  if (!CefInitialize(main_args, settings, app.get(), sandbox_info)) {
    WriteTextFile(options.result_dir + L"\\nexus_web_ui_runtime.log",
                  "Nexus UI Web Windows runtime\nstatus: "
                  "cef_initialize_failed\n");
    return CefGetExitCode();
  }
  AppendTextFile(early_log_path, "cef_initialize_ok\n");
  CefShutdownGuard shutdown_guard;

  CefRunMessageLoop();
  AppendTextFile(early_log_path, "cef_run_message_loop_returned\n");
  CefShutdown();
  shutdown_guard.Dismiss();
  return 0;
}

int RunMainSafely(HINSTANCE instance, void* sandbox_info) noexcept {
  try {
    return RunMain(instance, sandbox_info);
  } catch (const std::exception& exc) {
    std::string message = "NexusWebUIRuntime unhandled exception: ";
    message += exc.what();
    message += "\n";
    OutputDebugStringA(message.c_str());
    return 3;
  } catch (...) {
    OutputDebugStringA("NexusWebUIRuntime unknown unhandled exception\n");
    return 3;
  }
}

}  // namespace

CEF_BOOTSTRAP_EXPORT int RunWinMain(HINSTANCE instance,
                                    LPTSTR command_line,
                                    int command_show,
                                    void* sandbox_info,
                                    cef_version_info_t* version_info) {
  UNREFERENCED_PARAMETER(command_line);
  UNREFERENCED_PARAMETER(command_show);
  UNREFERENCED_PARAMETER(version_info);
  return RunMainSafely(instance, sandbox_info);
}
