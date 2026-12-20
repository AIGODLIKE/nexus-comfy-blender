#ifndef CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_KEY_CODE_TABLE_H_
#define CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_KEY_CODE_TABLE_H_

#include "common/surface/cef_input.h"

nexus_web_helper::PlatformKeyEvent ResolveMacKeyEvent(
    nexus_web_helper::ProtocolKey key,
    char lower_letter,
    int windows_key_code);

#endif  // CEF_TESTS_NEXUS_CEF_PROBE_SURFACE_KEY_CODE_TABLE_H_
