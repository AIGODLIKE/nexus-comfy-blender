#include "app/command_line_config.h"

#include <cerrno>
#include <cstdint>
#include <cstdlib>
#include <limits>

namespace {

int ParsePositiveInt(const CefString& value, int fallback) {
  const std::string text = value.ToString();
  if (text.empty()) {
    return fallback;
  }
  char* end = nullptr;
  errno = 0;
  const long parsed = std::strtol(text.c_str(), &end, 10);
  if (end == text.c_str() || end == nullptr || *end != '\0' || errno == ERANGE ||
      parsed <= 0 || parsed > std::numeric_limits<int>::max()) {
    return fallback;
  }
  return static_cast<int>(parsed);
}

std::uintptr_t ParseHandleValue(const CefString& value) {
  const std::string text = value.ToString();
  if (text.empty()) {
    return 0;
  }
  char* end = nullptr;
  const unsigned long long parsed = std::strtoull(text.c_str(), &end, 10);
  if (end == text.c_str() || end == nullptr || *end != '\0' || parsed == 0) {
    return 0;
  }
  return static_cast<std::uintptr_t>(parsed);
}

std::uint64_t ParseUnsigned64(const CefString& value) {
  const std::string text = value.ToString();
  if (text.empty()) {
    return 0;
  }
  char* end = nullptr;
  const unsigned long long parsed = std::strtoull(text.c_str(), &end, 10);
  if (end == text.c_str() || end == nullptr || *end != '\0') {
    return 0;
  }
  return static_cast<std::uint64_t>(parsed);
}

int ParseSwitchInt(CefRefPtr<CefCommandLine> command_line,
                   const char* primary,
                   const char* fallback,
                   int default_value) {
  CefString value = command_line->GetSwitchValue(primary);
  if (value.empty() && fallback != nullptr) {
    value = command_line->GetSwitchValue(fallback);
  }
  return ParsePositiveInt(value, default_value);
}

}  // namespace

HelperProcessOptions ParseOptions(CefRefPtr<CefCommandLine> command_line) {
  HelperProcessOptions options;
  options.result_dir = command_line->GetSwitchValue("result-dir").ToWString();
  if (options.result_dir.empty()) {
    options.result_dir = command_line->GetSwitchValue("nexus-web-ui-log-dir").ToWString();
  }
  options.timeout_ms =
      ParseSwitchInt(command_line, "timeout-ms", nullptr, options.timeout_ms);
  const int stream_seconds =
      ParseSwitchInt(command_line, "nexus-web-ui-stream-seconds", nullptr, 0);
  if (!command_line->HasSwitch("timeout-ms") && stream_seconds > 0) {
    options.timeout_ms = stream_seconds * 1000;
  }
  options.host_pid =
      ParsePositiveInt(command_line->GetSwitchValue("nexus-web-ui-host-pid"), 0);
  options.host_watchdog_handle =
      ParseHandleValue(command_line->GetSwitchValue("nexus-web-ui-host-watchdog-handle"));
  options.key_mapping_handle =
      ParseHandleValue(command_line->GetSwitchValue("nexus-web-ui-key-handle"));
  options.control_event_handle =
      ParseHandleValue(command_line->GetSwitchValue("nexus-web-ui-control-event-handle"));
  options.upstream_mapping_handle =
      ParseHandleValue(command_line->GetSwitchValue("nexus-web-ui-upstream-handle"));
  options.upstream_slot_count = static_cast<std::uint32_t>(
      ParsePositiveInt(
          command_line->GetSwitchValue("nexus-web-ui-upstream-slot-count"),
          0));
  options.upstream_payload_capacity = static_cast<std::uint32_t>(
      ParsePositiveInt(command_line->GetSwitchValue(
                           "nexus-web-ui-upstream-payload-capacity"),
                       0));
  options.upstream_epoch =
      ParseUnsigned64(command_line->GetSwitchValue("nexus-web-ui-upstream-epoch"));
  options.control_handle =
      ParseHandleValue(command_line->GetSwitchValue("nexus-web-ui-control-handle"));
  options.control_ack_file =
      command_line->GetSwitchValue("nexus-web-ui-control-ack-file").ToWString();
  options.cef_root_dir =
      command_line->GetSwitchValue("nexus-web-ui-cef-root-dir").ToWString();
  options.cache_dir =
      command_line->GetSwitchValue("nexus-web-ui-cache-dir").ToWString();
  options.resource_cache_dir =
      command_line->GetSwitchValue("nexus-web-ui-resource-cache-dir").ToWString();
  options.runtime_id =
      command_line->GetSwitchValue("nexus-web-ui-runtime-id").ToString();
  options.helper_key =
      command_line->GetSwitchValue("nexus-web-ui-helper-key").ToString();
  if (options.helper_key.empty()) {
    options.helper_key = "shared";
  }
  options.helper_protocol =
      ParsePositiveInt(command_line->GetSwitchValue("nexus-web-ui-helper-protocol"), 0);
  options.enable_named_shared_texture =
      command_line->HasSwitch("nexus-web-ui-enable-named-frame");
  return options;
}
