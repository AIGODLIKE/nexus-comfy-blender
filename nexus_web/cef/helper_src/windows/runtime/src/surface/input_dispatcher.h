#ifndef NEXUS_WEB_UI_RUNTIME_INPUT_DISPATCHER_H_
#define NEXUS_WEB_UI_RUNTIME_INPUT_DISPATCHER_H_

#include "common/surface/cef_input.h"

nexus_web_helper::CefInputDispatcher& WindowsInputDispatcher(int host_pid);
cef_mouse_button_type_t MouseButton(int button);

#endif  // NEXUS_WEB_UI_RUNTIME_INPUT_DISPATCHER_H_
