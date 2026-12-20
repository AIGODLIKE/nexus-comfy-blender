#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win/file_io.h"

#include "win/scoped_resources.h"

void WriteTextFile(const std::wstring& path, const std::string& text) {
  nexus_web_helper::ScopedFileHandle file(CreateFileW(
      path.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS,
      FILE_ATTRIBUTE_NORMAL, nullptr));
  if (!file.IsValid()) {
    return;
  }
  DWORD written = 0;
  WriteFile(file.Get(), text.data(), static_cast<DWORD>(text.size()), &written,
            nullptr);
}

void AppendTextFile(const std::wstring& path, const std::string& text) {
  nexus_web_helper::ScopedFileHandle file(CreateFileW(
      path.c_str(), FILE_APPEND_DATA, FILE_SHARE_READ, nullptr, OPEN_ALWAYS,
      FILE_ATTRIBUTE_NORMAL, nullptr));
  if (!file.IsValid()) {
    return;
  }
  DWORD written = 0;
  WriteFile(file.Get(), text.data(), static_cast<DWORD>(text.size()), &written,
            nullptr);
}
