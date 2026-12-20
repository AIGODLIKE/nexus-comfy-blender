#include "runtime/macos_display_link.h"

#include <algorithm>
#include <atomic>
#include <mutex>
#include <utility>

#import <CoreGraphics/CoreGraphics.h>
#import <CoreVideo/CoreVideo.h>

namespace {

constexpr std::size_t kMaxIntersectingDisplays = 16;

}  // namespace

struct MacOSDisplayLink::Impl {
  static CVReturn OnDisplayTick(CVDisplayLinkRef display_link,
                                const CVTimeStamp* now,
                                const CVTimeStamp* output_time,
                                CVOptionFlags flags_in,
                                CVOptionFlags* flags_out,
                                void* context) {
    (void)display_link;
    (void)now;
    (void)output_time;
    (void)flags_in;
    (void)flags_out;
    Impl* self = static_cast<Impl*>(context);
    if (!self || self->stopping.load(std::memory_order_acquire)) {
      return kCVReturnSuccess;
    }
    bool expected = false;
    if (!self->tick_pending.compare_exchange_strong(
            expected, true, std::memory_order_acq_rel)) {
      return kCVReturnSuccess;
    }

    bool posted = false;
    {
      std::lock_guard<std::mutex> lock(self->callback_mutex);
      if (!self->stopping.load(std::memory_order_acquire) && self->callback) {
        posted = self->callback();
      }
    }
    if (!posted) {
      self->tick_pending.store(false, std::memory_order_release);
    }
    return kCVReturnSuccess;
  }

  void Stop() {
    stopping.store(true, std::memory_order_release);
    CVDisplayLinkRef active_link = display_link;
    display_link = nullptr;
    if (active_link) {
      CVDisplayLinkStop(active_link);
      CVDisplayLinkRelease(active_link);
    }
    {
      std::lock_guard<std::mutex> lock(callback_mutex);
      callback = {};
    }
    tick_pending.store(false, std::memory_order_release);
  }

  CVDisplayLinkRef display_link = nullptr;
  TickCallback callback;
  std::mutex callback_mutex;
  std::atomic<bool> stopping{true};
  std::atomic<bool> tick_pending{false};
};

MacOSDisplayLink::MacOSDisplayLink() : impl_(std::make_unique<Impl>()) {}

MacOSDisplayLink::~MacOSDisplayLink() {
  Stop();
}

std::uint32_t MacOSDisplayLink::DisplayIdForPixelRect(
    int left_px,
    int top_px,
    int right_px,
    int bottom_px,
    double scale_factor) {
  if (right_px <= left_px || bottom_px <= top_px) {
    return static_cast<std::uint32_t>(CGMainDisplayID());
  }
  const double scale = std::max(0.0001, scale_factor);
  const CGRect rect = CGRectMake(
      static_cast<CGFloat>(static_cast<double>(left_px) / scale),
      static_cast<CGFloat>(static_cast<double>(top_px) / scale),
      static_cast<CGFloat>(static_cast<double>(right_px - left_px) / scale),
      static_cast<CGFloat>(static_cast<double>(bottom_px - top_px) / scale));
  CGDirectDisplayID displays[kMaxIntersectingDisplays] = {};
  std::uint32_t count = 0;
  if (CGGetDisplaysWithRect(rect,
                            static_cast<std::uint32_t>(kMaxIntersectingDisplays),
                            displays, &count) == kCGErrorSuccess &&
      count > 0) {
    const CGPoint center = CGPointMake(CGRectGetMidX(rect), CGRectGetMidY(rect));
    CGDirectDisplayID best = displays[0];
    CGFloat best_area = 0.0;
    for (std::uint32_t index = 0; index < count; ++index) {
      const CGRect display_bounds = CGDisplayBounds(displays[index]);
      const CGRect intersection = CGRectIntersection(
          rect, display_bounds);
      const CGFloat area = CGRectIsNull(intersection)
                               ? 0.0
                               : intersection.size.width *
                                     intersection.size.height;
      if (area > best_area ||
          (area == best_area && CGRectContainsPoint(display_bounds, center))) {
        best = displays[index];
        best_area = area;
      }
    }
    return static_cast<std::uint32_t>(best);
  }
  const CGPoint center = CGPointMake(CGRectGetMidX(rect), CGRectGetMidY(rect));
  count = 0;
  if (CGGetDisplaysWithPoint(
          center, static_cast<std::uint32_t>(kMaxIntersectingDisplays),
          displays, &count) == kCGErrorSuccess && count > 0) {
    return static_cast<std::uint32_t>(displays[0]);
  }
  return static_cast<std::uint32_t>(CGMainDisplayID());
}

bool MacOSDisplayLink::Start(std::uint32_t display_id,
                             TickCallback callback) {
  Stop();
  if (!callback) {
    return false;
  }

  const CGDirectDisplayID target_display =
      display_id == 0 ? CGMainDisplayID()
                      : static_cast<CGDirectDisplayID>(display_id);
  CVDisplayLinkRef display_link = nullptr;
  if (CVDisplayLinkCreateWithCGDisplay(target_display, &display_link) !=
          kCVReturnSuccess ||
      !display_link) {
    return false;
  }

  {
    std::lock_guard<std::mutex> lock(impl_->callback_mutex);
    impl_->callback = std::move(callback);
  }
  impl_->tick_pending.store(false, std::memory_order_release);
  impl_->stopping.store(false, std::memory_order_release);
  if (CVDisplayLinkSetOutputCallback(display_link, &Impl::OnDisplayTick,
                                     impl_.get()) != kCVReturnSuccess ||
      CVDisplayLinkStart(display_link) != kCVReturnSuccess) {
    impl_->display_link = display_link;
    Stop();
    return false;
  }
  impl_->display_link = display_link;
  return true;
}

void MacOSDisplayLink::Stop() {
  impl_->Stop();
}

void MacOSDisplayLink::AcknowledgeTick() {
  impl_->tick_pending.store(false, std::memory_order_release);
}

bool MacOSDisplayLink::running() const {
  return impl_->display_link != nullptr &&
         !impl_->stopping.load(std::memory_order_acquire);
}
