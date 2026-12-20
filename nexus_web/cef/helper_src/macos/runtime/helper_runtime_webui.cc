#include "runtime/helper_runtime.h"
#include "surface/cef_surface_client.h"

bool HelperRuntime::CanReservePageCommunication() const {
  std::size_t pending = 0;
  for (const auto& item : surfaces_) {
    if (!item.second.handler) continue;
    const auto context = item.second.handler->context();
    if (context->initialization_.active() && context->active_context_token_.empty()) ++pending;
  }
  return page_upstreams_->queue().CanReserve(pending) &&
      event_sink_.upstream().page_credits().CanReserve(pending) && page_downstreams_->CanReserve(pending);
}

nexus_web_helper::RingPageIdentity HelperRuntime::PageIdentity(const std::string& surface) const {
  const auto found = surfaces_.find(surface);
  if (found == surfaces_.end() || !found->second.handler) return {};
  const auto context = found->second.handler->context();
  return {surface, context->active_context_token_, found->second.surface_sequence, context->initialization_.generation()};
}

void HelperRuntime::FailPage(const std::string& surface, const std::string& token, const char* reason) {
  const auto found = surfaces_.find(surface);
  if (found != surfaces_.end() && found->second.handler &&
      found->second.handler->context()->active_context_token_ == token)
    CloseSurface(surface, 0, reason);
}

void HelperRuntime::RetirePageCommunication(const std::string& surface, const std::string& token) {
  page_upstreams_->RetireSurface(surface);
  page_downstreams_->RetireSurface(surface);
  upstream().page_credits().Retire(token);
  webui_outbox_.ForgetSurface(surface);
}

void HelperRuntime::PollPageCommunication() {
  page_downstreams_->Poll();
  for (const auto& item : surfaces_)
    if (item.second.handler) item.second.handler->context()->FlushNativeSelectResult();
  for (const auto& page : upstream().Expired(nexus_web_helper::UpstreamNow())) {
    const auto current = PageIdentity(page.surface);
    const auto found = surfaces_.find(page.surface);
    if (found != surfaces_.end() && !found->second.close_requested &&
        page.Matches(current.creation_sequence, current.page_generation, current.token))
      CloseSurface(page.surface, 0, "webui_host_upstream_timeout");
  }
}
