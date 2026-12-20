#include "common/runtime/resource_budget.h"

#include <chrono>
#include <deque>
#include <mutex>

namespace nexus_web_resource_scheme {
namespace {

constexpr int kMaxInFlightUploads = 2;
constexpr int kMaxInFlightReads = 4;
constexpr std::int64_t kMaxInFlightBytes = 512LL * 1024LL * 1024LL;
constexpr double kRollingDeliveryWindowSeconds = 60.0;
constexpr std::int64_t kMaxDeliveredBytesPerWindow =
    1024LL * 1024LL * 1024LL;

struct DeliverySample {
  double at_seconds = 0.0;
  std::int64_t bytes = 0;
};

class ResourceReadBudgetTracker {
 public:
  bool TryAcquire(std::int64_t byte_length, std::string* reason) {
    const double now = NowSeconds();
    std::lock_guard<std::mutex> lock(mutex_);
    PruneLocked(now);
    if (in_flight_reads_ >= kMaxInFlightReads) {
      *reason = "read_concurrency_exceeded";
      return false;
    }
    if (byte_length < 0 || byte_length > kMaxInFlightBytes ||
        in_flight_bytes_ > kMaxInFlightBytes - byte_length) {
      *reason = "read_bytes_exceeded";
      return false;
    }
    if (byte_length > kMaxDeliveredBytesPerWindow ||
        delivered_bytes_ + rolling_reserved_bytes_ >
            kMaxDeliveredBytesPerWindow - byte_length) {
      *reason = "delivery_window_exceeded";
      return false;
    }
    in_flight_reads_ += 1;
    in_flight_bytes_ += byte_length;
    rolling_reserved_bytes_ += byte_length;
    return true;
  }

  void CommitDelivered(std::int64_t byte_count) {
    if (byte_count <= 0) {
      return;
    }
    const double now = NowSeconds();
    std::lock_guard<std::mutex> lock(mutex_);
    PruneLocked(now);
    delivered_samples_.push_back({now, byte_count});
    delivered_bytes_ += byte_count;
    SubtractRollingReservedLocked(byte_count);
  }

  void Release(std::int64_t byte_length, std::int64_t delivered_bytes) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (in_flight_reads_ > 0) {
      in_flight_reads_ -= 1;
    }
    if (byte_length > 0) {
      in_flight_bytes_ =
          in_flight_bytes_ > byte_length ? in_flight_bytes_ - byte_length : 0;
    }
    const std::int64_t undelivered =
        delivered_bytes < byte_length ? byte_length - delivered_bytes : 0;
    SubtractRollingReservedLocked(undelivered);
  }

 private:
  static double NowSeconds() {
    return std::chrono::duration<double>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
  }

  void PruneLocked(double now) {
    while (!delivered_samples_.empty() &&
           now - delivered_samples_.front().at_seconds >=
               kRollingDeliveryWindowSeconds) {
      const std::int64_t bytes = delivered_samples_.front().bytes;
      delivered_bytes_ = delivered_bytes_ > bytes ? delivered_bytes_ - bytes : 0;
      delivered_samples_.pop_front();
    }
  }

  void SubtractRollingReservedLocked(std::int64_t byte_count) {
    if (byte_count <= 0) {
      return;
    }
    rolling_reserved_bytes_ = rolling_reserved_bytes_ > byte_count
                                  ? rolling_reserved_bytes_ - byte_count
                                  : 0;
  }

  std::mutex mutex_;
  int in_flight_reads_ = 0;
  std::int64_t in_flight_bytes_ = 0;
  std::int64_t rolling_reserved_bytes_ = 0;
  std::int64_t delivered_bytes_ = 0;
  std::deque<DeliverySample> delivered_samples_;
};

ResourceReadBudgetTracker g_read_budget_tracker;

class ResourceUploadBudgetTracker {
 public:
  bool TryAcquire(std::string* reason) {
    std::lock_guard<std::mutex> lock(mutex_);
    if (in_flight_uploads_ >= kMaxInFlightUploads) {
      *reason = "upload_concurrency_exceeded";
      return false;
    }
    in_flight_uploads_ += 1;
    return true;
  }

  void Release() {
    std::lock_guard<std::mutex> lock(mutex_);
    if (in_flight_uploads_ > 0) {
      in_flight_uploads_ -= 1;
    }
  }

 private:
  std::mutex mutex_;
  int in_flight_uploads_ = 0;
};

ResourceUploadBudgetTracker g_upload_budget_tracker;

}  // namespace

bool TryAcquireReadBudget(std::int64_t byte_length, std::string* reason) {
  return g_read_budget_tracker.TryAcquire(byte_length, reason);
}

void CommitReadBudgetDelivered(std::int64_t byte_count) {
  g_read_budget_tracker.CommitDelivered(byte_count);
}

void ReleaseReadBudgetReservation(std::int64_t byte_length,
                                  std::int64_t delivered_bytes) {
  g_read_budget_tracker.Release(byte_length, delivered_bytes);
}

bool TryAcquireUploadBudget(std::string* reason) {
  return g_upload_budget_tracker.TryAcquire(reason);
}

void ReleaseUploadBudgetReservation() {
  g_upload_budget_tracker.Release();
}

}  // namespace nexus_web_resource_scheme
