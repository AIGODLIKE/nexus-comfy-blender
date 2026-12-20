#ifndef NEXUS_WEB_UI_RUNTIME_WIN_SECURITY_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_SECURITY_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <string>

// Apply a protected DACL that grants only the current user full access to a
// directory (and inherits to children). Defense in depth for the frame and
// control directories: even if a parent grants more, the channel directories
// stay readable only by the launching user. Best effort -- returns false if the
// descriptor cannot be built or applied (e.g. a filesystem without ACLs), in
// which case the caller keeps running on the parent's inherited protection.
bool SecureDirectoryForCurrentUser(const std::wstring& directory);

// Return true only if the file behind `handle` resolves (final, reparse-free
// path) to a location strictly inside `root`. Used to re-verify a file by handle
// after opening it, closing the time-of-check/time-of-use gap a string path
// check leaves open.
bool HandleFinalPathIsWithinRoot(HANDLE handle, const std::wstring& root);

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_SECURITY_H_
