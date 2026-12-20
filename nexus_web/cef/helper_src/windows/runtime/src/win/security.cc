#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <aclapi.h>
#include <sddl.h>

#include <vector>

#include "win/path.h"
#include "win/scoped_resources.h"
#include "win/security.h"

namespace {

// Build "D:P(A;OICI;FA;;;<user-sid>)": a protected DACL (no inheritance from the
// parent) granting the current user full access, inherited by child files and
// directories. Returns an empty string on failure.
std::wstring BuildCurrentUserDirectorySddl() {
  nexus_web_helper::ScopedKernelHandle token;
  if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, token.Out())) {
    return std::wstring();
  }
  DWORD size = 0;
  GetTokenInformation(token.Get(), TokenUser, nullptr, 0, &size);
  if (size == 0) {
    return std::wstring();
  }
  std::vector<unsigned char> buffer(size);
  const BOOL got =
      GetTokenInformation(token.Get(), TokenUser, buffer.data(), size, &size);
  if (!got) {
    return std::wstring();
  }
  const TOKEN_USER* token_user = reinterpret_cast<const TOKEN_USER*>(buffer.data());
  nexus_web_helper::ScopedLocalMemory<wchar_t> sid_text;
  if (!ConvertSidToStringSidW(token_user->User.Sid, sid_text.Out())) {
    return std::wstring();
  }
  std::wstring sddl = L"D:P(A;OICI;FA;;;";
  sddl += sid_text.Get();
  sddl += L")";
  return sddl;
}

}  // namespace

bool SecureDirectoryForCurrentUser(const std::wstring& directory) {
  if (directory.empty()) {
    return false;
  }
  const std::wstring sddl = BuildCurrentUserDirectorySddl();
  if (sddl.empty()) {
    return false;
  }
  nexus_web_helper::ScopedLocalMemory<void> descriptor;
  if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
          sddl.c_str(), SDDL_REVISION_1,
          reinterpret_cast<PSECURITY_DESCRIPTOR*>(descriptor.Out()), nullptr)) {
    return false;
  }
  BOOL dacl_present = FALSE;
  BOOL dacl_defaulted = FALSE;
  PACL dacl = nullptr;
  bool ok = false;
  if (GetSecurityDescriptorDacl(descriptor.Get(), &dacl_present, &dacl,
                                &dacl_defaulted) &&
      dacl_present) {
    // SetNamedSecurityInfoW takes a mutable path buffer.
    std::wstring mutable_path = directory;
    const DWORD status = SetNamedSecurityInfoW(
        mutable_path.data(), SE_FILE_OBJECT,
        DACL_SECURITY_INFORMATION | PROTECTED_DACL_SECURITY_INFORMATION, nullptr,
        nullptr, dacl, nullptr);
    ok = status == ERROR_SUCCESS;
  }
  return ok;
}

bool HandleFinalPathIsWithinRoot(HANDLE handle, const std::wstring& root) {
  if (handle == INVALID_HANDLE_VALUE || handle == nullptr || root.empty()) {
    return false;
  }
  const DWORD flags = FILE_NAME_NORMALIZED | VOLUME_NAME_DOS;
  const DWORD needed = GetFinalPathNameByHandleW(handle, nullptr, 0, flags);
  if (needed == 0) {
    return false;
  }
  std::wstring resolved(needed, L'\0');
  const DWORD written = GetFinalPathNameByHandleW(handle, resolved.data(), needed, flags);
  if (written == 0 || written >= needed) {
    return false;
  }
  resolved.resize(written);
  // GetFinalPathNameByHandle returns an extended-length "\\?\" prefix; strip it
  // so the comparison matches the plain root path form.
  const std::wstring extended_prefix = L"\\\\?\\";
  if (resolved.compare(0, extended_prefix.size(), extended_prefix) == 0) {
    resolved.erase(0, extended_prefix.size());
  }
  return PathIsSafeWithinRoot(root, resolved);
}
