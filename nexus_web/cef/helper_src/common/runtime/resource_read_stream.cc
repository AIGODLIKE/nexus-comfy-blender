#include "common/runtime/resource_read_stream.h"

#include <algorithm>

#include "common/runtime/resource_budget.h"

namespace nexus_web_resource_scheme {

ResourceReadStream::~ResourceReadStream() { Cancel(); }

bool ResourceReadStream::Open(std::unique_ptr<ResourceFile> file,
                              std::int64_t length, std::string* reason) {
  std::lock_guard<std::mutex> lock(mutex_);
  CloseLocked();
  if (!TryAcquireReadBudget(length, reason)) return false;
  reserved_ = true;
  file_ = std::move(file);
  length_ = length;
  delivered_ = 0;
  if (length_ == 0) CloseLocked();
  return true;
}

bool ResourceReadStream::Read(void* destination, int requested, int* delivered) {
  std::lock_guard<std::mutex> lock(mutex_);
  *delivered = 0;
  if (!file_) return false;
  if (delivered_ == length_) {
    CloseLocked();
    return false;
  }
  if (requested <= 0) return false;
  const auto amount = static_cast<std::size_t>(std::min<std::int64_t>(
      length_ - delivered_, std::min(requested, 64 * 1024)));
  std::size_t count = 0;
  if (!file_->Read(destination, amount, &count) || count == 0 || count > amount) {
    *delivered = -2;  // CEF ERR_FAILED, distinct from normal EOF.
    CloseLocked();
    return false;
  }
  *delivered = static_cast<int>(count);
  delivered_ += *delivered;
  CommitReadBudgetDelivered(*delivered);
  if (delivered_ == length_) CloseLocked();
  return true;
}

void ResourceReadStream::Cancel() {
  std::lock_guard<std::mutex> lock(mutex_);
  CloseLocked();
}

void ResourceReadStream::CloseLocked() {
  file_.reset();
  if (!reserved_) return;
  ReleaseReadBudgetReservation(length_, delivered_);
  reserved_ = false;
}

}  // namespace nexus_web_resource_scheme
