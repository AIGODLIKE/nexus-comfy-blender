#ifndef NEXUS_WEB_UI_RUNTIME_WINDOWS_FRAME_SERVICE_H_
#define NEXUS_WEB_UI_RUNTIME_WINDOWS_FRAME_SERVICE_H_

#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <d3d11.h>
#include <d3d11_1.h>
#include <dxgi1_2.h>
#include <wrl/client.h>

#include <cstdint>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <vector>

#include "nexus_web_windows_frame_shared.h"
#include "win/scoped_resources.h"

struct FrameDiagnostics {
  int last_texture_width = 0;
  int last_texture_height = 0;
  int last_texture_format = 0;
  HRESULT last_d3d_device_hr = E_FAIL;
  HRESULT last_open_cef_hr = E_FAIL;
  HRESULT last_create_owned_hr = E_FAIL;
  HRESULT last_owned_mutex_query_hr = E_FAIL;
  HRESULT last_owned_mutex_acquire_hr = E_FAIL;
  HRESULT last_owned_mutex_release_hr = E_FAIL;
  HRESULT last_query_resource_hr = E_FAIL;
  HRESULT last_create_owned_handle_hr = E_FAIL;
  HRESULT last_copy_hr = E_FAIL;
  LUID adapter_luid = {};
  std::string adapter_name;
};

// One frame's handoff descriptor produced by the Windows frame compositor.
struct FramePublish {
  bool ok = false;
  // Borrowed Helper-process source handle. It is published only as an
  // authenticated remote token; neither this value nor the token is a HANDLE
  // in the host process.
  HANDLE helper_shared_handle = nullptr;
  std::uint32_t helper_pid = 0;
  std::uint32_t helper_session_id = 0;
  std::uint64_t helper_creation_time = 0;
  std::uint64_t token_sequence = 0;
  std::uint64_t generation = 0;
  std::uint32_t ring_slot = 0;
  int width = 0;
  int height = 0;
  int format = 0;  // DXGI_FORMAT
};

class WindowsFrameService {
 public:
  WindowsFrameService();
  ~WindowsFrameService();

  FramePublish CopyCefFrameForSurface(const std::string& surface_id,
                                      HANDLE cef_handle,
                                      bool create_named_handle,
                                      int host_pid);
  FramePublish CopyCefPopupFrameForSurface(const std::string& surface_id,
                                           HANDLE cef_handle,
                                           bool create_named_handle,
                                           int host_pid);
  FramePublish ComposeCurrentFrameForSurface(const std::string& surface_id,
                                             bool create_named_handle,
                                             int host_pid);
  void SetPopupVisible(const std::string& surface_id, bool visible);
  void SetPopupRect(const std::string& surface_id,
                    int x,
                    int y,
                    int width,
                    int height);
  bool ReleaseSurface(const std::string& surface_id);
  bool BindSurfaceFrameChannel(
      const std::string& surface_id,
      NexusWebWindowsFrameSharedMemory* shared_memory,
      HANDLE shared_mapping);
  void ReapRetiredSurfaces();
  void Shutdown();

  const FrameDiagnostics& diagnostics() const { return diagnostics_; }
  bool terminal() const { return terminal_; }

 private:
  // One reused shared texture in a surface's ring. The D3D texture and its NT
  // handle live in the Helper for the generation. The host claims a token and
  // creates its own local duplicate only on first import.
  struct OwnedRingTexture {
    Microsoft::WRL::ComPtr<ID3D11Texture2D> texture;
    Microsoft::WRL::ComPtr<IDXGIKeyedMutex> mutex;
    nexus_web_helper::ScopedKernelHandle shared_handle;
    std::uint64_t token_sequence = 0;
    bool unusable = false;
    // ReleaseSync failed after this process acquired the keyed mutex. The
    // texture graph must survive until process exit; it cannot be destroyed or
    // reused merely because its publication token has been revoked.
    bool release_ownership_unresolved = false;
  };

  struct RingReplacement {
    std::vector<OwnedRingTexture> entries;
    nexus_web_helper::ScopedKernelHandle host_process;
    UINT width = 0;
    UINT height = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool named = false;
    std::uint64_t generation = 0;
    std::uint32_t helper_pid = 0;
    std::uint32_t helper_session_id = 0;
    std::uint64_t helper_creation_time = 0;
    int host_pid = 0;
  };

  struct LayerTexture {
    Microsoft::WRL::ComPtr<ID3D11Texture2D> texture;
    UINT width = 0;
    UINT height = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
  };

  // A surface's cross-process shared-texture ring (triple buffered). Rebuilt only
  // when the CEF frame size/format or the named flag changes; the generation
  // increments on every rebuild so the native side re-imports exactly then.
  struct SurfaceRing {
    std::vector<OwnedRingTexture> entries;
    LayerTexture view_layer;
    LayerTexture popup_layer;
    RECT popup_rect_px = {};
    bool popup_visible = false;
    UINT width = 0;
    UINT height = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    bool named = false;
    std::uint64_t generation = 0;
    std::size_t next_index = 0;
    nexus_web_helper::ScopedKernelHandle host_process;
    nexus_web_helper::ScopedKernelHandle frame_mapping;
    nexus_web_helper::ScopedMappedView frame_view;
    NexusWebWindowsFrameSharedMemory* bound_shared_memory = nullptr;
    NexusWebWindowsFrameSharedMemory* shared_memory = nullptr;
    std::uint32_t helper_pid = 0;
    std::uint32_t helper_session_id = 0;
    std::uint64_t helper_creation_time = 0;
    int host_pid = 0;
    // Built at most once for the currently requested configuration and retained
    // while an old CLAIMED token resolves. It has never been published, so it
    // can be discarded safely if the requested size/configuration changes.
    std::optional<RingReplacement> pending_replacement;
  };

  bool OpenCefTexture(
      HANDLE cef_handle,
      Microsoft::WRL::ComPtr<ID3D11Texture2D>* cef_texture);
  bool PrepareForD3DDeviceChange();
  std::wstring NextFrameSharedName();
  bool BuildSurfaceRing(RingReplacement* replacement,
                        const D3D11_TEXTURE2D_DESC& source_desc,
                        bool create_named,
                        int host_pid,
                        std::uint64_t previous_generation);
  bool UpdateLayerTexture(LayerTexture* layer,
                          ID3D11Texture2D* source,
                          const D3D11_TEXTURE2D_DESC& source_desc);
  FramePublish PublishCompositeForSurface(const std::string& surface_id,
                                           SurfaceRing* ring,
                                           bool create_named,
                                           int host_pid);
  bool PrepareSurfaceRingForPublish(
      SurfaceRing* ring,
      const D3D11_TEXTURE2D_DESC& output_desc,
      bool create_named,
      int host_pid);
  std::optional<std::size_t> CopyCompositeIntoAvailableRingSlot(
      SurfaceRing* ring);
  void CopyPopupLayer(SurfaceRing* ring, ID3D11Texture2D* target);
  bool ReleaseSurfaceRing(SurfaceRing* ring);
  void CommitSurfaceRingReplacement(SurfaceRing* ring);
  void DiscardSurfaceRingReplacement(SurfaceRing* ring);
  void CollectRetiredSurfaceRings();
  void ResetSurfaceFrameChannel(SurfaceRing* ring);
  void AbandonSurfaceRingAtProcessExit(SurfaceRing* ring);
  bool RevokeFrameToken(SurfaceRing* ring,
                        std::size_t ring_slot,
                        OwnedRingTexture* entry);

  Microsoft::WRL::ComPtr<ID3D11Device> d3d_device_;
  Microsoft::WRL::ComPtr<ID3D11Device1> d3d_device1_;
  Microsoft::WRL::ComPtr<ID3D11DeviceContext> d3d_context_;
  FrameDiagnostics diagnostics_;
  std::uint64_t next_shared_name_serial_ = 1;
  std::uint64_t next_token_sequence_ = 1;
  // Producer ring per surface id. WindowsFrameService is shared across surfaces,
  // so the ring state must be keyed by surface; all access is on the CEF UI
  // thread, so no locking is needed.
  std::map<std::string, SurfaceRing> surface_rings_;
  std::set<std::string> retiring_surface_ids_;
  // Failed keyed-mutex releases retain their complete D3D dependency graph.
  // The bound is process-wide: crossing it makes the Helper terminal, and the
  // runtime closes the process so the host supervisor can rebuild cleanly.
  std::vector<OwnedRingTexture> quarantined_entries_;
  bool terminal_ = false;
  // Ring size: triple buffering decouples the producer from the consumer's GPU
  // queue without unbounded memory. Must stay <= the native ring cache bound.
  static constexpr std::size_t kRingSize = 3;
  static constexpr std::size_t kMaxRetiredSurfaceRings = 64;
  static constexpr std::size_t kMaxQuarantinedEntries = kRingSize * 4;
};

#endif  // NEXUS_WEB_UI_RUNTIME_WINDOWS_FRAME_SERVICE_H_
