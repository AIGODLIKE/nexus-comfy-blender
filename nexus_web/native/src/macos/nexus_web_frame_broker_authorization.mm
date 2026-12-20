#include "nexus_web_frame_broker_authorization.h"
#include "nexus_web_macos_resource.h"

#include <CoreFoundation/CoreFoundation.h>
#include <Security/SecStaticCode.h>
#include <Security/Security.h>
#include <mach-o/dyld.h>

#include <climits>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace nexus_web::frame_broker {
namespace {

constexpr const char* kAllowedPeerIdentifiers[] = {
    "io.nexuswebui.runtime",
    "io.nexuswebui.runtime.helper",
    "io.nexuswebui.runtime.helper.alerts",
    "io.nexuswebui.runtime.helper.gpu",
    "io.nexuswebui.runtime.helper.plugin",
    "io.nexuswebui.runtime.helper.renderer",
};

struct CodeIdentity {
  std::string identifier;
  std::string team_identifier;
  std::string leaf_certificate_der;
  std::string cdhash;
};

bool AllowedPeerIdentifier(const std::string& identifier) {
  for (const char* allowed : kAllowedPeerIdentifiers) {
    if (identifier == allowed) {
      return true;
    }
  }
  return false;
}

std::string CFStringToStdString(CFStringRef value) {
  if (!value) {
    return std::string();
  }
  const char* direct = CFStringGetCStringPtr(value, kCFStringEncodingUTF8);
  if (direct) {
    return std::string(direct);
  }
  const CFIndex length = CFStringGetLength(value);
  const CFIndex max_size =
      CFStringGetMaximumSizeForEncoding(length, kCFStringEncodingUTF8) + 1;
  if (max_size <= 0) {
    return std::string();
  }
  std::string buffer(static_cast<size_t>(max_size), '\0');
  if (!CFStringGetCString(value, buffer.data(), max_size, kCFStringEncodingUTF8)) {
    return std::string();
  }
  buffer.resize(strlen(buffer.c_str()));
  return buffer;
}

std::string CertificateDER(CFArrayRef certificates) {
  if (!certificates || CFArrayGetCount(certificates) <= 0) {
    return std::string();
  }
  CFTypeRef leaf_value = CFArrayGetValueAtIndex(certificates, 0);
  if (!leaf_value || CFGetTypeID(leaf_value) != SecCertificateGetTypeID()) {
    return std::string();
  }
  SecCertificateRef certificate =
      reinterpret_cast<SecCertificateRef>(const_cast<void*>(leaf_value));
  nexus_web::macos::UniqueCFRef<CFDataRef> data(
      SecCertificateCopyData(certificate));
  if (!data) {
    return std::string();
  }
  const UInt8* bytes = CFDataGetBytePtr(data.get());
  const CFIndex length = CFDataGetLength(data.get());
  std::string der;
  if (bytes && length > 0) {
    der.assign(reinterpret_cast<const char*>(bytes), static_cast<size_t>(length));
  }
  return der;
}

std::string CFDataToStdString(CFDataRef value) {
  if (!value) {
    return std::string();
  }
  const UInt8* bytes = CFDataGetBytePtr(value);
  const CFIndex length = CFDataGetLength(value);
  if (!bytes || length <= 0) {
    return std::string();
  }
  return std::string(reinterpret_cast<const char*>(bytes),
                     static_cast<size_t>(length));
}

bool CopyCodeIdentity(SecCodeRef code, CodeIdentity* identity) {
  if (!code || !identity) {
    return false;
  }
  CFErrorRef error = nullptr;
  const OSStatus validity_status =
      SecCodeCheckValidityWithErrors(code, kSecCSNoNetworkAccess, nullptr, &error);
  nexus_web::macos::UniqueCFRef<CFErrorRef> owned_error(error);
  if (validity_status != errSecSuccess) {
    return false;
  }

  CFDictionaryRef raw_info = nullptr;
  const OSStatus info_status =
      SecCodeCopySigningInformation(code, kSecCSSigningInformation, &raw_info);
  nexus_web::macos::UniqueCFRef<CFDictionaryRef> info(raw_info);
  if (info_status != errSecSuccess || !info) {
    return false;
  }
  CFTypeRef identifier_value = CFDictionaryGetValue(info.get(), kSecCodeInfoIdentifier);
  CFTypeRef team_value = CFDictionaryGetValue(info.get(), kSecCodeInfoTeamIdentifier);
  CFTypeRef certificates_value =
      CFDictionaryGetValue(info.get(), kSecCodeInfoCertificates);
  CFTypeRef unique_value = CFDictionaryGetValue(info.get(), kSecCodeInfoUnique);
  const bool identifier_ok =
      identifier_value && CFGetTypeID(identifier_value) == CFStringGetTypeID();
  const bool team_ok = team_value && CFGetTypeID(team_value) == CFStringGetTypeID();
  const bool certificates_ok =
      certificates_value && CFGetTypeID(certificates_value) == CFArrayGetTypeID();
  const bool unique_ok =
      unique_value && CFGetTypeID(unique_value) == CFDataGetTypeID();
  identity->identifier =
      identifier_ok ? CFStringToStdString(static_cast<CFStringRef>(identifier_value))
                    : std::string();
  identity->team_identifier =
      team_ok ? CFStringToStdString(static_cast<CFStringRef>(team_value))
              : std::string();
  identity->leaf_certificate_der =
      certificates_ok ? CertificateDER(static_cast<CFArrayRef>(certificates_value))
                      : std::string();
  identity->cdhash =
      unique_ok ? CFDataToStdString(static_cast<CFDataRef>(unique_value))
                : std::string();
  return !identity->identifier.empty() && !identity->cdhash.empty();
}

bool CopyStaticCodeIdentity(const std::string& path, CodeIdentity* identity) {
  if (!identity || path.empty()) {
    return false;
  }
  nexus_web::macos::UniqueCFRef<CFStringRef> path_string(
      CFStringCreateWithCString(nullptr, path.c_str(), kCFStringEncodingUTF8));
  if (!path_string) {
    return false;
  }
  nexus_web::macos::UniqueCFRef<CFURLRef> url(CFURLCreateWithFileSystemPath(
      nullptr, path_string.get(), kCFURLPOSIXPathStyle, false));
  if (!url) {
    return false;
  }
  SecStaticCodeRef raw_static_code = nullptr;
  const OSStatus create_status =
      SecStaticCodeCreateWithPath(url.get(), kSecCSDefaultFlags, &raw_static_code);
  nexus_web::macos::UniqueCFRef<SecStaticCodeRef> static_code(raw_static_code);
  if (create_status != errSecSuccess || !static_code) {
    return false;
  }
  CFErrorRef error = nullptr;
  const OSStatus validity_status = SecStaticCodeCheckValidityWithErrors(
      static_code.get(), kSecCSNoNetworkAccess, nullptr, &error);
  nexus_web::macos::UniqueCFRef<CFErrorRef> owned_error(error);
  bool ok = false;
  if (validity_status == errSecSuccess) {
    CFDictionaryRef raw_info = nullptr;
    const OSStatus info_status =
        SecCodeCopySigningInformation(
            static_code.get(), kSecCSSigningInformation, &raw_info);
    nexus_web::macos::UniqueCFRef<CFDictionaryRef> info(raw_info);
    if (info_status == errSecSuccess && info) {
      CFTypeRef identifier_value =
          CFDictionaryGetValue(info.get(), kSecCodeInfoIdentifier);
      CFTypeRef unique_value = CFDictionaryGetValue(info.get(), kSecCodeInfoUnique);
      const bool identifier_ok =
          identifier_value &&
          CFGetTypeID(identifier_value) == CFStringGetTypeID();
      const bool unique_ok =
          unique_value && CFGetTypeID(unique_value) == CFDataGetTypeID();
      identity->identifier =
          identifier_ok
              ? CFStringToStdString(static_cast<CFStringRef>(identifier_value))
              : std::string();
      identity->cdhash =
          unique_ok ? CFDataToStdString(static_cast<CFDataRef>(unique_value))
                    : std::string();
      ok = !identity->identifier.empty() && !identity->cdhash.empty();
    }
  }
  return ok;
}

bool CurrentBrokerIdentity(CodeIdentity* identity) {
  static bool loaded = false;
  static bool valid = false;
  static CodeIdentity cached;
  if (!loaded) {
    SecCodeRef raw_self_code = nullptr;
    if (SecCodeCopySelf(kSecCSDefaultFlags, &raw_self_code) == errSecSuccess &&
        raw_self_code) {
      nexus_web::macos::UniqueCFRef<SecCodeRef> self_code(raw_self_code);
      valid = CopyCodeIdentity(self_code.get(), &cached);
    }
    loaded = true;
  }
  if (!valid || !identity) {
    return false;
  }
  *identity = cached;
  return true;
}

std::string CurrentExecutablePath() {
  uint32_t size = 0;
  _NSGetExecutablePath(nullptr, &size);
  if (size == 0) {
    return std::string();
  }
  std::string buffer(size, '\0');
  if (_NSGetExecutablePath(buffer.data(), &size) != 0) {
    return std::string();
  }
  buffer.resize(strlen(buffer.c_str()));
  char resolved[PATH_MAX] = {};
  if (realpath(buffer.c_str(), resolved)) {
    return std::string(resolved);
  }
  return buffer;
}

std::string DirName(std::string path) {
  while (path.size() > 1 && path.back() == '/') {
    path.pop_back();
  }
  const size_t slash = path.find_last_of('/');
  if (slash == std::string::npos) {
    return std::string();
  }
  if (slash == 0) {
    return "/";
  }
  return path.substr(0, slash);
}

std::string JoinPath(const std::string& left, const std::string& right) {
  if (left.empty()) {
    return right;
  }
  if (left.back() == '/') {
    return left + right;
  }
  return left + "/" + right;
}

std::vector<std::string> BundledResolverExecutablePaths() {
  const std::string broker_path = CurrentExecutablePath();
  const std::string macos_dir = DirName(broker_path);
  const std::string contents_dir = DirName(macos_dir);
  if (macos_dir.empty() || contents_dir.empty()) {
    return {};
  }
  const std::string frameworks_dir = JoinPath(contents_dir, "Frameworks");
  return {
      JoinPath(macos_dir, "NexusWebUIRuntime"),
      JoinPath(frameworks_dir,
               "NexusWebUIRuntime Helper.app/Contents/MacOS/"
               "NexusWebUIRuntime Helper"),
      JoinPath(frameworks_dir,
               "NexusWebUIRuntime Helper (Alerts).app/Contents/MacOS/"
               "NexusWebUIRuntime Helper (Alerts)"),
      JoinPath(frameworks_dir,
               "NexusWebUIRuntime Helper (GPU).app/Contents/MacOS/"
               "NexusWebUIRuntime Helper (GPU)"),
      JoinPath(frameworks_dir,
               "NexusWebUIRuntime Helper (Plugin).app/Contents/MacOS/"
               "NexusWebUIRuntime Helper (Plugin)"),
      JoinPath(frameworks_dir,
               "NexusWebUIRuntime Helper (Renderer).app/Contents/MacOS/"
               "NexusWebUIRuntime Helper (Renderer)"),
  };
}

const std::vector<CodeIdentity>& BundledResolverIdentities() {
  static bool loaded = false;
  static std::vector<CodeIdentity> identities;
  if (!loaded) {
    for (const std::string& path : BundledResolverExecutablePaths()) {
      CodeIdentity identity;
      if (CopyStaticCodeIdentity(path, &identity) &&
          AllowedPeerIdentifier(identity.identifier)) {
        identities.push_back(identity);
      }
    }
    loaded = true;
  }
  return identities;
}

bool MatchesBundledResolverCDHash(const CodeIdentity& peer_identity) {
  if (peer_identity.cdhash.empty()) {
    return false;
  }
  for (const CodeIdentity& bundled : BundledResolverIdentities()) {
    if (peer_identity.identifier == bundled.identifier &&
        peer_identity.cdhash == bundled.cdhash) {
      return true;
    }
  }
  return false;
}

bool SameSigningAuthorityAsBroker(const CodeIdentity& peer_identity) {
  CodeIdentity broker_identity;
  if (!CurrentBrokerIdentity(&broker_identity)) {
    return false;
  }
  if (broker_identity.team_identifier.empty()) {
    if (broker_identity.leaf_certificate_der.empty()) {
      return peer_identity.team_identifier.empty() &&
             peer_identity.leaf_certificate_der.empty() &&
             MatchesBundledResolverCDHash(peer_identity);
    }
    return peer_identity.leaf_certificate_der ==
           broker_identity.leaf_certificate_der;
  }
  return peer_identity.team_identifier == broker_identity.team_identifier;
}

}  // namespace

bool AuthorizeResolverPeer(xpc_object_t request) {
  SecCodeRef raw_peer_code = nullptr;
  if (SecCodeCreateWithXPCMessage(request, kSecCSDefaultFlags, &raw_peer_code) !=
          errSecSuccess ||
      !raw_peer_code) {
    return false;
  }
  nexus_web::macos::UniqueCFRef<SecCodeRef> peer_code(raw_peer_code);
  CodeIdentity peer_identity;
  const bool valid = CopyCodeIdentity(peer_code.get(), &peer_identity);
  return valid && AllowedPeerIdentifier(peer_identity.identifier) &&
         SameSigningAuthorityAsBroker(peer_identity);
}

}  // namespace nexus_web::frame_broker
