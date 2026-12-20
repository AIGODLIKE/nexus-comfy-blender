#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <bcrypt.h>

#include "win/hmac.h"
#include "win/scoped_resources.h"

#ifndef STATUS_SUCCESS
#define STATUS_SUCCESS ((NTSTATUS)0x00000000L)
#endif

namespace {

constexpr char kHexDigits[] = "0123456789abcdef";

int HexNibble(char c) {
  if (c >= '0' && c <= '9') {
    return c - '0';
  }
  if (c >= 'a' && c <= 'f') {
    return c - 'a' + 10;
  }
  if (c >= 'A' && c <= 'F') {
    return c - 'A' + 10;
  }
  return -1;
}

BCRYPT_ALG_HANDLE OpenSharedHmacSha256Algorithm() {
  BCRYPT_ALG_HANDLE algorithm = nullptr;
  if (BCryptOpenAlgorithmProvider(&algorithm, BCRYPT_SHA256_ALGORITHM, nullptr,
                                  BCRYPT_ALG_HANDLE_HMAC_FLAG) !=
      STATUS_SUCCESS) {
    return nullptr;
  }
  return algorithm;
}

BCRYPT_ALG_HANDLE SharedHmacSha256Algorithm() {
  // Retain the CNG provider handle for the helper process lifetime instead of
  // calling BCryptCloseAlgorithmProvider from a static destructor under the
  // Windows DLL loader lock during DLL_PROCESS_DETACH.
  static const BCRYPT_ALG_HANDLE kAlgorithm = OpenSharedHmacSha256Algorithm();
  return kAlgorithm;
}

}  // namespace

std::string HmacSha256Hex(const std::vector<std::uint8_t>& key,
                          const std::string& message) {
  BCRYPT_ALG_HANDLE algorithm = SharedHmacSha256Algorithm();
  nexus_web_helper::ScopedBcryptAlgorithm fallback_algorithm;
  if (algorithm == nullptr) {
    if (BCryptOpenAlgorithmProvider(fallback_algorithm.Out(),
                                    BCRYPT_SHA256_ALGORITHM, nullptr,
                                    BCRYPT_ALG_HANDLE_HMAC_FLAG) !=
        STATUS_SUCCESS) {
      return std::string();
    }
    algorithm = fallback_algorithm.Get();
  }

  std::string result;
  nexus_web_helper::ScopedBcryptHash hash;
  // BCrypt requires a non-null secret pointer even when the key length is 0.
  unsigned char empty_key = 0;
  PUCHAR key_pointer = key.empty()
                           ? &empty_key
                           : const_cast<PUCHAR>(key.data());
  if (BCryptCreateHash(algorithm, hash.Out(), nullptr, 0, key_pointer,
                       static_cast<ULONG>(key.size()), 0) == STATUS_SUCCESS) {
    unsigned char digest[32] = {};
    if (BCryptHashData(hash.Get(),
                       reinterpret_cast<PUCHAR>(const_cast<char*>(message.data())),
                       static_cast<ULONG>(message.size()), 0) == STATUS_SUCCESS &&
        BCryptFinishHash(hash.Get(), digest, sizeof(digest), 0) == STATUS_SUCCESS) {
      result.resize(sizeof(digest) * 2);
      for (size_t index = 0; index < sizeof(digest); ++index) {
        result[index * 2] = kHexDigits[(digest[index] >> 4) & 0x0F];
        result[index * 2 + 1] = kHexDigits[digest[index] & 0x0F];
      }
    }
  }
  return result;
}

std::vector<std::uint8_t> DecodeHexBytes(const std::string& hex) {
  if (hex.empty() || (hex.size() % 2) != 0) {
    return {};
  }
  std::vector<std::uint8_t> bytes;
  bytes.reserve(hex.size() / 2);
  for (size_t index = 0; index < hex.size(); index += 2) {
    const int high = HexNibble(hex[index]);
    const int low = HexNibble(hex[index + 1]);
    if (high < 0 || low < 0) {
      return {};
    }
    bytes.push_back(static_cast<std::uint8_t>((high << 4) | low));
  }
  return bytes;
}
