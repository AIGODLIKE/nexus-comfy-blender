#ifndef NEXUS_WEB_UI_RUNTIME_WIN_PATH_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_PATH_H_

#include <string>
#include <vector>

std::wstring GetModulePath();
std::wstring ParentDirectory(const std::wstring& path);
bool EnsureDirectoryTree(const std::wstring& directory);
std::wstring JoinWidePath(const std::wstring& root,
                          const std::vector<std::string>& parts);

// Resolve a path to its absolute, .-/..-free form. Returns empty on failure.
std::wstring CanonicalFullPath(const std::wstring& path);

// Return true only if `candidate` canonicalizes to a location strictly inside
// `root` and no existing path component from just below `root` down to (and
// including) `candidate` is a reparse point / symlink. Used when helper-owned
// files need a root-confined path check.
bool PathIsSafeWithinRoot(const std::wstring& root, const std::wstring& candidate);

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_PATH_H_
