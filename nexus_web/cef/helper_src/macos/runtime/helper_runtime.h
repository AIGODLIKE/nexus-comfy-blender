#ifndef NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_HELPER_RUNTIME_H_
#define NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_HELPER_RUNTIME_H_

#include <atomic>
#include <chrono>
#include <cstdint>
#include <map>
#include <memory>
#include <string>
#include <thread>

#include "include/cef_base.h"
#include "include/cef_browser.h"
#include "include/cef_request_context.h"
#include "common/runtime/local_origin_registry.h"
#include "common/surface/browser_upstreams.h"
#include "common/surface/browser_downstreams.h"
#include "common/runtime/preload_resources.h"
#include "common/runtime/local_page_handler.h"
#include "common/runtime/resource_identity_registry.h"
#include "contract/helper_config.h"
#include "runtime/browser_state_store.h"
#include "runtime/control_server.h"
#include "runtime/event_sink.h"
#include "runtime/macos_display_link.h"
#include "runtime/resource_reject_throttle.h"
#include "runtime/webui_event_outbox.h"
#include "runtime/windowless_parent_view.h"

struct ControlCommand;
class CefSurfaceClient;

class HelperRuntime : public CefBaseRefCounted,
                      public ResourceRequestResolver {
 public:
  void OnPopupActivity(bool added);
  explicit HelperRuntime(HelperRuntimeConfig config);

  void Start();
  std::uint64_t upstream_epoch() const { return config_.upstream_epoch; }
  unsigned int SurfaceCreationSequence(const std::string& surface_id) const {
    const auto found = surfaces_.find(surface_id);
    return found == surfaces_.end() ? 0 : found->second.surface_sequence;
  }
  PageFaultStore& page_faults() { return event_sink_.page_faults(); }
  void OnSurfaceCreated(const std::string& surface_id,
                        CefRefPtr<CefBrowser> browser);
  void OnSurfaceClosed(const std::string& surface_id,
                       CefRefPtr<CefBrowser> browser);
  bool CanReservePageCommunication() const;
  nexus_web_helper::BrowserUpstreams& page_upstreams() { return *page_upstreams_; }
  nexus_web_helper::BrowserDownstreams& page_downstreams() { return *page_downstreams_; }
  UpstreamEventSink& upstream() { return event_sink_.upstream(); }
  void RetirePageCommunication(const std::string& surface, const std::string& token);
  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload,
                        const std::string& coalesce_key);
  void UpdateResourceIdentity(const std::string& surface_id,
                              const std::string& session_id,
                              const std::string& document_id);
  bool WriteBridgeEvent(const std::string& surface_id,
                        const std::string& encoded_payload);
  NativeSelectMenuOpen ShowNativeSelectMenu(const std::string& surface_id,
                            const NativeSelectMenuRequest& request,
                            NativeSelectMenuCallback callback);
  void CancelNativeSelectMenu(const std::string& surface_id);
  bool AppendTimingEvent(const std::string& surface_id,
                         const std::string& event,
                         double elapsed_ms,
                         const std::string& detail_json);
  void NotifySurfaceFramePublished(const std::string& surface_id,
                                   std::uint32_t frame_sequence);
  bool ResolveBrowserIdentity(CefRefPtr<CefBrowser> browser,
                              ResourceSurfaceIdentity* identity) override;
  bool ResolveResourceRequest(CefRefPtr<CefBrowser> browser,
                              CefRefPtr<CefFrame> frame,
                              ResourceSurfaceIdentity* identity) override;
  void ReportResourceReject(const std::string& surface_id,
                            const std::string& reason,
                            const std::string& token_short_digest) override;

 private:
  friend class CefSurfaceClient;
  friend class SurfaceClientContext;

  ~HelperRuntime() override;

  struct BrowserSlot {
    ProbeSurfaceLaunch launch;
    CefRefPtr<CefSurfaceClient> handler;
    CefRefPtr<CefBrowser> browser;
    CefRefPtr<CefRequestContext> request_context;
    std::unique_ptr<WindowlessParentView> parent_view;
    std::chrono::steady_clock::time_point create_started_at;
    unsigned int create_sequence = 0;
    unsigned int surface_sequence = 0;
    unsigned int close_sequence = 0;
    bool close_requested = false;
    bool created = false;
    bool has_pending_screen_geometry = false;
    unsigned int applied_geometry_sequence = 0;
    unsigned int pending_control_sequence = 0;
    unsigned int pending_geometry_sequence = 0;
    int pending_screen_left_px = 0;
    int pending_screen_top_px = 0;
    int pending_screen_right_px = 0;
    int pending_screen_bottom_px = 0;
    int pending_view_width_dip = 0;
    int pending_view_height_dip = 0;
    double pending_scale_factor = 1.0;
    std::chrono::steady_clock::time_point external_begin_frame_next_deadline;
    std::unique_ptr<MacOSDisplayLink> external_begin_frame_display_link;
    std::uint64_t external_begin_frame_generation = 0;
    bool external_begin_frame_task_scheduled = false;
    bool external_begin_frame_use_fallback = false;
    std::uint32_t external_begin_frame_display_id = 0;
  };

  nexus_web_helper::RingPageIdentity PageIdentity(const std::string& surface) const;
  void FailPage(const std::string& surface, const std::string& token, const char* reason);
  void PollPageCommunication();
  bool CreateSurface(const ProbeSurfaceLaunch& launch, unsigned int sequence);
  bool BindLocalOrigin(const ProbeSurfaceLaunch& launch);
  void UnbindLocalOrigin(const std::string& surface_id);
  bool CloseSurface(const std::string& surface_id,
                    unsigned int sequence,
                    const char* reason);
  bool ResetSurfaces(unsigned int sequence);
  std::string StatusJson() const;
  void RequestQuit(unsigned int sequence, const char* reason);
  void StartControlWakeThread();
  void StopControlWakeThread();
  void ControlWakeLoop();
  void ControlWakeOnUI();
  void ScheduleControlTick();
  void ControlTick();
  void CloseControlFifo();
  void PollControlFifo();
  bool HandleControlCommandInSequence(const ControlCommand& command);
  bool HandleControlCommand(const ControlCommand& command);
  void StartExternalBeginFrameDriver(const std::string& surface_id);
  void UpdateExternalBeginFrameRate(const std::string& surface_id,
                                    int cef_target_fps);
  void ScheduleExternalBeginFrameTick(const std::string& surface_id,
                                      BrowserSlot& slot,
                                      std::chrono::steady_clock::time_point now);
  bool PostExternalBeginFrameDisplayTick(const std::string& surface_id,
                                         std::uint64_t generation);
  void RunExternalBeginFrameTick(const std::string& surface_id,
                                 std::uint64_t generation);
  void StopExternalBeginFrameDriver(BrowserSlot& slot);
  bool QueueSurfaceGeometry(const ControlCommand& command);
  void ApplyPendingSurfaceGeometry();
  void ReportResourceRejectOnUI(const std::string& surface_id,
                                const std::string& reason,
                                const std::string& token_short_digest);
  void FlushResourceRejectOnUI(const std::string& surface_id,
                               const std::string& reason);
  void SchedulePendingWebUIEventFlush(int delay_ms);
  void FlushPendingWebUIEvents();
  bool HostLeaseExpired();
  void CloseHostWatchdog();
  CefRefPtr<CefRequestContext> RequestContextForBrowserState(
      const std::string& browser_state_key);
  void ReleaseBrowserState(const std::string& browser_state_key);
  void AppendControlAck(unsigned int sequence,
                        const std::string& target,
                        const std::string& kind,
                        const std::string& code,
                        const std::string& message);
  bool AppendTimingEventForLaunch(const ProbeSurfaceLaunch& launch,
                                  const std::string& event,
                                  double elapsed_ms,
                                  const std::string& detail_json);
  void AckResetSurfacesIfComplete();
  void MaybeQuitMessageLoop();

  HelperRuntimeConfig config_;
  EventSink event_sink_;
  // Declared before browser_state_store_ because the store config consumes it.
  std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
      local_origin_registry_;
  BrowserStateStore browser_state_store_;
  nexus_web_helper::PreloadResourceStore preload_resources_;
  ControlServer control_server_;
  nexus_web_helper::ResourceIdentityRegistry resource_identities_;
  nexus_web_helper::WebUIEventOutbox webui_outbox_;
  std::shared_ptr<nexus_web_helper::BrowserUpstreams> page_upstreams_;
  std::shared_ptr<nexus_web_helper::BrowserDownstreams> page_downstreams_;
  nexus_web_helper::ResourceRejectThrottle resource_rejects_;
  std::atomic<bool> control_wake_stop_{false};
  std::atomic<bool> control_wake_pending_{false};
  std::thread control_wake_thread_;
  CefRefPtr<HelperRuntime> control_wake_self_ref_;
  bool quitting_ = false;
  unsigned int last_control_sequence_ = 0;
  unsigned int reset_sequence_ = 0;
  std::uint64_t next_external_begin_frame_generation_ = 0;
  std::map<std::string, BrowserSlot> surfaces_;
  std::size_t popup_count_ = 0;

  IMPLEMENT_REFCOUNTING(HelperRuntime);
  DISALLOW_COPY_AND_ASSIGN(HelperRuntime);
};

#endif  // NEXUS_WEB_UI_RUNTIME_MACOS_RUNTIME_HELPER_RUNTIME_H_
