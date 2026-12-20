#include "runtime/windowless_parent_view.h"

#import <Cocoa/Cocoa.h>
#import <CoreGraphics/CoreGraphics.h>

#include <algorithm>
#include <cmath>
#include <functional>
#include <string>
#include <utility>

#include "common/contract/pointer_coordinates.h"
#include "runtime/macos_display_link.h"

namespace {

CGFloat DipFromPixel(int value, double scale_factor) {
  const double scale = std::max(0.0001, scale_factor);
  return static_cast<CGFloat>(static_cast<double>(value) / scale);
}

NSScreen* ScreenForDisplayId(CGDirectDisplayID display_id) {
  for (NSScreen* screen in [NSScreen screens]) {
    NSNumber* number =
        [[screen deviceDescription] objectForKey:@"NSScreenNumber"];
    if (number && [number unsignedIntValue] == display_id) {
      return screen;
    }
  }
  return [NSScreen mainScreen];
}

}  // namespace

struct NativeMenuSession;
@interface NexusNativeSelectMenuTarget : NSObject <NSMenuDelegate> {
  std::weak_ptr<NativeMenuSession> session_;
}
- (instancetype)initWithSession:(const std::shared_ptr<NativeMenuSession>&)session;
- (void)selectMenuItem:(id)sender;
@end

namespace {
std::weak_ptr<NativeMenuSession> active_menu;
}
struct NativeMenuSession {
  NSMenu* menu = nil;
  NSWindow* window = nil;
  NSView* view = nil;
  NexusNativeSelectMenuTarget* target = nil;
  NSPoint anchor;
  NSMenuItem* selected = nil;
  NativeSelectMenuCallback callback;
  NativeSelectMenuResult result;
  bool opened = false, tracking = false, cancelled = false, finished = false;
  void Cancel() {
    if (finished) return;
    cancelled = true;
    result = {NativeSelectMenuOutcome::kCancelled, -1};
    if (tracking) [menu cancelTracking];
  }
  void Run() {
    if (!cancelled) {
      tracking = true;
      [NSApp activateIgnoringOtherApps:YES];
      [window orderFrontRegardless];
      [menu popUpMenuPositioningItem:selected atLocation:anchor inView:view];
      tracking = false;
      if (!opened) result = {NativeSelectMenuOutcome::kFailed, -1};
    }
    finished = true;
    [menu setDelegate:nil];
    target = nil;
    menu = nil;
    selected = nil;
    view = nil;
    window = nil;
    active_menu.reset();
    auto complete = std::move(callback);
    if (complete) complete(result);
  }
};
@implementation NexusNativeSelectMenuTarget
- (instancetype)initWithSession:(const std::shared_ptr<NativeMenuSession>&)session {
  self = [super init];
  if (self) session_ = session;
  return self;
}
- (void)selectMenuItem:(id)sender {
  auto session = session_.lock();
  if (session && !session->cancelled && [sender isKindOfClass:[NSMenuItem class]] && [sender isEnabled])
    session->result = {NativeSelectMenuOutcome::kSelected, static_cast<int>([sender tag])};
}
- (void)menuWillOpen:(NSMenu*)menu {
  (void)menu;
  if (auto session = session_.lock()) session->opened = true;
}
@end

struct WindowlessParentView::Impl {
  NSWindow* window = nil;
  NSView* view = nil;
  NSRect surface_frame = NSZeroRect;
  std::shared_ptr<NativeMenuSession> menu;
};

WindowlessParentView::WindowlessParentView(int width_px,
                                           int height_px,
                                           double scale_factor)
    : impl_(std::make_unique<Impl>()) {
  @autoreleasepool {
    const CGFloat width =
        std::max<CGFloat>(1, DipFromPixel(width_px, scale_factor));
    const CGFloat height =
        std::max<CGFloat>(1, DipFromPixel(height_px, scale_factor));
    NSRect frame = NSMakeRect(0, 0, width, height);
    impl_->window = [[NSWindow alloc] initWithContentRect:frame
                                                styleMask:NSWindowStyleMaskBorderless
                                                  backing:NSBackingStoreBuffered
                                                    defer:NO];
    [impl_->window setReleasedWhenClosed:NO];
    [impl_->window setOpaque:NO];
    [impl_->window setHasShadow:NO];
    [impl_->window setAlphaValue:0.01];
    [impl_->window setBackgroundColor:[NSColor clearColor]];
    [impl_->window setIgnoresMouseEvents:YES];
    [impl_->window setCanHide:NO];
    [impl_->window setCollectionBehavior:NSWindowCollectionBehaviorCanJoinAllSpaces |
                                         NSWindowCollectionBehaviorTransient |
                                         NSWindowCollectionBehaviorIgnoresCycle];
    [impl_->window setLevel:NSStatusWindowLevel];

    impl_->view = [[NSView alloc] initWithFrame:frame];
    [impl_->view setWantsLayer:YES];
    [impl_->window setContentView:impl_->view];
    [impl_->window orderFrontRegardless];
  }
}

WindowlessParentView::~WindowlessParentView() {
  CancelNativeSelectMenu();
  @autoreleasepool {
    [impl_->window orderOut:nil];
    [impl_->window close];
    impl_->window = nil;
    impl_->view = nil;
  }
}

CefWindowHandle WindowlessParentView::Handle() const {
  return (__bridge void*)impl_->view;
}

bool WindowlessParentView::CurrentPointerLocation(int viewport_width,
                                                  int viewport_height,
                                                  int* x_dip,
                                                  int* y_dip) const {
  if (!impl_->window || !impl_->view || !x_dip || !y_dip) {
    return false;
  }
  @autoreleasepool {
    const NSPoint screen_point = [NSEvent mouseLocation];
    // AppKit can round the hidden window's origin to a whole point.
    const NSRect bounds = impl_->surface_frame;
    return nexus_web_helper::ToViewportCoordinate(
               screen_point.x - NSMinX(bounds), NSWidth(bounds), viewport_width, *x_dip) &&
           nexus_web_helper::ToViewportCoordinate(
               NSMaxY(bounds) - screen_point.y, NSHeight(bounds), viewport_height, *y_dip);
  }
}

void WindowlessParentView::UpdateScreenBounds(int left_px,
                                              int top_px,
                                              int right_px,
                                              int bottom_px,
                                              double scale_factor) {
  if (!impl_->window) {
    return;
  }
  const CGDirectDisplayID display_id =
      static_cast<CGDirectDisplayID>(MacOSDisplayLink::DisplayIdForPixelRect(
          left_px, top_px, right_px, bottom_px, scale_factor));
  const CGRect display_bounds = CGDisplayBounds(display_id);
  NSScreen* screen = ScreenForDisplayId(display_id);
  const NSRect screen_frame = screen ? [screen frame] : NSZeroRect;
  const CGFloat left = screen_frame.origin.x +
                       DipFromPixel(left_px, scale_factor) -
                       display_bounds.origin.x;
  const CGFloat top =
      DipFromPixel(top_px, scale_factor) - display_bounds.origin.y;
  const CGFloat width =
      std::max<CGFloat>(1, DipFromPixel(right_px - left_px, scale_factor));
  const CGFloat height =
      std::max<CGFloat>(1, DipFromPixel(bottom_px - top_px, scale_factor));
  const CGFloat bottom = NSMaxY(screen_frame) - top - height;
  NSRect frame = NSMakeRect(left, bottom, width, height);
  impl_->surface_frame = frame;
  // Blender draws on backing-pixel edges. Recover those edges after the
  // host has encoded the screen rectangle at the web surface's scale.
  const CGFloat backing = screen.backingScaleFactor;
  if (backing > 0 && scale_factor >= backing) {
    const auto edge = [backing](CGFloat value) {
      return std::round(value * backing) / backing;
    };
    impl_->surface_frame = NSMakeRect(
        edge(NSMinX(frame)), edge(NSMinY(frame)),
        edge(NSMaxX(frame)) - edge(NSMinX(frame)),
        edge(NSMaxY(frame)) - edge(NSMinY(frame)));
  }
  [impl_->window setFrame:frame display:NO];
  [impl_->view setFrame:NSMakeRect(0, 0, width, height)];
}

NativeSelectMenuOpen WindowlessParentView::ShowNativeSelectMenu(
    const NativeSelectMenuRequest& request, NativeSelectMenuCallback callback) {
  if (!impl_->window || !impl_->view || request.options.empty()) return NativeSelectMenuOpen::kFailed;
  if (auto active = active_menu.lock())
    return active->cancelled ? NativeSelectMenuOpen::kClosing : NativeSelectMenuOpen::kFailed;
  @autoreleasepool {
    auto session = std::make_shared<NativeMenuSession>();
    session->menu = [[NSMenu alloc] initWithTitle:@""];
    session->window = impl_->window;
    session->view = impl_->view;
    session->callback = std::move(callback);
    session->target = [[NexusNativeSelectMenuTarget alloc] initWithSession:session];
    [session->menu setAutoenablesItems:NO];
    [session->menu setDelegate:session->target];
    for (std::size_t index = 0; index < request.options.size(); ++index) {
      const auto& option = request.options[index];
      NSString* title = [NSString stringWithUTF8String:option.label.c_str()];
      if (!title) return NativeSelectMenuOpen::kFailed;
      NSMenuItem* item = [[NSMenuItem alloc] initWithTitle:title action:@selector(selectMenuItem:) keyEquivalent:@""];
      [item setTarget:session->target];
      [item setTag:static_cast<NSInteger>(index)];
      [item setEnabled:!option.disabled];
      if (option.selected || static_cast<int>(index) == request.selected_index) [item setState:NSControlStateValueOn];
      [session->menu addItem:item];
    }
    if (request.selected_index >= 0 && request.selected_index < static_cast<int>(request.options.size()))
      session->selected = [session->menu itemAtIndex:request.selected_index];
    const auto bounds = [impl_->view bounds];
    session->anchor = NSMakePoint(std::max<CGFloat>(0, request.anchor_x_dip),
        std::max<CGFloat>(0, bounds.size.height - static_cast<CGFloat>(request.anchor_y_dip)));
    impl_->menu = session;
    active_menu = session;
    // Enter AppKit tracking after the CEF task returns, so its nested run loop
    // can service lifecycle/IPC tasks rather than trapping them behind this call.
    CFRunLoopPerformBlock(CFRunLoopGetMain(), kCFRunLoopCommonModes, ^{ session->Run(); });
    CFRunLoopWakeUp(CFRunLoopGetMain());
    return NativeSelectMenuOpen::kOpened;
  }
}
void WindowlessParentView::CancelNativeSelectMenu() {
  if (impl_->menu) impl_->menu->Cancel();
}
