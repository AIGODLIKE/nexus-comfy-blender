#include "common/contract/page_data.h"
#include <charconv>
#include "common/contract/base64.h"
#include "common/contract/standard_output_encoding.h"

namespace nexus_web_helper {
namespace {
bool Positive(const std::string& text, std::uint64_t* value) {
  const auto result = std::from_chars(text.data(), text.data() + text.size(), *value);
  return result.ec == std::errc() && result.ptr == text.data() + text.size() && *value > 0;
}
bool Identity(const std::string& encoded, std::string* value) {
  if (encoded.empty() || encoded.size() > 172) return false;
  *value = DecodeBase64String(encoded);
  return !value->empty() && value->size() <= 128 && value->find('\0') == std::string::npos &&
      EncodeBase64String(*value) == encoded;
}
}
bool ValidPageDataMessage(const PageDataMessage& message) {
  const auto& body = message.payload;
  if ((message.route != "response" && message.route != "host") || body.empty() ||
      body.size() > kPageDataMaxItemBytes || body.size() % 4) return false;
  std::size_t padding = 0;
  for (const char c : body) {
    if (c == '=') { if (++padding > 2) return false; }
    else if (padding || !((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
             (c >= '0' && c <= '9') || c == '+' || c == '/')) return false;
  }
  return padding < body.size();
}
bool ParsePageData(std::istream& stream, PageDataEnvelope* envelope) {
  PageDataEnvelope parsed;
  std::string epoch, creation, generation, document, context, end, deadline, count;
  std::uint64_t items = 0, deadline_value = 0;
  if (!(stream >> epoch >> creation >> generation >> document >> context >> end >> deadline >> count) ||
      !Positive(epoch, &parsed.helper_epoch) || !Positive(creation, &parsed.creation_sequence) ||
      !Positive(generation, &parsed.page_generation) || !Positive(count, &items) || items > kPageDataMaxItems ||
      !Identity(document, &parsed.document_id) || !Identity(context, &parsed.context_token) ||
      !Positive(end, &parsed.delivery_end) || !Positive(deadline, &deadline_value) ||
      deadline_value > INT64_MAX || parsed.delivery_end < items) return false;
  parsed.deadline = static_cast<std::int64_t>(deadline_value);
  std::size_t bytes = 0;
  for (std::uint64_t index = 0; index < items; ++index) {
    PageDataMessage message;
    if (!(stream >> message.route >> message.payload) || !ValidPageDataMessage(message)) return false;
    bytes += message.payload.size();
    if (bytes > kPageDataMaxBytes) return false;
    parsed.messages.push_back(std::move(message));
  }
  std::string extra;
  if (stream >> extra) return false;
  *envelope = std::move(parsed);
  return true;
}
}  // namespace nexus_web_helper
