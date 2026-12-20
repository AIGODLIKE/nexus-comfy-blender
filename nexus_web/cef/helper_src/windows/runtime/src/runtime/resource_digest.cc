#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <bcrypt.h>

#include "common/runtime/resource_manifest.h"

#include <iomanip>
#include <sstream>

namespace nexus_web_resource_scheme {

std::string Sha256Hex(const std::string& value) {
  unsigned char digest[32] = {};
  // Predefined providers avoid provider discovery after renderer lockdown.
  if (BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0,
                 reinterpret_cast<PUCHAR>(const_cast<char*>(value.data())),
                 static_cast<ULONG>(value.size()), digest, sizeof(digest)) != 0) {
    return std::string();
  }
  std::ostringstream out;
  out << std::hex;
  for (unsigned char byte : digest) {
    out << std::setw(2) << std::setfill('0') << static_cast<int>(byte);
  }
  return out.str();
}

}  // namespace nexus_web_resource_scheme
