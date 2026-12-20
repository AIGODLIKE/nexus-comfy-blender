#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "runtime/helper_runtime.h"

#include <windows.h>

#include <cstddef>
#include <cstdint>
#include <sstream>
#include <string>
#include <utility>

#include "common/contract/event_payload.h"
#include "common/contract/standard_output_encoding.h"
#include "common/surface/webui_context.h"
#include "include/base/cef_callback.h"
#include "include/wrapper/cef_closure_task.h"
#include "include/wrapper/cef_helpers.h"

namespace {

std::string ContextFailureReason(const std::string& failure) {
  if (failure == "communication") return "page_communication_failed";
  if (failure.compare(0, 13, "communication") == 0) return "page_" + failure;
  return "page_initialization_failed:" + failure;
}

}  // namespace

bool HelperRuntime::OnProcessMessageReceived(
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
    if (source_process == PID_RENDERER && frame && frame->IsMain())
      page_downstreams_->Receive(frame, message->GetArgumentList());
    return true;
  }
  if (name == nexus_web_helper::kUpstreamRetiredName) {
    if (source_process == PID_RENDERER && frame && frame->IsMain() &&
        !page_upstreams_->Seal(frame, message->GetArgumentList()))
      ForceCloseSurfaceBrowser(browser, "invalid_upstream_retirement");
    return true;
  }
  const auto context_kind = nexus_web_helper::ClassifyWebUIContextMessage(name);
  if (context_kind != nexus_web_helper::WebUIContextMessageKind::kUnknown) {
    if (source_process != PID_RENDERER || !frame || !frame->IsMain()) {
      return true;
    }
    SurfaceState* surface = SurfaceForBrowser(browser);
    if (surface == nullptr) {
      return true;
    }
    return HandleWebUIContextLifecycle(surface, browser, frame, message,
                                       context_kind);
  }
  if (name == kNexusWebTextFocusMessageName) {
    return HandleWebUITextFocusProcessMessage(
        browser, frame, source_process, message);
  }
  if (name == kNexusWebUIMessageName) {
    return HandleWebUIProcessMessage(
        browser, frame, source_process, message);
  }
  return false;
}

bool HelperRuntime::HandleWebUITextFocusProcessMessage(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  if (source_process != PID_RENDERER || !frame) {
    return true;
  }
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (surface == nullptr) {
    return true;
  }
  nexus_web_helper::WebUITextFocusProcessEvent event;
  if (nexus_web_helper::ParseWebUITextFocusProcessEvent(
          message->GetArgumentList(), &event) &&
      event.context_token == surface->active_context_token &&
      surface->active_context_trusted && surface->initialization.ready() &&
      !surface->active_context_token.empty()) {
    const std::string payload =
        TextFocusJson(event.focused, event.editable, event.element_tag);
    AppendWebUIEvent(
        surface->surface_id, "text_focus",
        ContextBoundWebUIMessageJson(
            surface->active_context_token,
            EncodeBase64String(payload)));
  }
  return true;
}

bool HelperRuntime::HandleWebUIProcessMessage(
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefProcessId source_process,
    CefRefPtr<CefProcessMessage> message) {
  if (source_process != PID_RENDERER || !frame || !frame->IsMain()) {
    return true;
  }
  if (!page_upstreams_->Receive(frame, message->GetArgumentList())) {
    auto* surface = SurfaceForBrowser(browser);
    if (surface && !surface->close_requested)
      ForceCloseSurfaceBrowser(browser, "invalid_webui_upstream_batch");
  }
  return true;
}

bool HelperRuntime::HandleWebUIContextLifecycle(
    SurfaceState* surface,
    CefRefPtr<CefBrowser> browser,
    CefRefPtr<CefFrame> frame,
    CefRefPtr<CefProcessMessage> message,
    nexus_web_helper::WebUIContextMessageKind kind) {
  using ContextKind = nexus_web_helper::WebUIContextMessageKind;
  const bool created = kind == ContextKind::kCreated;
  const bool released = kind == ContextKind::kReleased;
  nexus_web_helper::WebUIContextProcessEvent event;
  if (surface == nullptr ||
      !nexus_web_helper::ParseWebUIContextProcessEvent(
          message->GetArgumentList(), &event) ||
      !event.Matches(surface->surface_id, frame->GetIdentifier().ToString())) {
    ForceCloseSurfaceBrowser(browser, "invalid_webui_context_identity");
    return true;
  }
  const bool trusted = nexus_web_helper::IsTrustedLocalWebUIDocument(
      surface->source_url, event.url);
  if (released && trusted && !event.failure.empty() &&
      event.identity.Matches(surface->active_document_id,
                             surface->active_context_token)) {
    ForceCloseSurfaceBrowser(browser, ("page_cleanup_failed:" + event.failure).c_str());
    return true;
  }
  if (surface->close_requested) return true;
  if (created) {
    if (trusted && !AdmitPageContext(surface, frame, event.identity)) return true;
    if (!trusted) surface->initialization.Reset();
    surface->active_document_id = event.identity.document_id;
    surface->active_context_token = event.identity.context_token;
    surface->active_context_trusted = trusted;
    if (trusted) return true;
  } else if (!released) {
    if (!trusted || !surface->initialization.Matches(event.identity.document_id, event.identity.context_token)) return true;
    if (kind == ContextKind::kFailed) {
      ForceCloseSurfaceBrowser(browser, ContextFailureReason(event.failure).c_str());
      return true;
    }
    const auto completion = surface->initialization.Complete(event.identity.document_id, event.identity.context_token,
        kind == ContextKind::kDeferred, event.failure);
    if (completion == nexus_web_helper::PageInitialization::Completion::failed) {
      ForceCloseSurfaceBrowser(browser, ("page_initialization_failed:" + surface->initialization.deferred_failure()).c_str());
      return true;
    }
    if (completion != nexus_web_helper::PageInitialization::Completion::publish) return true;
    if (surface->initialization.deferred_pending()) {
      CefPostDelayedTask(TID_UI,
          base::BindOnce(&HelperRuntime::CheckPageInitializationDeadline,
              CefRefPtr<HelperRuntime>(this), surface->surface_id, surface->initialization.generation(), true),
          nexus_web_helper::kPageInitializationDeadlineMs);
    }
  }
  return PublishWebUIContextLifecycle(surface, browser, event, trusted, released);
}

bool HelperRuntime::BeginPageCommunication(SurfaceState* surface) {
  if (!surface->initialization.Begin(upstream_sink_.page_faults(), surface->surface_id, surface->surface_sequence)) return false;
  std::size_t pending = 0;
  for (const auto& item : surfaces_)
    if (item.second.initialization.active() && item.second.active_context_token.empty()) ++pending;
  if (page_upstreams_->queue().CanReserve(pending) && upstream_sink_.page_credits().CanReserve(pending) &&
      page_downstreams_->CanReserve(pending)) return true;
  return false;
}

bool HelperRuntime::AdmitPageContext(SurfaceState* surface, CefRefPtr<CefFrame> frame,
    const nexus_web_helper::WebUIContextIdentity& identity) {
  const bool ring = upstream_sink_.page_credits().Admit(surface->surface_id, identity.context_token,
      surface->surface_sequence, surface->initialization.generation());
  if (!ring || !page_upstreams_->Admit(surface->surface_id, identity.context_token, frame)) {
    if (ring) upstream_sink_.page_credits().Retire(identity.context_token);
    ForceCloseSurfaceBrowser(surface->browser, "webui_upstream_admission_exhausted");
    return false;
  }
  nexus_web_helper::PageDataEnvelope downlink;
  downlink.helper_epoch = options_.upstream_epoch;
  downlink.creation_sequence = surface->surface_sequence;
  downlink.page_generation = surface->initialization.generation();
  downlink.document_id = identity.document_id;
  downlink.context_token = identity.context_token;
  if (!surface->initialization.Bind(identity.document_id, identity.context_token) ||
      !page_downstreams_->Admit(surface->surface_id, frame, downlink)) {
    upstream_sink_.page_credits().Retire(identity.context_token);
    page_upstreams_->CancelAdmission(identity.context_token);
    ForceCloseSurfaceBrowser(surface->browser, "invalid_page_initialization_context");
    return false;
  }
  return true;
}

bool HelperRuntime::PublishWebUIContextLifecycle(
    SurfaceState* surface,
    CefRefPtr<CefBrowser> browser,
    const nexus_web_helper::WebUIContextProcessEvent& event,
    bool trusted, bool released) {
  const std::string payload = EncodeBase64String(
      nexus_web_helper::WebUIContextLifecycleJson(
          nexus_web_helper::WebUIBrowserMetadata{
              surface->surface_id,
              surface->surface_id,
              surface->source_url,
              nexus_web_helper::kNexusWebUIBinaryProtocol,
          },
          event.identity, event.url,
          browser ? browser->GetIdentifier() : 0, event.frame_id, trusted, surface->initialization.generation()));
  if (!AppendWebUIEvent(
          surface->surface_id,
          released ? "context_released" : "context_created",
          payload)) {
    upstream_sink_.page_faults().Terminate(
        surface->surface_id, surface->active_document_id, "webui_context_event_overflow");
    ForceCloseSurfaceBrowser(browser, "webui_context_event_overflow");
    return true;
  }
  if (released) {
    if (event.identity.Matches(surface->active_document_id,
                               surface->active_context_token)) {
      ClearContextIdentity(surface);
      UpdateResourceIdentity(surface->surface_id, std::string(),
                             std::string());
    }
    return true;
  }
  UpdateResourceIdentity(
      surface->surface_id,
      trusted ? surface->surface_id : std::string(),
      trusted ? surface->active_document_id : std::string());
  page_upstreams_->Schedule();
  return true;
}

nexus_web_helper::UpstreamWrite HelperRuntime::DispatchContextBoundWebUIMessage(
    const std::string& surface_id, CefRefPtr<CefFrame> frame,
    const nexus_web_helper::PageUpstreamMessage& message) {
  using nexus_web_helper::UpstreamWrite;
  auto* surface = SurfaceForId(surface_id);
  if (finished_ || !surface || surface->close_requested ||
      message.context_token != surface->active_context_token || !surface->active_context_trusted)
    return UpstreamWrite::kFailed;
  if (!surface->initialization.ready()) return UpstreamWrite::kBlocked;
  if (webui_event_outbox_.HasReliablePending(surface_id)) return UpstreamWrite::kBlocked;
  if (!nexus_web_helper::IsTrustedLocalWebUIDocument(surface->source_url,
      frame ? frame->GetURL().ToString() : std::string())) return UpstreamWrite::kFailed;
  const auto scoped_key = message.context_token + '\0' + message.coalesce_key;
  if (!interactive_timer_resolution_.Update(surface_id, scoped_key, message.latency))
    return UpstreamWrite::kFailed;
  if ((message.latency == nexus_web_helper::LatencyPhase::kRenew &&
       !interactive_timer_resolution_.HasDemand(surface_id, scoped_key)) || message.encoded_payload.empty())
    return UpstreamWrite::kAccepted;
  const bool accepted = upstream_sink_.AppendPageEvent(surface_id, message.context_token, message.kind,
      PageUpstreamMessageJson(message.context_token, message.coalesce_key, message.encoded_payload,
          nexus_web_helper::UpstreamNow() + nexus_web_helper::kUpstreamDeadlineMs), nexus_web_helper::UpstreamNow(),
      message.latency == nexus_web_helper::LatencyPhase::kEnd);
  if (accepted) return UpstreamWrite::kAccepted;
  return upstream_sink_.last_append_blocked_by_backpressure() ? UpstreamWrite::kBlocked : UpstreamWrite::kFailed;
}

void HelperRuntime::ForceCloseSurfaceBrowser(CefRefPtr<CefBrowser> browser,
                                             const char* reason) {
  if (reason != nullptr) {
    // In-memory only: the reason is surfaced through StatusJson, never
    // written to disk from this hot path.
    last_force_close_reason_ = reason;
    ++force_close_reason_counts_[reason];
  }
  if (browser) {
    SurfaceState* surface = SurfaceForBrowser(browser);
    if (surface != nullptr) {
      surface->initialization.Fail(reason ? reason : "page_closed");
      surface->close_requested = true;
      ClearContextIdentity(surface);
      UpdateResourceIdentity(surface->surface_id, std::string(), std::string());
    }
    browser->GetHost()->CloseBrowser(true);
  }
}

void HelperRuntime::AppendWebUIStatusJson(std::ostringstream& out) const {
  std::uint64_t force_close_total = 0;
  for (const auto& item : force_close_reason_counts_) {
    force_close_total += item.second;
  }
  out << ",\"upstream_charged\":" << page_upstreams_->queue().charged_items();
  out << ",\"upstream_queued\":" << page_upstreams_->queue().queued_items();
  out << ",\"upstream_inbox\":" << page_upstreams_->queue().inbox_items();
  out << ",\"upstream_ring_charged\":" << upstream_sink_.page_credits().charged();
  out << ",\"upstream_ring_outstanding\":" << upstream_sink_.page_credits().outstanding();
  out << ",\"downstream_charged\":" << page_downstreams_->charged();
  out << ",\"control_retained_bytes\":" << control_reader_.RetainedBytes();
  out << ",\"latency_active\":" << (interactive_timer_resolution_.active() ? "true" : "false");
  out << ",\"latency_demands\":" << interactive_timer_resolution_.demand_count();
  out << ",\"latency_begin_count\":" << interactive_timer_resolution_.begin_count();
  out << ",\"latency_end_count\":" << interactive_timer_resolution_.end_count();
  out << ",\"force_close_total\":" << force_close_total;
  out << ",\"force_close_last_reason\":\""
      << JsonEscape(last_force_close_reason_) << "\"";
  out << ",\"force_close_reasons\":{";
  bool first_reason = true;
  for (const auto& item : force_close_reason_counts_) {
    if (!first_reason) {
      out << ",";
    }
    first_reason = false;
    out << "\"" << JsonEscape(item.first) << "\":" << item.second;
  }
  out << "}";

}

void HelperRuntime::ClearContextIdentity(SurfaceState* surface) {
  if (surface == nullptr) {
    return;
  }
  page_upstreams_->RetireSurface(surface->surface_id);
  page_downstreams_->RetireSurface(surface->surface_id);
  upstream_sink_.page_credits().Retire(surface->active_context_token);
  pointer_sampler_.StopSurface(surface->surface_id);
  interactive_timer_resolution_.ForgetSurface(surface->surface_id);
  webui_event_outbox_.ForgetSurface(surface->surface_id);
  surface->initialization.Reset();
  surface->active_document_id.clear();
  surface->active_context_token.clear();
  surface->active_context_trusted = false;
}

void HelperRuntime::OnPageNavigation(CefRefPtr<CefBrowser> browser) {
  SurfaceState* surface = SurfaceForBrowser(browser);
  if (!surface || surface->close_requested ||
      !nexus_web_helper::IsLocalWebUIFrameUrl(surface->source_url)) return;
  ClearContextIdentity(surface);
  UpdateResourceIdentity(surface->surface_id, std::string(), std::string());
  if (!BeginPageCommunication(surface)) {
    ForceCloseSurfaceBrowser(browser, "page_communication_admission_exhausted");
    return;
  }
  CefPostDelayedTask(TID_UI,
      base::BindOnce(&HelperRuntime::CheckPageInitializationDeadline,
          CefRefPtr<HelperRuntime>(this), surface->surface_id, surface->initialization.generation(), false),
      nexus_web_helper::kPageInitializationDeadlineMs);
}

void HelperRuntime::CheckPageInitializationDeadline(const std::string& surface_id,
                                                    std::uint64_t generation, bool deferred) {
  CEF_REQUIRE_UI_THREAD();
  SurfaceState* surface = SurfaceForId(surface_id);
  if (surface && !surface->close_requested && surface->initialization.Expire(generation, deferred))
    ForceCloseSurfaceBrowser(surface->browser,
        deferred ? "page_deferred_initialization_timeout" : "page_initialization_timeout");
}

void HelperRuntime::OnPageRendererTerminated(CefRefPtr<CefBrowser> browser) {
  ForceCloseSurfaceBrowser(browser, "webui_renderer_terminated");
}
