#include "common/surface/page_initialization.h"

#include <atomic>

namespace nexus_web_helper {

bool PageInitialization::Begin(PageFaultStore& faults, const std::string& surface, std::uint64_t surface_sequence) {
  Reset();
  faults_ = &faults;
  surface_ = surface;
  document_ = "pending_" + std::to_string(generation_);
  active_ = faults_->Reserve(surface_, document_, surface_sequence, generation_);
  return active_;
}

bool PageInitialization::Bind(const std::string& document, const std::string& token) {
  if (!active_ || !token_.empty() || document.empty() || token.empty()) return false;
  if (!faults_->Bind(surface_, document_, document)) return false;
  document_ = document;
  token_ = token;
  return true;
}

bool PageInitialization::Matches(const std::string& document, const std::string& token) const {
  return active_ && !token_.empty() && document == document_ && token == token_;
}

PageInitialization::Completion PageInitialization::Complete(
    const std::string& document, const std::string& token,
    bool deferred, const std::string& failure) {
  if (!Matches(document, token)) return Completion::ignored;
  if (deferred) {
    if (deferred_complete_) return Completion::ignored;
    deferred_complete_ = true;
    deferred_failure_ = failure;
    if (!ready_) return Completion::ignored;
  } else {
    if (ready_) return Completion::ignored;
    ready_ = true;
  }
  if (!deferred_failure_.empty()) return Completion::failed;
  return deferred ? Completion::ignored : Completion::publish;
}

bool PageInitialization::Expire(std::uint64_t generation, bool deferred) {
  if (!active_ || generation != generation_ ||
      (deferred ? !deferred_pending() : ready_)) return false;
  Fail(deferred ? "page_deferred_initialization_timeout" : "page_initialization_timeout");
  return true;
}

void PageInitialization::Fail(const std::string& reason) {
  if (faults_ && !document_.empty()) faults_->Terminate(surface_, document_, reason);
  active_ = ready_ = false;
}

void PageInitialization::Reset() {
  static std::atomic<std::uint64_t> sequence{0};
  if (faults_) faults_->Release(surface_, document_);
  faults_ = nullptr;
  document_.clear();
  token_.clear();
  active_ = ready_ = deferred_complete_ = false;
  deferred_failure_.clear();
  // A surface ID can be reused after close while its old timer is still queued.
  generation_ = ++sequence;
}

}  // namespace nexus_web_helper
