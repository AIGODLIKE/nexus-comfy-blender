#include "app/command_line_config.h"

#include <fcntl.h>

#include <cerrno>
#include <cstdlib>
#include <limits>

#include <string>

namespace {

int ParsePositiveInt(const std::string& value, int fallback) {
  if (value.empty()) {
    return fallback;
  }
  errno = 0;
  char* end = nullptr;
  const long parsed = std::strtol(value.c_str(), &end, 10);
  if (errno == ERANGE || !end || *end != '\0' || parsed <= 0 ||
      parsed > std::numeric_limits<int>::max()) {
    return fallback;
  }
  return static_cast<int>(parsed);
}

int ParseNonNegativeInt(const std::string& value, int fallback) {
  if (value.empty()) {
    return fallback;
  }
  errno = 0;
  char* end = nullptr;
  const long parsed = std::strtol(value.c_str(), &end, 10);
  if (errno == ERANGE || !end || *end != '\0' || parsed < 0 ||
      parsed > std::numeric_limits<int>::max()) {
    return fallback;
  }
  return static_cast<int>(parsed);
}

unsigned long long ParseUnsignedLongLong(const std::string& value,
                                         unsigned long long fallback) {
  if (value.empty() || value.front() == '-') {
    return fallback;
  }
  errno = 0;
  char* end = nullptr;
  const unsigned long long parsed = std::strtoull(value.c_str(), &end, 10);
  if (errno == ERANGE || !end || *end != '\0') {
    return fallback;
  }
  return parsed;
}

nexus_web_helper::ScopedFileDescriptor AdoptInheritedFd(
    const std::string& value,
    bool nonblocking) {
  const int fd = ParseNonNegativeInt(value, -1);
  if (fd < 0) {
    return {};
  }
  nexus_web_helper::ScopedFileDescriptor owner(fd);
  const int descriptor_flags = fcntl(fd, F_GETFD, 0);
  if (descriptor_flags < 0) {
    return {};
  }
  if (fcntl(fd, F_SETFD, descriptor_flags | FD_CLOEXEC) < 0) {
    return {};
  }
  const int verified_descriptor_flags = fcntl(fd, F_GETFD, 0);
  if (verified_descriptor_flags < 0 ||
      (verified_descriptor_flags & FD_CLOEXEC) == 0) {
    return {};
  }
  if (nonblocking) {
    const int status_flags = fcntl(fd, F_GETFL, 0);
    if (status_flags < 0 ||
        fcntl(fd, F_SETFL, status_flags | O_NONBLOCK) < 0) {
      return {};
    }
    const int verified_status_flags = fcntl(fd, F_GETFL, 0);
    if (verified_status_flags < 0 ||
        (verified_status_flags & O_NONBLOCK) == 0) {
      return {};
    }
  }
  return owner;
}

}  // namespace

CommandLineConfig CommandLineConfig::FromCommandLine(
    CefRefPtr<CefCommandLine> command_line) {
  CommandLineConfig config;
  if (!command_line) {
    return config;
  }

  const std::string control_fifo =
      command_line->GetSwitchValue("nexus-web-ui-control-fifo").ToString();
  const std::string control_ack_file =
      command_line->GetSwitchValue("nexus-web-ui-control-ack-file").ToString();
  const std::string cef_root_dir =
      command_line->GetSwitchValue("nexus-web-ui-cef-root-dir").ToString();
  const std::string resource_cache_dir =
      command_line->GetSwitchValue("nexus-web-ui-resource-cache-dir").ToString();
  const std::string timing_file =
      command_line->GetSwitchValue("nexus-web-ui-timing-file").ToString();
  std::string helper_key =
      command_line->GetSwitchValue("nexus-web-ui-helper-key").ToString();
  if (helper_key.empty()) {
    helper_key = "shared";
  }
  const int helper_protocol = ParseNonNegativeInt(
      command_line->GetSwitchValue("nexus-web-ui-helper-protocol").ToString(), 0);
  config.manager_config.runtime_id =
      command_line->GetSwitchValue("nexus-web-ui-runtime-id").ToString();
  config.manager_config.helper_key = helper_key;
  config.manager_config.helper_protocol = helper_protocol;
  config.manager_config.control_fifo = control_fifo;
  config.manager_config.control_ack_file = control_ack_file;
  config.manager_config.cef_root_dir = cef_root_dir;
  config.manager_config.resource_cache_dir = resource_cache_dir;
  config.manager_config.timing_file = timing_file;
  config.manager_config.host_pid = ParsePositiveInt(
      command_line->GetSwitchValue("nexus-web-ui-host-pid").ToString(), 0);
  config.manager_config.host_watchdog_fd = AdoptInheritedFd(
      command_line->GetSwitchValue("nexus-web-ui-host-watchdog-fd").ToString(),
      true);
  config.manager_config.upstream_fd = AdoptInheritedFd(
      command_line->GetSwitchValue("nexus-web-ui-upstream-fd").ToString(),
      false);
  config.manager_config.upstream_slot_count = static_cast<unsigned int>(
      ParseNonNegativeInt(
          command_line->GetSwitchValue("nexus-web-ui-upstream-slot-count")
              .ToString(),
          0));
  config.manager_config.upstream_payload_capacity = static_cast<unsigned int>(
      ParseNonNegativeInt(command_line
                              ->GetSwitchValue(
                                  "nexus-web-ui-upstream-payload-capacity")
                              .ToString(),
                          0));
  config.manager_config.upstream_epoch = ParseUnsignedLongLong(
      command_line->GetSwitchValue("nexus-web-ui-upstream-epoch").ToString(),
      0);
  return config;
}
