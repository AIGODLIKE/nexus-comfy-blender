#ifndef CEF_TESTS_NEXUS_CEF_PROBE_APP_COMMAND_LINE_CONFIG_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_APP_COMMAND_LINE_CONFIG_H_

#include "include/cef_command_line.h"
#include "contract/helper_config.h"

struct CommandLineConfig {
  HelperRuntimeConfig manager_config;

  static CommandLineConfig FromCommandLine(
      CefRefPtr<CefCommandLine> command_line);
};

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_APP_COMMAND_LINE_CONFIG_H_
