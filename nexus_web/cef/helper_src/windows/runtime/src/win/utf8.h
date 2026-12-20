#ifndef NEXUS_WEB_UI_RUNTIME_WIN_UTF8_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_UTF8_H_

#include <string>

std::string Narrow(const std::wstring& value);
std::wstring WideFromUtf8(const std::string& value);

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_UTF8_H_
