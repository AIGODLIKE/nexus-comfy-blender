#ifndef NEXUS_WEB_UI_RUNTIME_RUNTIME_HELPER_RUNTIME_H_
#define NEXUS_WEB_UI_RUNTIME_RUNTIME_HELPER_RUNTIME_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <atomic>
#include <cstddef>
#include <deque>
#include <cstdint>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include "common/contract/control_protocol.h"
#include "contract/helper_config.h"
#include "frame/windows_frame_service.h"
#include "include/cef_browser.h"
#include "include/cef_client.h"
#include "include/cef_display_handler.h"
#include "include/cef_frame.h"
#include "include/cef_life_span_handler.h"
#include "include/cef_load_handler.h"
#include "include/cef_process_message.h"
#include "include/cef_render_handler.h"
#include "include/cef_request_context.h"
#include "common/runtime/resource_identity_registry.h"
#include "common/runtime/resource_scheme.h"
#include "common/surface/browser_state_tracker.h"
#include "runtime/browser_state_store.h"
#include "runtime/control_pipe_reader.h"
#include "runtime/control_wait_registration.h"
#include "runtime/high_res_tick_timer.h"
#include "runtime/host_lease.h"
#include "runtime/interactive_timer_resolution.h"
#include "runtime/pointer_sampler.h"
#include "common/runtime/local_origin_registry.h"
#include "common/runtime/preload_resources.h"
#include "common/runtime/local_page_handler.h"
#include "runtime/resource_reject_throttle.h"
#include "runtime/upstream_event_sink.h"
#include "runtime/webui_event_outbox.h"
#include "nexus_web_windows_frame_shared.h"
#include "surface/surface_delegate.h"
#include "common/surface/page_initialization.h"
#include "common/surface/webui_context.h"
#include "common/surface/browser_upstreams.h"
#include "common/surface/browser_downstreams.h"
#include "win/scoped_resources.h"


#include "common/surface/page_translation.h"

struct SurfaceState {
  nexus_web_helper::PageTranslation translation;
  std::string surface_id;
  std::string browser_state_key;
  std::string resource_root_path;
  std::string frame_channel_id;
  std::string url;
  std::string source_url;
  std::wstring frame_shared_memory_name;
  nexus_web_helper::ScopedKernelHandle frame_shared_mapping;
  nexus_web_helper::ScopedMappedView frame_shared_view;
  NexusWebWindowsFrameSharedMemory* frame_shared_memory = nullptr;
  CefRefPtr<CefBrowser> browser;
  CefRefPtr<CefClient> surface_client;
  CefRefPtr<CefRequestContext> request_context;
  BrowserStateTracker browser_state_tracker;
  unsigned int create_sequence = 0;
    unsigned int surface_sequence = 0;
  unsigned int close_sequence = 0;
  bool close_requested = false;
  std::string active_document_id;
  std::string active_context_token;
  bool active_context_trusted = false;
  nexus_web_helper::PageInitialization initialization;
  int width = 0;
  int height = 0;
  double scale_factor = 1.0;
  int cef_target_fps = 120;
  unsigned int geometry_sequence = 0;
  bool has_screen_geometry = false;
  int screen_left_px = 0;
  int screen_top_px = 0;
  int screen_right_px = 0;
  int screen_bottom_px = 0;
  int view_width_dip = 0;
  int view_height_dip = 0;
  bool has_pending_screen_geometry = false;
  unsigned int pending_control_sequence = 0;
  unsigned int pending_geometry_sequence = 0;
  int pending_screen_left_px = 0;
  int pending_screen_top_px = 0;
  int pending_screen_right_px = 0;
  int pending_screen_bottom_px = 0;
  int pending_view_width_dip = 0;
  int pending_view_height_dip = 0;
  double pending_scale_factor = 1.0;
  bool transparent = false;
  int screen_info_count = 0;
  int accelerated_count = 0;
  int load_end_count = 0;
  int load_error_count = 0;
  int paint_count = 0;
  bool popup_visible = false;
  bool has_popup_rect = false;
  CefRect popup_rect;
  unsigned int popup_close_generation = 0;
  unsigned int resize_generation = 0;
  bool awaiting_resized_view = false;
  int ime_composition_caret = 0;
  int ime_rect_count = 0;
  int last_http_status = 0;
  std::uint64_t last_capture_counter = 0;
  // Per-slot-session epoch (from the frame channel id) folded into the frame
  // key. A new epoch (a new slot session: create/rebuild) invalidates the cached
  // key below; a plain geometry resize keeps the same epoch.
  std::string frame_epoch;
  // Per-surface frame key derived once from the host master key, surface id and
  // epoch; reused for every frame's mac so the HMAC is not recomputed on each
  // accelerated paint. Re-derived when the epoch changes.
  std::vector<std::uint8_t> frame_key;
  bool frame_key_derived = false;
};

std::string HResultHex(HRESULT value);

class HelperRuntime : public CefClient,
                      public CefLifeSpanHandler,
                      public CefDisplayHandler,
                      public CefLoadHandler,
                      public CefRenderHandler,
                      public ResourceRequestResolver,
                      public SurfaceDelegate {
 public:
  explicit HelperRuntime(const HelperProcessOptions& options);
  ~HelperRuntime() override;

  CefRefPtr<CefLifeSpanHandler> GetLifeSpanHandler() override;
  CefRefPtr<CefDisplayHandler> GetDisplayHandler() override;
  CefRefPtr<CefLoadHandler> GetLoadHandler() override;
  CefRefPtr<CefRenderHandler> GetRenderHandler() override;

  void Start();

  bool CreateOrUpdateSurface(const std::string& surface_id,
                             const std::string& url,
                             int width,
                             int height,
                             double scale_factor,
                             int cef_target_fps,
                             const std::string& frame_channel_id,
                             bool transparent,
                             const std::string& browser_state_key,
                             const std::string& resource_root_path,
                             unsigned int create_sequence);

  void OnPageNavigation(CefRefPtr<CefBrowser> browser) override;
  void OnPageRendererTerminated(CefRefPtr<CefBrowser> browser) override;
  void OnAfterCreated(CefRefPtr<CefBrowser> browser) override;
  void OnAfterCreatedForSurface(const std::string& surface_id,
                                CefRefPtr<CefBrowser> browser) override;
  void OnBeforeClose(CefRefPtr<CefBrowser> browser) override;
  void OnPopupActivity(bool added) override;
  void OnLoadEnd(CefRefPtr<CefBrowser> browser,
                 CefRefPtr<CefFrame> frame,
                 int http_status_code) override;
  void OnLoadingStateChange(CefRefPtr<CefBrowser> browser,
                            bool isLoading,
                            bool canGoBack,
                            bool canGoForward) override;
  bool OnProcessMessageReceived(CefRefPtr<CefBrowser> browser,
                                CefRefPtr<CefFrame> frame,
                                CefProcessId source_process,
                                CefRefPtr<CefProcessMessage> message) override;
  void OnTitleChange(CefRefPtr<CefBrowser> browser,
                     const CefString& title) override;
  bool OnCursorChangeForSurface(
      const std::string& surface_id,
      CefRefPtr<CefBrowser> browser,
      CefCursorHandle cursor,
      cef_cursor_type_t type,
      const CefCursorInfo& custom_cursor_info) override;
  void OnLoadError(CefRefPtr<CefBrowser> browser,
                   CefRefPtr<CefFrame> frame,
                   ErrorCode error_code,
                   const CefString& error_text,
                   const CefString& failed_url) override;
  void OnAddressChange(CefRefPtr<CefBrowser> browser,
                       CefRefPtr<CefFrame> frame,
                       const CefString& url) override;
  void GetViewRect(CefRefPtr<CefBrowser> browser, CefRect& rect) override;
  bool GetRootScreenRect(CefRefPtr<CefBrowser> browser,
                         CefRect& rect) override;
  void GetViewRectForSurface(const std::string& surface_id,
                             CefRect& rect) override;
  bool GetRootScreenRectForSurface(const std::string& surface_id,
                                   CefRect& rect);
  bool GetScreenPoint(CefRefPtr<CefBrowser> browser,
                      int viewX,
                      int viewY,
                      int& screenX,
                      int& screenY) override;
  bool GetScreenPointForSurface(const std::string& surface_id,
                                int viewX,
                                int viewY,
                                int& screenX,
                                int& screenY);
  bool GetScreenInfo(CefRefPtr<CefBrowser> browser,
                     CefScreenInfo& screen_info) override;
  bool GetScreenInfoForSurface(const std::string& surface_id,
                               CefScreenInfo& screen_info) override;
  void OnPopupShow(CefRefPtr<CefBrowser> browser, bool show) override;
  void OnPopupSize(CefRefPtr<CefBrowser> browser,
                   const CefRect& rect) override;
  void OnPaint(CefRefPtr<CefBrowser> browser,
               PaintElementType type,
               const RectList& dirty_rects,
               const void* buffer,
               int width,
               int height) override;
  void OnImeCompositionRangeChanged(
      CefRefPtr<CefBrowser> browser,
      const CefRange& selected_range,
      const RectList& character_bounds) override;
  void OnAcceleratedPaint(CefRefPtr<CefBrowser> browser,
                          PaintElementType type,
                          const RectList& dirty_rects,
                          const CefAcceleratedPaintInfo& info) override;

  void OnTimeout();
  bool ResolveBrowserIdentity(CefRefPtr<CefBrowser> browser,
                              ResourceSurfaceIdentity* identity) override;
  bool ResolveResourceRequest(CefRefPtr<CefBrowser> browser,
                              CefRefPtr<CefFrame> frame,
                              ResourceSurfaceIdentity* identity) override;
  void ReportResourceReject(const std::string& surface_id,
                            const std::string& reason,
                            const std::string& token_short_digest) override;

 private:
  void StartControlPolling();
  void PollControlChannel();
  // Thread-pool callback fired when the host signals the control wakeup event.
  // It runs off the UI thread, so it does nothing but marshal a drain onto
  // TID_UI -- the only context allowed to parse commands and mutate sequence
  // state.
  static VOID CALLBACK OnControlWakeupSignaled(PVOID context, BOOLEAN timed_out);
  // Coalesced UI-thread entry for a pipe/event wakeup: drains queued lines once
  // without rescheduling the periodic poll. The thread-pool callback posts at
  // most one of these per burst (guarded by control_wakeup_poll_pending_), so a
  // flood of input commands collapses into a single batched read instead of one
  // UI-thread task per command.
  void OnControlWakeupPoll();
  // Handle any control lines queued by the pipe reader. Shared by the periodic
  // PollControlChannel and the event-driven OnControlWakeupPoll; both run on TID_UI.
  void DrainControlOnce();
  void OnControlPipeLinesAvailable();
  void StopControlWakeupWait();
  void StopControlPipeReader();
  bool HostLeaseExpired();
  void CloseHostWatchdog();
  void HandleControlLine(const std::string& line,
                         std::unique_ptr<ControlCommand>* pending_move);
  void FlushPendingPointerMove(std::unique_ptr<ControlCommand>* pending_move);

  SurfaceState* SurfaceForId(const std::string& surface_id);
  CefRefPtr<CefBrowser> BrowserForSurface(const std::string& surface_id);
  SurfaceState* SurfaceForBrowser(CefRefPtr<CefBrowser> browser);
  SurfaceState* PrepareSurfaceState(const std::string& surface_id,
                                    const std::string& url,
                                     int width,
                                     int height,
                                     double scale_factor,
                                     int cef_target_fps,
                                     const std::string& frame_channel_id,
                                     bool transparent);
  bool ValidateSurfaceUpdate(SurfaceState* existing,
                             const std::string& surface_id,
                             const std::string& url,
                             const std::string& browser_state_key,
                             const std::string& resource_root_path,
                             bool transparent,
                             unsigned int create_sequence);
  bool UpdateLiveSurface(SurfaceState* surface,
                         const std::string& url,
                         int width,
                         int height,
                         double previous_scale_factor,
                         int previous_cef_target_fps,
                         unsigned int create_sequence);
  bool StartSurfaceBrowser(SurfaceState* surface,
                           const std::string& surface_id,
                           const std::string& url,
                           int width,
                           int height,
                           bool transparent,
                           unsigned int create_sequence);
  void CloseSurfaceResources(SurfaceState* surface);
  CefRefPtr<CefRequestContext> RequestContextForBrowserState(
      const std::string& browser_state_key);
  void ReleaseBrowserState(const std::string& browser_state_key);
  void ReleaseSurfaceBrowserState(SurfaceState* surface);
  bool RemoveSurfaceForBrowser(CefRefPtr<CefBrowser> browser,
                               const char* reason);
  void AckResetSurfacesIfComplete();
  void MaybeQuitMessageLoop();
  bool ResizeSurface(const std::string& surface_id,
                     int width,
                     int height,
                     double scale_factor);
  bool UpdateSurfaceGeometry(const ControlCommand& command);
  bool UpdateSurfaceFrameRate(const std::string& surface_id,
                              int cef_target_fps);
  void HandleSurfaceFrameRate(const ControlCommand& command);
  bool RejectSurfaceCreate(unsigned int sequence,
                           const std::string& surface_id,
                           const char* message);
  void ApplyPendingSurfaceGeometry();
  void ApplyPendingSurfaceGeometry(SurfaceState& surface);
  void RefreshResizedView(SurfaceState& surface);
  bool CloseSurface(const std::string& surface_id, unsigned int sequence);
  bool ResetSurfaces(unsigned int sequence);
  std::string StatusJson() const;
  // Appends the WebUI force-close and upstream budget diagnostics to the
  // status JSON; implemented beside the counter owners in
  // helper_runtime_webui.cc.
  void AppendWebUIStatusJson(std::ostringstream& out) const;

  void HandleControlCommand(const ControlCommand& command);
  bool HandleDelegatedControlCommand(const ControlCommand& command);
  bool HandleSurfaceControlCommand(const ControlCommand& command);
  bool HandleRuntimeControlCommand(const ControlCommand& command);
  bool HandleInputControlCommand(const ControlCommand& command);
  bool Navigate(const std::string& surface_id, const std::string& url);
  bool BrowserBack(const std::string& surface_id);
  bool BrowserForward(const std::string& surface_id);
  bool BrowserReload(const std::string& surface_id);
  bool BrowserReloadIgnoreCache(const std::string& surface_id);
  bool BrowserStop(const std::string& surface_id);
  bool ExecuteMainFrameScript(const std::string& surface_id,
                              const std::string& script);
  bool ExecuteJavaScript(const std::string& surface_id,
                         const std::string& encoded_script);
  bool HandleWebUIContextLifecycle(
      SurfaceState* surface,
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefRefPtr<CefProcessMessage> message,
      nexus_web_helper::WebUIContextMessageKind kind);
  bool BeginPageCommunication(SurfaceState* surface);
  bool AdmitPageContext(SurfaceState* surface, CefRefPtr<CefFrame> frame,
      const nexus_web_helper::WebUIContextIdentity& identity);
  bool PublishWebUIContextLifecycle(
      SurfaceState* surface,
      CefRefPtr<CefBrowser> browser,
      const nexus_web_helper::WebUIContextProcessEvent& event,
      bool trusted, bool released);
  bool HandleWebUITextFocusProcessMessage(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefProcessId source_process,
      CefRefPtr<CefProcessMessage> message);
  bool HandleWebUIProcessMessage(
      CefRefPtr<CefBrowser> browser,
      CefRefPtr<CefFrame> frame,
      CefProcessId source_process,
      CefRefPtr<CefProcessMessage> message);
  nexus_web_helper::UpstreamWrite DispatchContextBoundWebUIMessage(
      const std::string& surface_id, CefRefPtr<CefFrame> frame,
      const nexus_web_helper::PageUpstreamMessage& message);
  void CheckPageInitializationDeadline(const std::string& surface_id, std::uint64_t generation, bool deferred);
  void ClearContextIdentity(SurfaceState* surface);
  // Records why a surface browser was force-closed (in-memory counters
  // surfaced through StatusJson) and then closes it.
  void ForceCloseSurfaceBrowser(CefRefPtr<CefBrowser> browser,
                                const char* reason);
  bool HandleTextInput(const ControlCommand& command);
  bool SendPointer(const ControlCommand& command);
  void RefreshPointerSampler(const ControlCommand& command,
                             CefRefPtr<CefBrowser> browser,
                             const CefMouseEvent& event);
  void StopPointerSampler();
  bool ArmPointerTimer(unsigned int generation, std::int64_t interval_us);
  void RunPointerSampler(unsigned int generation);
  void RefreshClosedPopupFrame(const std::string& surface_id,
                               unsigned int generation);

  bool ShouldWriteControlAck(ControlKind kind) const;
  void WriteControlAck(const ControlCommand& command,
                       const std::string& code,
                       const std::string& message);
  void AppendControlAck(unsigned int sequence,
                        const std::string& target,
                        const std::string& kind,
                        const std::string& code,
                        const std::string& message);
  bool AppendWebUIEvent(const std::string& surface_id,
                        const std::string& kind,
                        const std::string& encoded_payload);
  bool AppendBrowserStateEvent(SurfaceState* surface);
  bool AppendPopupRectEvent(SurfaceState* surface, bool visible);
  bool AppendBridgeEvent(const std::string& surface_id,
                         const std::string& payload);
  void PublishFrameToHost(SurfaceState* surface, const FramePublish& frame);
  void AppendLog(const std::string& line);
  void Finish(const std::string& status, bool ok);
  void WriteResults();
  void FillScreenInfo(SurfaceState* surface, CefScreenInfo& screen_info);

  void UpdateResourceIdentity(const std::string& surface_id,
                              const std::string& session_id,
                              const std::string& document_id);
  void ReportResourceRejectOnUI(const std::string& surface_id,
                                const std::string& reason,
                                const std::string& token_short_digest);
  void FlushResourceRejectOnUIForGeneration(const std::string& surface_id,
                                            const std::string& reason,
                                            unsigned int generation);
  void ClearResourceRejectState(const std::string& surface_id);
  void FlushPendingWebUIEvents();
  void FlushPendingWebUIEventsForGeneration(unsigned int generation);
  void MaybeReleaseInteractiveTimerResolutionForGeneration(
      unsigned int generation);

  HelperProcessOptions options_;
  // Declared before browser_state_store_ because the store config consumes it.
  std::shared_ptr<nexus_web_resource_scheme::LocalOriginRegistry>
      local_origin_registry_;
  BrowserStateStore browser_state_store_;
  nexus_web_helper::PreloadResourceStore preload_resources_;
  ControlPipeReader control_reader_;
  HostLease host_lease_;
  UpstreamEventSink upstream_sink_;
  nexus_web_helper::InteractiveTimerResolution interactive_timer_resolution_;
  nexus_web_helper::WebUIEventOutbox webui_event_outbox_;
  std::shared_ptr<nexus_web_helper::BrowserUpstreams> page_upstreams_;
  std::shared_ptr<nexus_web_helper::BrowserDownstreams> page_downstreams_;
  nexus_web_helper::ResourceRejectThrottle resource_reject_throttle_;
  nexus_web_helper::HighResTickTimer pointer_timer_;
  nexus_web_helper::PointerSampler pointer_sampler_;
  // Inherited auto-reset event the host signals on each control command, and the
  // thread-pool wait registered on it. The wait is unregistered (waiting for any
  // in-flight callback) before the event is closed and before this object is
  // destroyed, so a callback can never run against freed state.
  ControlWaitRegistration control_wakeup_wait_;
  // Self-reference held only while the wait is registered. It keeps the runtime
  // alive for as long as the thread-pool callback can fire, so the callback can
  // never AddRef a dying object: the object cannot be destroyed until
  // StopControlWakeupWait() unregisters the wait and drops this reference. If a
  // teardown ever skipped that (no graceful Finish), the object would simply leak
  // until process exit instead of risking a use-after-free.
  CefRefPtr<HelperRuntime> control_wait_self_ref_;
  CefRefPtr<HelperRuntime> control_pipe_self_ref_;
  CefRefPtr<HelperRuntime> pointer_timer_self_ref_;
  // Coalescing guard: true while an event-driven poll is already queued or
  // running on the UI thread. A burst of host signals (e.g. a fast pointer drag
  // emitting many commands) then posts only one UI-thread drain instead of one
  // per command, which is what kept the event channel from starving the
  // compositor under heavy input. Set on the thread-pool callback, cleared at the
  // start of the UI-thread drain so commands arriving mid-drain still re-arm it.
  std::atomic<bool> control_wakeup_poll_pending_{false};
  std::map<std::string, SurfaceState> surfaces_;
  std::size_t popup_count_ = 0;
  std::map<int, std::string> browser_surface_ids_;
  nexus_web_helper::ResourceIdentityRegistry resource_identities_;
  WindowsFrameService frame_service_;
  bool finished_ = false;
  bool quitting_ = false;
  unsigned int reset_sequence_ = 0;
  unsigned int last_control_sequence_ = 0;
  bool ok_ = false;
  std::string status_ = "not_finished";
  std::ostringstream log_;
  int load_end_count_ = 0;
  int load_error_count_ = 0;
  int last_http_status_ = 0;
  int paint_count_ = 0;
  int accelerated_count_ = 0;
  int copy_success_count_ = 0;
  int copy_fail_count_ = 0;
  int frame_publish_success_count_ = 0;
  int frame_publish_fail_count_ = 0;
  std::vector<double> frame_publish_duration_ms_;
  int last_cef_format_ = 0;
  int last_dirty_rect_count_ = 0;
  std::uint64_t last_capture_counter_ = 0;
  bool saw_shared_handle_ = false;
  std::string last_error_;
  std::string last_force_close_reason_;
  std::map<std::string, std::uint64_t> force_close_reason_counts_;


  IMPLEMENT_REFCOUNTING(HelperRuntime);
  DISALLOW_COPY_AND_ASSIGN(HelperRuntime);
};

CefRefPtr<CefClient> CreateAndStartHelperRuntime(const HelperProcessOptions& options);

#endif  // NEXUS_WEB_UI_RUNTIME_RUNTIME_HELPER_RUNTIME_H_
