#include "surface/surface_client_context.h"
#include "common/surface/webui_upstream.h"

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <string>
#include <utility>

#include "include/base/cef_callback.h"
#include "include/cef_task.h"
#include "include/cef_values.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"
#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "common/surface/webui_context.h"
#include "common/surface/webui_page_delivery.h"
#include "common/contract/control_protocol.h"

namespace {

bool IsAllowedWebUIMessageFrame(CefRefPtr<CefFrame> frame) {
  return frame && frame->IsMain() &&
         nexus_web_helper::IsLocalWebUIFrameUrl(frame->GetURL().ToString());
}

}  // namespace

bool SurfaceClientContext::DeliverPageData(const ControlCommand& command) {
  CEF_REQUIRE_UI_THREAD();
  if (!manager_ || close_requested_ || !browser_ || !active_context_trusted_ || !initialization_.ready() ||
      !nexus_web_helper::PageDataMatches(command.page_data, manager_->upstream_epoch(),
      manager_->SurfaceCreationSequence(surface_id_), initialization_.generation(),
      active_document_id_, active_context_token_)) return true;
  if (!manager_->page_downstreams().Submit(surface_id_, browser_->GetMainFrame(), command.page_data)) {
    RequestClose(browser_, "page_data_forward_failed");
  }
  return true;
}

bool SurfaceClientContext::OnProcessMessageReceived(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  CEF_REQUIRE_UI_THREAD();
  if (!message) {
    return false;
  }
  const std::string name = message->GetName().ToString();
  if (name == nexus_web_helper::kPageDataProgressName) {
    if (manager_ && source_process == PID_RENDERER && frame && frame->IsMain())
      manager_->page_downstreams().Receive(frame, message->GetArgumentList());
    return true;
  }
  if (name == nexus_web_helper::kUpstreamRetiredName) {
    if (manager_ && source_process == PID_RENDERER && frame && frame->IsMain() &&
        !manager_->page_upstreams().Seal(frame, message->GetArgumentList()))
      RequestClose(browser, "invalid_upstream_retirement");
    return true;
  }
  if (name == kNexusWebUIContextCreatedMessageName ||
      name == kNexusWebUIContextReleasedMessageName ||
      name == kNexusWebUIContextInitializedMessageName ||
      name == kNexusWebUIContextDeferredMessageName ||
      name == kNexusWebUIContextFailedMessageName) {
    if (source_process != PID_RENDERER || !frame || !frame->IsMain()) {
      return true;
    }
    return HandleWebUIContextLifecycle(
        browser, frame, message,
        name);
  }
  if (name == kNexusWebTextFocusMessageName) {
    return HandleWebUITextFocusProcessMessage(frame, source_process, message);
  }
  if (name == kNexusWebUIMessageName) {
    return HandleWebUIProcessMessage(browser, frame, source_process, message);
  }
  return false;
}

bool SurfaceClientContext::HandleWebUITextFocusProcessMessage(
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  if (source_process != PID_RENDERER || !frame) {
    return true;
  }
  CefRefPtr<CefListValue> args = message->GetArgumentList();
  if (!args || args->GetSize() < 4 || args->GetType(0) != VTYPE_BOOL ||
      args->GetType(1) != VTYPE_BOOL || args->GetType(2) != VTYPE_STRING ||
      args->GetType(3) != VTYPE_STRING) {
    return true;
  }
  const std::string context_token = args->GetString(3).ToString();
  if (context_token.empty() || context_token != active_context_token_ ||
      !active_context_trusted_ || !initialization_.ready()) {
    return true;
  }
  const std::string payload = TextFocusJson(
      args->GetBool(0), args->GetBool(1), args->GetString(2).ToString());
  AppendWebUIEvent(
      "text_focus",
      ContextBoundWebUIMessageJson(
          context_token, EncodeBase64String(payload)));
  return true;
}

bool SurfaceClientContext::HandleWebUIProcessMessage(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  if (!manager_ || source_process != PID_RENDERER || !IsAllowedWebUIMessageFrame(frame)) return true;
  // Retired batches still settle their original endpoint; never dispatch them
  // through the replacement page or refund unknown in-flight CEF payloads.
  if (!manager_->page_upstreams().Receive(frame, message->GetArgumentList()) && !close_requested_)
    RequestClose(browser, "invalid_webui_upstream_batch");
  return true;
}

bool SurfaceClientContext::HandleWebUIContextLifecycle(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefProcessMessage> message,
    const std::string& name) {
  const bool created = name == kNexusWebUIContextCreatedMessageName;
  const bool released = name == kNexusWebUIContextReleasedMessageName;
  nexus_web_helper::WebUIContextProcessEvent event;
  if (!nexus_web_helper::ParseWebUIContextProcessEvent(
          message->GetArgumentList(), &event) ||
      event.session_id != surface_id_ ||
      event.runtime_protocol != nexus_web_helper::kNexusWebUIBinaryProtocol ||
      event.frame_id != frame->GetIdentifier().ToString()) {
    RequestClose(browser, "invalid_webui_context_identity");
    return true;
  }
  const bool trusted = nexus_web_helper::IsTrustedLocalWebUIDocument(
      source_url_, event.url);
  if (released && trusted && !event.failure.empty() &&
      event.identity.document_id == active_document_id_ &&
      event.identity.context_token == active_context_token_) {
    RequestClose(browser, ("page_cleanup_failed:" + event.failure).c_str());
    return true;
  }
  if (close_requested_) return true;
  if (created) {
    if (trusted && !AdmitPageContext(frame, event.identity)) {
      RequestClose(browser, "invalid_page_initialization_context");
      return true;
    }
    if (!trusted) initialization_.Reset();
    active_document_id_ = event.identity.document_id;
    active_context_token_ = event.identity.context_token;
    active_context_trusted_ = trusted;
    if (trusted) return true;
  } else if (!released) {
    if (!trusted || !initialization_.Matches(event.identity.document_id, event.identity.context_token)) return true;
    if (name == kNexusWebUIContextFailedMessageName) {
      RequestClose(browser, (event.failure == "communication" ? "page_communication_failed" :
          event.failure.compare(0, 13, "communication") == 0 ? "page_" + event.failure :
          "page_initialization_failed:" + event.failure).c_str());
      return true;
    }
    const auto completion = initialization_.Complete(event.identity.document_id, event.identity.context_token,
        name == kNexusWebUIContextDeferredMessageName, event.failure);
    if (completion == nexus_web_helper::PageInitialization::Completion::failed) {
      RequestClose(browser, ("page_initialization_failed:" + initialization_.deferred_failure()).c_str());
      return true;
    }
    if (completion != nexus_web_helper::PageInitialization::Completion::publish) return true;
    if (initialization_.deferred_pending()) {
      CefPostDelayedTask(TID_UI,
          base::BindOnce(&SurfaceClientContext::CheckPageInitializationDeadline,
              CefRefPtr<SurfaceClientContext>(this), initialization_.generation(), true),
          nexus_web_helper::kPageInitializationDeadlineMs);
    }
  }
  return PublishWebUIContextLifecycle(browser, frame, event, trusted, released);
}

bool SurfaceClientContext::PublishWebUIContextLifecycle(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    const nexus_web_helper::WebUIContextProcessEvent& event,
    bool trusted, bool released) {
  const std::string payload = EncodeBase64String(
      nexus_web_helper::WebUIContextLifecycleJson(
          nexus_web_helper::WebUIBrowserMetadata{
              surface_id_, surface_id_, source_url_,
              nexus_web_helper::kNexusWebUIBinaryProtocol,
          },
          event.identity, event.url,
          browser ? browser->GetIdentifier() : 0, event.frame_id, trusted, initialization_.generation()));
  if (manager_ &&
      !manager_->AppendWebUIEvent(
          surface_id_, released ? "context_released" : "context_created",
          payload, std::string())) {
    manager_->page_faults().Terminate(
        surface_id_, active_document_id_, "webui_context_event_overflow");
    RequestClose(browser, "webui_context_event_overflow");
    return true;
  }
  if (released) {
    if (event.identity.context_token == active_context_token_ &&
        event.identity.document_id == active_document_id_) {
      ClearContextIdentity();
      if (manager_) {
        manager_->UpdateResourceIdentity(surface_id_, std::string(),
                                         std::string());
      }
    }
    return true;
  }
  if (manager_) {
    manager_->UpdateResourceIdentity(
        surface_id_, trusted ? surface_id_ : std::string(),
        trusted ? active_document_id_ : std::string());
  }
  if (manager_) manager_->page_upstreams().Schedule();
  return true;
}

bool SurfaceClientContext::BeginPageCommunication() {
  if (!manager_ || !initialization_.Begin(manager_->page_faults(), surface_id_,
                                         manager_->SurfaceCreationSequence(surface_id_))) return false;
  if (!manager_->CanReservePageCommunication()) { initialization_.Reset(); return false; }
  CefPostDelayedTask(TID_UI,
      base::BindOnce(&SurfaceClientContext::CheckPageInitializationDeadline,
          CefRefPtr<SurfaceClientContext>(this), initialization_.generation(), false),
      nexus_web_helper::kPageInitializationDeadlineMs);
  return true;
}

bool SurfaceClientContext::AdmitPageContext(
    CefRefPtr<CefFrame> frame, const nexus_web_helper::WebUIContextIdentity& identity) {
  auto& ring = manager_->upstream().page_credits();
  if (!ring.Admit(surface_id_, identity.context_token, manager_->SurfaceCreationSequence(surface_id_),
                  initialization_.generation())) return false;
  if (!manager_->page_upstreams().Admit(surface_id_, identity.context_token, frame)) {
    ring.Retire(identity.context_token);
    return false;
  }
  nexus_web_helper::PageDataEnvelope downlink;
  downlink.helper_epoch = manager_->upstream_epoch();
  downlink.creation_sequence = manager_->SurfaceCreationSequence(surface_id_);
  downlink.page_generation = initialization_.generation();
  downlink.document_id = identity.document_id;
  downlink.context_token = identity.context_token;
  if (!initialization_.Bind(identity.document_id, identity.context_token) ||
      !manager_->page_downstreams().Admit(surface_id_, frame, downlink)) {
    ring.Retire(identity.context_token);
    manager_->page_upstreams().CancelAdmission(identity.context_token);
    return false;
  }
  return true;
}

nexus_web_helper::UpstreamWrite SurfaceClientContext::DispatchContextBoundWebUIMessage(
    CefRefPtr<CefFrame> frame, const nexus_web_helper::PageUpstreamMessage& message) {
  using nexus_web_helper::UpstreamWrite;
  if (close_requested_ || !manager_ || message.context_token.empty() ||
      message.context_token != active_context_token_ || !active_context_trusted_ ||
      !nexus_web_helper::IsTrustedLocalWebUIDocument(source_url_, frame ? frame->GetURL().ToString() : std::string()))
    return UpstreamWrite::kFailed;
  if (!initialization_.ready() || manager_->webui_outbox_.HasReliablePending(surface_id_))
    return UpstreamWrite::kBlocked;
  if (message.kind == "ordered" && message.coalesce_key == "@nexus.native_select")
    return message.latency == nexus_web_helper::LatencyPhase::kNone
        ? HandleNativeSelectMenuRequest(message.encoded_payload) : UpstreamWrite::kFailed;
  const std::string key = message.context_token + '\0' + message.coalesce_key;
  const auto now = nexus_web_helper::UpstreamNow();
  if (!page_operations_.Update(surface_id_, key, message.latency, now)) return UpstreamWrite::kFailed;
  if ((message.latency == nexus_web_helper::LatencyPhase::kRenew && !page_operations_.Contains(surface_id_, key)) ||
      message.encoded_payload.empty()) return UpstreamWrite::kAccepted;
  const bool accepted = manager_->upstream().AppendPageEvent(surface_id_, message.context_token, message.kind,
      PageUpstreamMessageJson(message.context_token, message.coalesce_key, message.encoded_payload,
          now + nexus_web_helper::kUpstreamDeadlineMs), now, message.latency == nexus_web_helper::LatencyPhase::kEnd);
  if (accepted) return UpstreamWrite::kAccepted;
  return manager_->upstream().last_append_blocked_by_backpressure() ? UpstreamWrite::kBlocked : UpstreamWrite::kFailed;
}

void SurfaceClientContext::ClearContextIdentity() {
  native_select_active_ = false;
  native_select_sequence_ = 0;
  native_select_result_.clear();
  native_select_key_.clear();
  if (manager_) manager_->CancelNativeSelectMenu(surface_id_);
  if (manager_) manager_->RetirePageCommunication(surface_id_, active_context_token_);
  initialization_.Reset();
  page_operations_.Clear();
  active_document_id_.clear();
  active_context_token_.clear();
  active_context_trusted_ = false;
}

void SurfaceClientContext::OnPageNavigation(CefRefPtr<CefBrowser> browser) {
  if (!manager_ || close_requested_ ||
      !nexus_web_helper::IsLocalWebUIFrameUrl(source_url_)) return;
  ClearContextIdentity();
  manager_->UpdateResourceIdentity(surface_id_, std::string(), std::string());
  if (!BeginPageCommunication()) RequestClose(browser, "page_communication_admission_exhausted");
}

void SurfaceClientContext::CheckPageInitializationDeadline(std::uint64_t generation, bool deferred) {
  CEF_REQUIRE_UI_THREAD();
  if (!close_requested_ && initialization_.Expire(generation, deferred))
    RequestClose(browser_,
        deferred ? "page_deferred_initialization_timeout" : "page_initialization_timeout");
}

void SurfaceClientContext::OnPageRendererTerminated(CefRefPtr<CefBrowser> browser) {
  RequestClose(browser, "webui_renderer_terminated");
}
