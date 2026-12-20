#ifndef NEXUS_WEB_UI_RUNTIME_APP_CEF_APP_H_
#define NEXUS_WEB_UI_RUNTIME_APP_CEF_APP_H_

#include "contract/helper_config.h"
#include "include/cef_app.h"

CefRefPtr<CefApp> CreateNexusWebUIRuntimeApp(const HelperProcessOptions& options);

#endif  // NEXUS_WEB_UI_RUNTIME_APP_CEF_APP_H_
