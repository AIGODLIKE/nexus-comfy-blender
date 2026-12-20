#ifndef NEXUS_WEB_UI_RUNTIME_WIN_HMAC_H_
#define NEXUS_WEB_UI_RUNTIME_WIN_HMAC_H_

#include <cstdint>
#include <string>
#include <vector>

// Compute HMAC-SHA256(key, message) and return it as lowercase hex (64 chars).
// Returns an empty string on failure. Uses the OS CNG (BCrypt) provider so it
// stays byte-identical with the native bridge verifier.
std::string HmacSha256Hex(const std::vector<std::uint8_t>& key,
                          const std::string& message);

// Decode an ASCII hex string into raw bytes. Returns an empty vector when the
// input has odd length or contains a non-hex character.
std::vector<std::uint8_t> DecodeHexBytes(const std::string& hex);

#endif  // NEXUS_WEB_UI_RUNTIME_WIN_HMAC_H_
