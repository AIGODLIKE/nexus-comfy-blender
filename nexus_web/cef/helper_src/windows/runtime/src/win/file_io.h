#ifndef NEXUS_WEB_UI_RUNTIME_WIN_FILE_IO_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_FILE_IO_H_

#include <string>

void WriteTextFile(const std::wstring& path, const std::string& text);
void AppendTextFile(const std::wstring& path, const std::string& text);

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_FILE_IO_H_
