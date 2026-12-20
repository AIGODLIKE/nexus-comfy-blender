#ifndef NEXUS_WEB_UI_RUNTIME_COMMAND_LINE_CONFIG_H_
#define NEXUS_WEB_UI_RUNTIME_COMMAND_LINE_CONFIG_H_

#include <string>

#include "contract/helper_config.h"
#include "include/cef_command_line.h"

HelperProcessOptions ParseOptions(CefRefPtr<CefCommandLine> command_line);

#endif  // NEXUS_WEB_UI_RUNTIME_COMMAND_LINE_CONFIG_H_
