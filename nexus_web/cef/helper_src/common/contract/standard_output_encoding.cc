#include "common/contract/standard_output_encoding.h"

#include <cstdint>

namespace {

constexpr char kBase64Alphabet[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

}  // namespace

std::string EncodeBase64String(const std::string& value) {
  std::string result;
  std::uint32_t accumulator = 0;
  int bits = -6;
  for (const unsigned char ch : value) {
    accumulator = (accumulator << 8) | static_cast<std::uint32_t>(ch);
    bits += 8;
    while (bits >= 0) {
      result.push_back(kBase64Alphabet[(accumulator >> bits) & 0x3F]);
      bits -= 6;
    }
  }
  if (bits > -6) {
    result.push_back(kBase64Alphabet[((accumulator << 8) >> (bits + 8)) & 0x3F]);
  }
  while ((result.size() % 4u) != 0u) {
    result.push_back('=');
  }
  return result;
}
