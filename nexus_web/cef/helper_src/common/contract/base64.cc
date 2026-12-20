#include "common/contract/base64.h"

#include <array>
#include <cstdint>

namespace {

constexpr char kBase64Alphabet[] =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

std::array<int, 256> BuildDecodeTable() {
  std::array<int, 256> table{};
  table.fill(-1);
  for (int index = 0; index < 64; ++index) {
    table[static_cast<unsigned char>(kBase64Alphabet[index])] = index;
  }
  return table;
}

}  // namespace

std::string DecodeBase64String(const std::string& encoded) {
  static const std::array<int, 256> kDecodeTable = BuildDecodeTable();

  std::string compact;
  compact.reserve(encoded.size());
  for (const unsigned char ch : encoded) {
    if (ch != ' ' && ch != '\n' && ch != '\r' && ch != '\t') {
      compact.push_back(static_cast<char>(ch));
    }
  }
  if (compact.empty()) {
    return std::string();
  }
  if (compact.size() % 4 != 0) {
    return std::string();
  }

  std::size_t padding = 0;
  if (compact.back() == '=') {
    ++padding;
  }
  if (compact.size() >= 2 && compact[compact.size() - 2] == '=') {
    ++padding;
  }
  const std::size_t data_size = compact.size() - padding;
  for (std::size_t index = 0; index < data_size; ++index) {
    if (kDecodeTable[static_cast<unsigned char>(compact[index])] < 0) {
      return std::string();
    }
  }
  for (std::size_t index = data_size; index < compact.size(); ++index) {
    if (compact[index] != '=') {
      return std::string();
    }
  }
  if ((padding == 1 &&
       (kDecodeTable[static_cast<unsigned char>(compact[data_size - 1])] & 0x3) !=
           0) ||
      (padding == 2 &&
       (kDecodeTable[static_cast<unsigned char>(compact[data_size - 1])] & 0xF) !=
           0)) {
    return std::string();
  }

  std::string result;
  result.reserve((compact.size() / 4) * 3 - padding);
  for (std::size_t index = 0; index < compact.size(); index += 4) {
    const std::uint32_t first = static_cast<std::uint32_t>(
        kDecodeTable[static_cast<unsigned char>(compact[index])]);
    const std::uint32_t second = static_cast<std::uint32_t>(
        kDecodeTable[static_cast<unsigned char>(compact[index + 1])]);
    const std::uint32_t third = compact[index + 2] == '='
                                    ? 0
                                    : static_cast<std::uint32_t>(kDecodeTable[
                                          static_cast<unsigned char>(
                                              compact[index + 2])]);
    const std::uint32_t fourth = compact[index + 3] == '='
                                     ? 0
                                     : static_cast<std::uint32_t>(kDecodeTable[
                                           static_cast<unsigned char>(
                                               compact[index + 3])]);
    const std::uint32_t value =
        (first << 18) | (second << 12) | (third << 6) | fourth;
    result.push_back(static_cast<char>((value >> 16) & 0xFF));
    if (compact[index + 2] != '=') {
      result.push_back(static_cast<char>((value >> 8) & 0xFF));
    }
    if (compact[index + 3] != '=') {
      result.push_back(static_cast<char>(value & 0xFF));
    }
  }
  return result;
}
