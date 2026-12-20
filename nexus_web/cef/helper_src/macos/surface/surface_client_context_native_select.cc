#include "surface/surface_client_context.h"

#include <cmath>
#include <cstdint>
#include <limits>
#include <string>
#include <utility>

#include "include/cef_parser.h"
#include "include/cef_values.h"
#include "include/wrapper/cef_helpers.h"
#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "common/contract/webui_limits.h"
#include "common/surface/webui_upstream.h"

namespace {
struct NativeSelectMenuPayload {
  std::string element_key;
  std::string operation;
  std::uint64_t sequence = 0;
  NativeSelectMenuRequest request;
};
bool ReadInt(CefRefPtr<CefDictionaryValue> dict, const char* key, int* out) {
  if (!dict || (dict->GetType(key) != VTYPE_INT && dict->GetType(key) != VTYPE_DOUBLE)) return false;
  const double value = dict->GetType(key) == VTYPE_INT ? dict->GetInt(key) : dict->GetDouble(key);
  if (!std::isfinite(value) || std::floor(value) != value ||
      value < std::numeric_limits<int>::min() || value > std::numeric_limits<int>::max()) return false;
  *out = static_cast<int>(value);
  return true;
}
bool ReadNativeSelectHeader(CefRefPtr<CefDictionaryValue> dict, NativeSelectMenuPayload* payload) {
  if (!dict || dict->GetType("version") != VTYPE_INT || dict->GetInt("version") != 2 ||
      (dict->GetType("sequence") != VTYPE_INT && dict->GetType("sequence") != VTYPE_DOUBLE) ||
      dict->GetType("elementKey") != VTYPE_STRING || dict->GetType("operation") != VTYPE_STRING) return false;
  const double sequence = dict->GetType("sequence") == VTYPE_INT ? dict->GetInt("sequence") : dict->GetDouble("sequence");
  if (!std::isfinite(sequence) || sequence <= 0 || sequence > 9007199254740991.0 || std::floor(sequence) != sequence)
    return false;
  payload->sequence = static_cast<std::uint64_t>(sequence);
  payload->element_key = dict->GetString("elementKey").ToString();
  payload->operation = dict->GetString("operation").ToString();
  if (payload->element_key.empty() || payload->element_key.size() > 128) return false;
  return true;
}
bool ReadNativeSelectOptions(CefRefPtr<CefDictionaryValue> dict, NativeSelectMenuRequest* request) {
  const auto options = dict->GetList("options");
  if (!options || !options->GetSize() || options->GetSize() > nexus_web_helper::kWebUINativeSelectMaxOptions ||
      request->selected_index < -1 || request->selected_index >= static_cast<int>(options->GetSize())) return false;
  for (std::size_t index = 0; index < options->GetSize(); ++index) {
    const auto option = options->GetDictionary(index);
    if (!option || option->GetType("label") != VTYPE_STRING || option->GetType("disabled") != VTYPE_BOOL ||
        option->GetType("selected") != VTYPE_BOOL) return false;
    NativeSelectMenuOption item{option->GetString("label").ToString(), option->GetBool("disabled"), option->GetBool("selected")};
    if (item.label.empty()) item.label = " ";
    request->options.push_back(std::move(item));
  }
  return true;
}
bool ParseNativeSelectMenuPayload(const std::string& encoded, NativeSelectMenuPayload* payload) {
  if (encoded.empty() || encoded.size() > kMaxWebUIMessagePayloadBytes) return false;
  const auto bytes = CefBase64Decode(encoded);
  if (!bytes || !bytes->GetSize()) return false;
  std::string json(bytes->GetSize(), '\0');
  bytes->GetData(json.data(), json.size(), 0);
  const auto value = CefParseJSON(json, JSON_PARSER_RFC);
  if (!value || value->GetType() != VTYPE_DICTIONARY) return false;
  const auto dict = value->GetDictionary();
  if (!ReadNativeSelectHeader(dict, payload)) return false;
  if (payload->operation == "cancel") return true;
  if (payload->operation != "open" || !ReadInt(dict, "selectedIndex", &payload->request.selected_index)) return false;
  const auto anchor = dict->GetDictionary("anchor");
  if (!ReadInt(anchor, "x", &payload->request.anchor_x_dip) ||
      !ReadInt(anchor, "y", &payload->request.anchor_y_dip) ||
      !ReadInt(anchor, "width", &payload->request.anchor_width_dip) ||
      !ReadInt(anchor, "height", &payload->request.anchor_height_dip) ||
      payload->request.anchor_width_dip <= 0 || payload->request.anchor_height_dip <= 0) return false;
  return ReadNativeSelectOptions(dict, &payload->request);
}
const char* OutcomeName(NativeSelectMenuOutcome outcome) {
  switch (outcome) {
    case NativeSelectMenuOutcome::kSelected: return "selected";
    case NativeSelectMenuOutcome::kDismissed: return "dismissed";
    case NativeSelectMenuOutcome::kCancelled: return "cancelled";
    case NativeSelectMenuOutcome::kFailed: return "failed";
  }
  return "failed";
}
}  // namespace

nexus_web_helper::UpstreamWrite SurfaceClientContext::HandleNativeSelectMenuRequest(const std::string& encoded_payload) {
  CEF_REQUIRE_UI_THREAD();
  using nexus_web_helper::UpstreamWrite;
  NativeSelectMenuPayload payload;
  if (!manager_ || !ParseNativeSelectMenuPayload(encoded_payload, &payload)) return UpstreamWrite::kFailed;
  if (payload.operation == "cancel") {
    if (native_select_active_ && payload.sequence == native_select_sequence_ && payload.element_key == native_select_key_)
      manager_->CancelNativeSelectMenu(surface_id_);
    return UpstreamWrite::kAccepted;
  }
  if (payload.sequence <= native_select_sequence_) return UpstreamWrite::kAccepted;
  // One page operation owns its request, actual menu and pending terminal result.
  if (native_select_active_) return UpstreamWrite::kFailed;
  const auto token = active_context_token_;
  const auto sequence = payload.sequence;
  CefRefPtr<SurfaceClientContext> self(this);
  const auto opened = manager_->ShowNativeSelectMenu(surface_id_, payload.request,
      [self, token, sequence](const NativeSelectMenuResult& result) {
        self->CompleteNativeSelectMenu(token, sequence, result);
      });
  // Refresh can bind the next document while AppKit is still unwinding its
  // cancelled menu. Retain this request in the existing queue with its deadline.
  if (opened == NativeSelectMenuOpen::kClosing) return UpstreamWrite::kBlocked;
  native_select_active_ = true;
  native_select_sequence_ = payload.sequence;
  native_select_key_ = payload.element_key;
  if (opened == NativeSelectMenuOpen::kFailed)
    CompleteNativeSelectMenu(token, sequence, {NativeSelectMenuOutcome::kFailed, -1});
  return UpstreamWrite::kAccepted;
}

void SurfaceClientContext::CompleteNativeSelectMenu(const std::string& token, std::uint64_t sequence,
                                                   const NativeSelectMenuResult& result) {
  CEF_REQUIRE_UI_THREAD();
  if (!native_select_active_ || active_context_token_ != token || native_select_sequence_ != sequence ||
      !native_select_result_.empty()) return;
  const std::string json = "{\"channel\":\"@nexus.native_select\",\"version\":2,\"sequence\":" +
      std::to_string(sequence) + ",\"elementKey\":\"" + JsonEscape(native_select_key_) +
      "\",\"status\":\"" + OutcomeName(result.outcome) + "\",\"selectedIndex\":" + std::to_string(result.selected_index) + "}";
  native_select_result_ = EncodeBase64String(json);
  native_select_deadline_ = nexus_web_helper::UpstreamNow() + nexus_web_helper::kUpstreamDeadlineMs;
  FlushNativeSelectResult();
}

void SurfaceClientContext::FlushNativeSelectResult() {
  CEF_REQUIRE_UI_THREAD();
  if (!manager_ || close_requested_ || !native_select_active_ || native_select_result_.empty()) return;
  const auto now = nexus_web_helper::UpstreamNow();
  if (now >= native_select_deadline_) { RequestClose(browser_, "native_select_result_expired"); return; }
  if (manager_->webui_outbox_.HasReliablePending(surface_id_)) return;
  const bool accepted = manager_->upstream().AppendPageEvent(surface_id_, active_context_token_, "ordered",
      PageUpstreamMessageJson(active_context_token_, "@nexus.native_select", native_select_result_, native_select_deadline_), now, false);
  if (accepted) {
    native_select_result_.clear();
    native_select_active_ = false;
  } else if (!manager_->upstream().last_append_blocked_by_backpressure()) {
    RequestClose(browser_, "native_select_result_failed");
  }
}
