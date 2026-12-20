#include "common/runtime/resource_manifest.h"

#include <CommonCrypto/CommonDigest.h>

#include <iomanip>
#include <sstream>

namespace nexus_web_resource_scheme {

std::string Sha256Hex(const std::string& value) {
  unsigned char digest[CC_SHA256_DIGEST_LENGTH] = {};
  if (CC_SHA256(value.data(), static_cast<CC_LONG>(value.size()), digest) ==
      nullptr) {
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
