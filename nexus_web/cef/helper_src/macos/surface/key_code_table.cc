#include "surface/key_code_table.h"

namespace {

using nexus_web_helper::KeyEventCharacters;
using nexus_web_helper::PlatformKeyEvent;
using nexus_web_helper::ProtocolKey;

struct MacKeyEventEntry {
  ProtocolKey key;
  int native_key_code;
  KeyEventCharacters characters;
};

constexpr MacKeyEventEntry kMacKeyEvents[] = {
    {ProtocolKey::kBackspace, 51, {u'\x7F', u'\x7F'}},
    {ProtocolKey::kTab, 48, {u'\t', u'\x19'}},
    {ProtocolKey::kEnter, 36, {}},
    {ProtocolKey::kSpace, 49, {}},
    {ProtocolKey::kEscape, 53, {u'\x1B', u'\x1B'}},
    {ProtocolKey::kDelete, 117, {u'\uF728', u'\uF728'}},
    {ProtocolKey::kInsert, 114, {u'\uF727', u'\uF727'}},
    {ProtocolKey::kLeft, 123, {u'\uF702', u'\uF702'}},
    {ProtocolKey::kUp, 126, {u'\uF700', u'\uF700'}},
    {ProtocolKey::kRight, 124, {u'\uF703', u'\uF703'}},
    {ProtocolKey::kDown, 125, {u'\uF701', u'\uF701'}},
    {ProtocolKey::kHome, 115, {u'\uF729', u'\uF729'}},
    {ProtocolKey::kEnd, 119, {u'\uF72B', u'\uF72B'}},
    {ProtocolKey::kPageUp, 116, {u'\uF72C', u'\uF72C'}},
    {ProtocolKey::kPageDown, 121, {u'\uF72D', u'\uF72D'}},
    {ProtocolKey::kDigit0, 29, {}},
    {ProtocolKey::kDigit1, 18, {}},
    {ProtocolKey::kDigit2, 19, {}},
    {ProtocolKey::kDigit3, 20, {}},
    {ProtocolKey::kDigit4, 21, {}},
    {ProtocolKey::kDigit5, 23, {}},
    {ProtocolKey::kDigit6, 22, {}},
    {ProtocolKey::kDigit7, 26, {}},
    {ProtocolKey::kDigit8, 28, {}},
    {ProtocolKey::kDigit9, 25, {}},
    {ProtocolKey::kNumpad0, 82, {}},
    {ProtocolKey::kNumpad1, 83, {}},
    {ProtocolKey::kNumpad2, 84, {}},
    {ProtocolKey::kNumpad3, 85, {}},
    {ProtocolKey::kNumpad4, 86, {}},
    {ProtocolKey::kNumpad5, 87, {}},
    {ProtocolKey::kNumpad6, 88, {}},
    {ProtocolKey::kNumpad7, 89, {}},
    {ProtocolKey::kNumpad8, 91, {}},
    {ProtocolKey::kNumpad9, 92, {}},
    {ProtocolKey::kNumpadEnter, 76, {}},
    {ProtocolKey::kNumpadPeriod, 65, {}},
    {ProtocolKey::kNumpadSlash, 75, {}},
    {ProtocolKey::kNumpadAsterix, 67, {}},
    {ProtocolKey::kNumpadMinus, 78, {}},
    {ProtocolKey::kNumpadPlus, 69, {}},
    {ProtocolKey::kComma, 43, {}},
    {ProtocolKey::kPeriod, 47, {}},
    {ProtocolKey::kSemiColon, 41, {}},
    {ProtocolKey::kQuote, 39, {}},
    {ProtocolKey::kAccentGrave, 50, {}},
    {ProtocolKey::kMinus, 27, {}},
    {ProtocolKey::kEqual, 24, {}},
    {ProtocolKey::kLeftBracket, 33, {}},
    {ProtocolKey::kRightBracket, 30, {}},
    {ProtocolKey::kBackSlash, 42, {}},
    {ProtocolKey::kSlash, 44, {}},
    {ProtocolKey::kF1, 122, {u'\uF704', u'\uF704'}},
    {ProtocolKey::kF2, 120, {u'\uF705', u'\uF705'}},
    {ProtocolKey::kF3, 99, {u'\uF706', u'\uF706'}},
    {ProtocolKey::kF4, 118, {u'\uF707', u'\uF707'}},
    {ProtocolKey::kF5, 96, {u'\uF708', u'\uF708'}},
    {ProtocolKey::kF6, 97, {u'\uF709', u'\uF709'}},
    {ProtocolKey::kF7, 98, {u'\uF70A', u'\uF70A'}},
    {ProtocolKey::kF8, 100, {u'\uF70B', u'\uF70B'}},
    {ProtocolKey::kF9, 101, {u'\uF70C', u'\uF70C'}},
    {ProtocolKey::kF10, 109, {u'\uF70D', u'\uF70D'}},
    {ProtocolKey::kF11, 103, {u'\uF70E', u'\uF70E'}},
    {ProtocolKey::kF12, 111, {u'\uF70F', u'\uF70F'}},
    {ProtocolKey::kShiftLeft, 56, {}},
    {ProtocolKey::kShiftRight, 60, {}},
    {ProtocolKey::kControlLeft, 59, {}},
    {ProtocolKey::kControlRight, 62, {}},
    {ProtocolKey::kAltLeft, 58, {}},
    {ProtocolKey::kAltRight, 61, {}},
    {ProtocolKey::kMeta, 55, {}},
};

constexpr int kMacLetterNativeKeyCodes[] = {
    0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46,
    45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6,
};

}  // namespace

nexus_web_helper::PlatformKeyEvent ResolveMacKeyEvent(
    nexus_web_helper::ProtocolKey key,
    char lower_letter,
    int windows_key_code) {
  (void)windows_key_code;
  if (key == nexus_web_helper::ProtocolKey::kLetter && lower_letter >= 'a' &&
      lower_letter <= 'z') {
    return {kMacLetterNativeKeyCodes[lower_letter - 'a'], false, {}};
  }
  for (const auto& entry : kMacKeyEvents) {
    if (entry.key == key) {
      const bool has_override = entry.characters.unmodified != 0 ||
                                entry.characters.shifted != 0;
      return {entry.native_key_code, has_override, entry.characters};
    }
  }
  return {};
}
