#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "win/path.h"

#include "win/utf8.h"

std::wstring GetModulePath() {
  std::wstring path(MAX_PATH, L'\0');
  DWORD length = 0;
  while (true) {
    length = GetModuleFileNameW(nullptr, path.data(),
                                static_cast<DWORD>(path.size()));
    if (length == 0) {
      return std::wstring();
    }
    if (length < path.size() - 1) {
      path.resize(length);
      return path;
    }
    path.resize(path.size() * 2);
  }
}

std::wstring ParentDirectory(const std::wstring& path) {
  const size_t slash = path.find_last_of(L"\\/");
  if (slash == std::wstring::npos) {
    return std::wstring();
  }
  return path.substr(0, slash);
}

bool EnsureDirectoryTree(const std::wstring& directory) {
  if (directory.empty()) {
    return false;
  }
  if (GetFileAttributesW(directory.c_str()) != INVALID_FILE_ATTRIBUTES) {
    return true;
  }
  const std::wstring parent = ParentDirectory(directory);
  if (!parent.empty() && parent != directory) {
    EnsureDirectoryTree(parent);
  }
  if (CreateDirectoryW(directory.c_str(), nullptr)) {
    return true;
  }
  return GetLastError() == ERROR_ALREADY_EXISTS;
}

std::wstring JoinWidePath(const std::wstring& root,
                          const std::vector<std::string>& parts) {
  std::wstring path = root;
  for (const std::string& part : parts) {
    if (!path.empty() && path.back() != L'\\' && path.back() != L'/') {
      path.push_back(L'\\');
    }
    path.append(WideFromUtf8(part));
  }
  return path;
}

std::wstring CanonicalFullPath(const std::wstring& path) {
  if (path.empty()) {
    return std::wstring();
  }
  const DWORD needed = GetFullPathNameW(path.c_str(), 0, nullptr, nullptr);
  if (needed == 0) {
    return std::wstring();
  }
  std::wstring buffer(needed, L'\0');
  const DWORD written =
      GetFullPathNameW(path.c_str(), needed, buffer.data(), nullptr);
  if (written == 0 || written >= needed) {
    return std::wstring();
  }
  buffer.resize(written);
  return buffer;
}

namespace {

bool EqualsIgnoreCase(const std::wstring& a, const std::wstring& b) {
  return CompareStringOrdinal(a.c_str(), static_cast<int>(a.size()), b.c_str(),
                              static_cast<int>(b.size()), TRUE) == CSTR_EQUAL;
}

bool IsReparsePoint(const std::wstring& path) {
  const DWORD attributes = GetFileAttributesW(path.c_str());
  return attributes != INVALID_FILE_ATTRIBUTES &&
         (attributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0;
}

}  // namespace

bool PathIsSafeWithinRoot(const std::wstring& root,
                          const std::wstring& candidate) {
  std::wstring resolved_root = CanonicalFullPath(root);
  const std::wstring resolved_candidate = CanonicalFullPath(candidate);
  if (resolved_root.empty() || resolved_candidate.empty()) {
    return false;
  }
  while (!resolved_root.empty() &&
         (resolved_root.back() == L'\\' || resolved_root.back() == L'/')) {
    resolved_root.pop_back();
  }
  if (resolved_root.empty() ||
      resolved_candidate.size() <= resolved_root.size() + 1) {
    return false;
  }
  if (!EqualsIgnoreCase(resolved_candidate.substr(0, resolved_root.size()),
                        resolved_root)) {
    return false;
  }
  const wchar_t boundary = resolved_candidate[resolved_root.size()];
  if (boundary != L'\\' && boundary != L'/') {
    return false;
  }
  // Reject if any component below the root (including the file itself) is a
  // reparse point, which would otherwise redirect writes/deletes outside root.
  for (size_t index = resolved_root.size() + 1; index <= resolved_candidate.size();
       ++index) {
    if (index == resolved_candidate.size() ||
        resolved_candidate[index] == L'\\' ||
        resolved_candidate[index] == L'/') {
      if (IsReparsePoint(resolved_candidate.substr(0, index))) {
        return false;
      }
    }
  }
  return true;
}
