#include "frame/windows_frame_service.h"

#include <sddl.h>

#include <algorithm>
#include <optional>
#include <utility>
#include <vector>

#include "win/scoped_resources.h"

using Microsoft::WRL::ComPtr;

namespace {

std::uint64_t FileTimeValue(const FILETIME& value) {
  ULARGE_INTEGER integer{};
  integer.LowPart = value.dwLowDateTime;
  integer.HighPart = value.dwHighDateTime;
  return integer.QuadPart;
}

bool CurrentProcessIdentity(std::uint32_t* process_id,
                            std::uint32_t* session_id,
                            std::uint64_t* creation_time) {
  if (process_id == nullptr || session_id == nullptr || creation_time == nullptr) {
    return false;
  }
  FILETIME created{};
  FILETIME exited{};
  FILETIME kernel{};
  FILETIME user{};
  const DWORD pid = GetCurrentProcessId();
  DWORD session = 0;
  if (!GetProcessTimes(
          GetCurrentProcess(), &created, &exited, &kernel, &user) ||
      !ProcessIdToSessionId(pid, &session)) {
    return false;
  }
  *process_id = pid;
  *session_id = session;
  *creation_time = FileTimeValue(created);
  return *creation_time != 0;
}

class ScopedKeyedMutexAcquire {
 public:
  explicit ScopedKeyedMutexAcquire(IDXGIKeyedMutex* mutex) : mutex_(mutex) {}
  ~ScopedKeyedMutexAcquire() {
    if (acquired_) {
      (void)mutex_->ReleaseSync(0);
    }
  }

  ScopedKeyedMutexAcquire(const ScopedKeyedMutexAcquire&) = delete;
  ScopedKeyedMutexAcquire& operator=(const ScopedKeyedMutexAcquire&) = delete;

  HRESULT Acquire(DWORD timeout_ms) {
    if (mutex_ == nullptr || acquired_) {
      return E_UNEXPECTED;
    }
    const HRESULT result = mutex_->AcquireSync(0, timeout_ms);
    /* WAIT_ABANDONED transfers ownership just like a normal successful wait.
       The resource is inconsistent and must not be copied, but the guard still
       has to release the acquired mutex before the entry is quarantined. */
    acquired_ = result == S_OK || result == static_cast<HRESULT>(WAIT_ABANDONED);
    return result;
  }

  HRESULT Release() {
    if (!acquired_) {
      return E_UNEXPECTED;
    }
    /* An explicit release is attempted exactly once. A failed ReleaseSync
       poisons the caller's graph; retrying from the destructor would mutate
       that graph after the failure was already classified. */
    acquired_ = false;
    return mutex_->ReleaseSync(0);
  }

 private:
  IDXGIKeyedMutex* mutex_ = nullptr;  // borrowed from the ring entry
  bool acquired_ = false;
};

// RAII current-user security descriptor for the diagnostic named shared handle.
// Builds a DACL that grants full access only to the current user's SID so the
// named kernel object is never readable by other accounts. Fails closed: if the
// descriptor cannot be built, callers must not create the named object.
struct CurrentUserSecurityAttributes {
  SECURITY_ATTRIBUTES attributes{};
  nexus_web_helper::ScopedLocalMemory<void> descriptor;
  bool ok = false;

  CurrentUserSecurityAttributes() {
    nexus_web_helper::ScopedKernelHandle token;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, token.Out())) {
      return;
    }
    DWORD size = 0;
    GetTokenInformation(token.Get(), TokenUser, nullptr, 0, &size);
    if (size == 0) {
      return;
    }
    std::vector<unsigned char> buffer(size);
    const BOOL got =
        GetTokenInformation(token.Get(), TokenUser, buffer.data(), size, &size);
    if (!got) {
      return;
    }
    const TOKEN_USER* token_user =
        reinterpret_cast<const TOKEN_USER*>(buffer.data());
    nexus_web_helper::ScopedLocalMemory<wchar_t> sid_text;
    if (!ConvertSidToStringSidW(token_user->User.Sid, sid_text.Out())) {
      return;
    }
    std::wstring sddl = L"D:(A;;GA;;;";
    sddl += sid_text.Get();
    sddl += L")";
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.c_str(), SDDL_REVISION_1, descriptor.Out(), nullptr)) {
      return;
    }
    attributes.nLength = sizeof(attributes);
    attributes.lpSecurityDescriptor = descriptor.Get();
    attributes.bInheritHandle = FALSE;
    ok = true;
  }

  CurrentUserSecurityAttributes(const CurrentUserSecurityAttributes&) = delete;
  CurrentUserSecurityAttributes& operator=(const CurrentUserSecurityAttributes&) =
      delete;
};

}  // namespace

FramePublish WindowsFrameService::CopyCefFrameForSurface(
    const std::string& surface_id,
    HANDLE cef_handle,
    bool create_named_handle,
    int host_pid) {
  FramePublish out;
  CollectRetiredSurfaceRings();
  if (retiring_surface_ids_.find(surface_id) != retiring_surface_ids_.end() ||
      (retiring_surface_ids_.size() >= kMaxRetiredSurfaceRings &&
       surface_rings_.find(surface_id) == surface_rings_.end())) {
    diagnostics_.last_copy_hr = E_PENDING;
    return out;
  }
  if (!cef_handle) {
    diagnostics_.last_copy_hr = E_HANDLE;
    return out;
  }

  ComPtr<ID3D11Texture2D> cef_texture;
  if (!OpenCefTexture(cef_handle, &cef_texture)) {
    diagnostics_.last_copy_hr = diagnostics_.last_open_cef_hr;
    return out;
  }

  D3D11_TEXTURE2D_DESC cef_desc = {};
  cef_texture->GetDesc(&cef_desc);
  diagnostics_.last_texture_width = cef_desc.Width;
  diagnostics_.last_texture_height = cef_desc.Height;
  diagnostics_.last_texture_format = static_cast<int>(cef_desc.Format);

  SurfaceRing& ring = surface_rings_[surface_id];
  if (!UpdateLayerTexture(&ring.view_layer, cef_texture.Get(), cef_desc)) {
    return out;
  }
  return PublishCompositeForSurface(surface_id, &ring, create_named_handle,
                                    host_pid);
}

FramePublish WindowsFrameService::CopyCefPopupFrameForSurface(
    const std::string& surface_id,
    HANDLE cef_handle,
    bool create_named_handle,
    int host_pid) {
  FramePublish out;
  CollectRetiredSurfaceRings();
  if (retiring_surface_ids_.find(surface_id) != retiring_surface_ids_.end() ||
      (retiring_surface_ids_.size() >= kMaxRetiredSurfaceRings &&
       surface_rings_.find(surface_id) == surface_rings_.end())) {
    diagnostics_.last_copy_hr = E_PENDING;
    return out;
  }
  if (!cef_handle) {
    diagnostics_.last_copy_hr = E_HANDLE;
    return out;
  }

  ComPtr<ID3D11Texture2D> cef_texture;
  if (!OpenCefTexture(cef_handle, &cef_texture)) {
    diagnostics_.last_copy_hr = diagnostics_.last_open_cef_hr;
    return out;
  }

  D3D11_TEXTURE2D_DESC cef_desc = {};
  cef_texture->GetDesc(&cef_desc);
  diagnostics_.last_texture_width = cef_desc.Width;
  diagnostics_.last_texture_height = cef_desc.Height;
  diagnostics_.last_texture_format = static_cast<int>(cef_desc.Format);

  SurfaceRing& ring = surface_rings_[surface_id];
  if (!UpdateLayerTexture(&ring.popup_layer, cef_texture.Get(), cef_desc)) {
    return out;
  }
  return PublishCompositeForSurface(surface_id, &ring, create_named_handle,
                                    host_pid);
}

FramePublish WindowsFrameService::ComposeCurrentFrameForSurface(
    const std::string& surface_id,
    bool create_named_handle,
    int host_pid) {
  CollectRetiredSurfaceRings();
  const auto found = surface_rings_.find(surface_id);
  if (found == surface_rings_.end()) {
    diagnostics_.last_copy_hr = E_FAIL;
    return FramePublish();
  }
  return PublishCompositeForSurface(surface_id, &found->second,
                                    create_named_handle, host_pid);
}

void WindowsFrameService::SetPopupVisible(const std::string& surface_id,
                                          bool visible) {
  SurfaceRing* ring = nullptr;
  const auto found = surface_rings_.find(surface_id);
  if (found == surface_rings_.end()) {
    if (!visible) {
      return;
    }
    ring = &surface_rings_[surface_id];
  } else {
    ring = &found->second;
  }
  ring->popup_visible = visible;
  if (!visible) {
    ring->popup_rect_px = {};
    ring->popup_layer.texture.Reset();
    ring->popup_layer.width = 0;
    ring->popup_layer.height = 0;
    ring->popup_layer.format = DXGI_FORMAT_UNKNOWN;
  }
}

void WindowsFrameService::SetPopupRect(const std::string& surface_id,
                                       int x,
                                       int y,
                                       int width,
                                       int height) {
  const int safe_width = std::max(0, width);
  const int safe_height = std::max(0, height);
  SurfaceRing* ring = nullptr;
  const auto found = surface_rings_.find(surface_id);
  if (found == surface_rings_.end()) {
    if (safe_width == 0 || safe_height == 0) {
      return;
    }
    ring = &surface_rings_[surface_id];
  } else {
    ring = &found->second;
  }
  ring->popup_rect_px.left = x;
  ring->popup_rect_px.top = y;
  ring->popup_rect_px.right = x + safe_width;
  ring->popup_rect_px.bottom = y + safe_height;
}

bool WindowsFrameService::UpdateLayerTexture(
    LayerTexture* layer,
    ID3D11Texture2D* source,
    const D3D11_TEXTURE2D_DESC& source_desc) {
  if (layer == nullptr || source == nullptr) {
    diagnostics_.last_copy_hr = E_POINTER;
    return false;
  }
  const bool needs_rebuild =
      !layer->texture || layer->width != source_desc.Width ||
      layer->height != source_desc.Height || layer->format != source_desc.Format;
  if (needs_rebuild) {
    D3D11_TEXTURE2D_DESC layer_desc = source_desc;
    layer_desc.MipLevels = 1;
    layer_desc.ArraySize = 1;
    layer_desc.SampleDesc.Count = 1;
    layer_desc.SampleDesc.Quality = 0;
    layer_desc.Usage = D3D11_USAGE_DEFAULT;
    layer_desc.CPUAccessFlags = 0;
    layer_desc.MiscFlags = 0;
    layer_desc.BindFlags = D3D11_BIND_SHADER_RESOURCE |
                           D3D11_BIND_RENDER_TARGET;
    Microsoft::WRL::ComPtr<ID3D11Texture2D> texture;
    const HRESULT hr =
        d3d_device_->CreateTexture2D(&layer_desc, nullptr, &texture);
    diagnostics_.last_create_owned_hr = hr;
    if (FAILED(hr) || !texture) {
      diagnostics_.last_copy_hr = hr;
      return false;
    }
    layer->texture = texture;
    layer->width = source_desc.Width;
    layer->height = source_desc.Height;
    layer->format = source_desc.Format;
  }
  d3d_context_->CopyResource(layer->texture.Get(), source);
  const HRESULT device_status = d3d_device_->GetDeviceRemovedReason();
  if (FAILED(device_status)) {
    diagnostics_.last_d3d_device_hr = device_status;
    diagnostics_.last_copy_hr = device_status;
    return false;
  }
  diagnostics_.last_copy_hr = S_OK;
  return true;
}

bool WindowsFrameService::PrepareSurfaceRingForPublish(
    SurfaceRing* ring,
    const D3D11_TEXTURE2D_DESC& output_desc,
    bool create_named,
    int host_pid) {
  const bool ring_unusable = std::any_of(
      ring->entries.begin(), ring->entries.end(),
      [](const OwnedRingTexture& entry) { return entry.unusable; });
  const bool need_rebuild =
      ring->entries.empty() || ring_unusable ||
      ring->width != output_desc.Width ||
      ring->height != output_desc.Height || ring->format != output_desc.Format ||
      ring->named != create_named || ring->host_pid != host_pid;
  if (need_rebuild) {
    const bool pending_matches =
        ring->pending_replacement.has_value() &&
        ring->pending_replacement->width == output_desc.Width &&
        ring->pending_replacement->height == output_desc.Height &&
        ring->pending_replacement->format == output_desc.Format &&
        ring->pending_replacement->named == create_named &&
        ring->pending_replacement->host_pid == host_pid;
    if (!pending_matches) {
      DiscardSurfaceRingReplacement(ring);
      RingReplacement replacement;
      if (!BuildSurfaceRing(
              &replacement, output_desc, create_named, host_pid,
              ring->generation)) {
        diagnostics_.last_copy_hr = diagnostics_.last_create_owned_handle_hr;
        return false;
      }
      ring->pending_replacement.emplace(std::move(replacement));
    }
    // The complete candidate remains owned by the surface while an old token is
    // CLAIMED. Every later paint retries only revocation/commit; it never
    // allocates another identical ring.
    if (!ReleaseSurfaceRing(ring)) {
      diagnostics_.last_copy_hr = terminal_ ? E_ABORT : E_PENDING;
      return false;
    }
    CommitSurfaceRingReplacement(ring);
  }
  if (ring->entries.empty()) {
    diagnostics_.last_copy_hr = E_FAIL;
    return false;
  }
  return true;
}

std::optional<std::size_t>
WindowsFrameService::CopyCompositeIntoAvailableRingSlot(SurfaceRing* ring) {
  // Wait-free acquire: never block the CEF UI thread on the consumer. Try the
  // round-robin slot first, then the rest, each with a zero timeout, and use the
  // first whose keyed mutex is free. If every slot is still held by Blender,
  // drop this frame instead of stalling the producer; the next paint will carry
  // the latest composited view.
  const std::size_t ring_size = ring->entries.size();
  for (std::size_t attempt = 0; attempt < ring_size; ++attempt) {
    const std::size_t candidate = (ring->next_index + attempt) % ring_size;
    if (ring->entries[candidate].unusable) {
      continue;
    }
    ScopedKeyedMutexAcquire acquire(ring->entries[candidate].mutex.Get());
    const HRESULT acquired = acquire.Acquire(0);
    diagnostics_.last_owned_mutex_acquire_hr = acquired;
    if (acquired == static_cast<HRESULT>(WAIT_ABANDONED)) {
      OwnedRingTexture& entry = ring->entries[candidate];
      entry.unusable = true;
      const HRESULT released = acquire.Release();
      entry.release_ownership_unresolved = FAILED(released);
      diagnostics_.last_owned_mutex_release_hr = released;
      diagnostics_.last_copy_hr = FAILED(released) ? released : E_FAIL;
      return std::nullopt;
    }
    if (acquired == S_OK) {
      OwnedRingTexture& entry = ring->entries[candidate];
      d3d_context_->CopyResource(
          entry.texture.Get(), ring->view_layer.texture.Get());
      CopyPopupLayer(ring, entry.texture.Get());
      d3d_context_->Flush();
      const HRESULT released = acquire.Release();
      diagnostics_.last_owned_mutex_release_hr = released;
      if (FAILED(released)) {
        entry.unusable = true;
        entry.release_ownership_unresolved = true;
        diagnostics_.last_copy_hr = released;
        return std::nullopt;
      }
      const HRESULT device_status = d3d_device_->GetDeviceRemovedReason();
      if (FAILED(device_status)) {
        diagnostics_.last_d3d_device_hr = device_status;
        diagnostics_.last_copy_hr = device_status;
        return std::nullopt;
      }
      ring->next_index = (candidate + 1) % ring_size;
      return candidate;
    }
    if (acquired != static_cast<HRESULT>(WAIT_TIMEOUT)) {
      // A real keyed-mutex failure rather than mere contention: report and bail.
      diagnostics_.last_copy_hr = acquired;
      return std::nullopt;
    }
  }
  diagnostics_.last_copy_hr = DXGI_ERROR_WAS_STILL_DRAWING;
  return std::nullopt;
}

FramePublish WindowsFrameService::PublishCompositeForSurface(
    const std::string& surface_id,
    SurfaceRing* ring,
    bool create_named,
    int host_pid) {
  FramePublish out;
  if (ring == nullptr || !ring->view_layer.texture || terminal_) {
    diagnostics_.last_copy_hr = E_FAIL;
    return out;
  }
  D3D11_TEXTURE2D_DESC output_desc = {};
  ring->view_layer.texture->GetDesc(&output_desc);
  if (!PrepareSurfaceRingForPublish(
          ring, output_desc, create_named, host_pid)) {
    return out;
  }
  const std::optional<std::size_t> index =
      CopyCompositeIntoAvailableRingSlot(ring);
  if (!index.has_value()) {
    return out;
  }
  OwnedRingTexture& entry = ring->entries[*index];

  out.ok = true;
  out.helper_shared_handle = entry.shared_handle.Get();
  out.helper_pid = ring->helper_pid;
  out.helper_session_id = ring->helper_session_id;
  out.helper_creation_time = ring->helper_creation_time;
  out.token_sequence = entry.token_sequence;
  out.generation = ring->generation;
  out.ring_slot = static_cast<std::uint32_t>(*index);
  out.width = static_cast<int>(output_desc.Width);
  out.height = static_cast<int>(output_desc.Height);
  out.format = static_cast<int>(output_desc.Format);
  diagnostics_.last_copy_hr = S_OK;
  return out;
}

void WindowsFrameService::CopyPopupLayer(SurfaceRing* ring,
                                         ID3D11Texture2D* target) {
  if (ring == nullptr || target == nullptr || !ring->popup_visible ||
      !ring->popup_layer.texture) {
    return;
  }
  if (ring->popup_layer.format != ring->format) {
    return;
  }
  const int rect_width = ring->popup_rect_px.right - ring->popup_rect_px.left;
  const int rect_height = ring->popup_rect_px.bottom - ring->popup_rect_px.top;
  if (rect_width <= 0 || rect_height <= 0) {
    return;
  }

  int dest_x = ring->popup_rect_px.left;
  int dest_y = ring->popup_rect_px.top;
  int src_x = 0;
  int src_y = 0;
  int copy_width =
      std::min(rect_width, static_cast<int>(ring->popup_layer.width));
  int copy_height =
      std::min(rect_height, static_cast<int>(ring->popup_layer.height));
  if (dest_x < 0) {
    src_x = -dest_x;
    copy_width -= src_x;
    dest_x = 0;
  }
  if (dest_y < 0) {
    src_y = -dest_y;
    copy_height -= src_y;
    dest_y = 0;
  }
  copy_width = std::min(copy_width, static_cast<int>(ring->width) - dest_x);
  copy_height = std::min(copy_height, static_cast<int>(ring->height) - dest_y);
  if (copy_width <= 0 || copy_height <= 0) {
    return;
  }

  D3D11_BOX source_box = {};
  source_box.left = static_cast<UINT>(src_x);
  source_box.top = static_cast<UINT>(src_y);
  source_box.front = 0;
  source_box.right = static_cast<UINT>(src_x + copy_width);
  source_box.bottom = static_cast<UINT>(src_y + copy_height);
  source_box.back = 1;
  d3d_context_->CopySubresourceRegion(
      target, 0, static_cast<UINT>(dest_x), static_cast<UINT>(dest_y), 0,
      ring->popup_layer.texture.Get(), 0, &source_box);
}

bool WindowsFrameService::BuildSurfaceRing(
    RingReplacement* replacement,
    const D3D11_TEXTURE2D_DESC& source_desc,
    bool create_named,
    int host_pid,
    std::uint64_t previous_generation) {
  static_assert(kRingSize <= NEXUS_WEB_WINDOWS_FRAME_TOKEN_CAPACITY,
                "frame ring exceeds shared token capacity");
  if (replacement == nullptr) {
    diagnostics_.last_create_owned_handle_hr = E_POINTER;
    return false;
  }
  D3D11_TEXTURE2D_DESC owned_desc = {};
  owned_desc.Width = source_desc.Width;
  owned_desc.Height = source_desc.Height;
  owned_desc.MipLevels = 1;
  owned_desc.ArraySize = 1;
  owned_desc.Format = source_desc.Format;
  owned_desc.SampleDesc.Count = 1;
  owned_desc.SampleDesc.Quality = 0;
  owned_desc.Usage = D3D11_USAGE_DEFAULT;
  owned_desc.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET;
  owned_desc.CPUAccessFlags = 0;
  owned_desc.MiscFlags =
      D3D11_RESOURCE_MISC_SHARED_NTHANDLE | D3D11_RESOURCE_MISC_SHARED_KEYEDMUTEX;

  const SECURITY_ATTRIBUTES* security_attributes = nullptr;
  std::optional<CurrentUserSecurityAttributes> named_security;
  if (create_named) {
    named_security.emplace();
    if (!named_security->ok) {
      diagnostics_.last_create_owned_handle_hr = E_ACCESSDENIED;
      return false;
    }
    security_attributes = &named_security->attributes;
  }

  if (host_pid <= 0) {
    diagnostics_.last_create_owned_handle_hr = E_INVALIDARG;
    return false;
  }
  nexus_web_helper::ScopedKernelHandle host_process(
      OpenProcess(SYNCHRONIZE, FALSE, static_cast<DWORD>(host_pid)));
  if (!host_process.IsValid()) {
    diagnostics_.last_create_owned_handle_hr = E_ACCESSDENIED;
    return false;
  }
  std::uint32_t helper_pid = 0;
  std::uint32_t helper_session_id = 0;
  std::uint64_t helper_creation_time = 0;
  if (!CurrentProcessIdentity(
          &helper_pid, &helper_session_id, &helper_creation_time)) {
    diagnostics_.last_create_owned_handle_hr = E_FAIL;
    return false;
  }

  std::vector<OwnedRingTexture> entries;
  entries.reserve(kRingSize);
  for (std::size_t i = 0; i < kRingSize; ++i) {
    OwnedRingTexture entry;
    HRESULT hr = d3d_device_->CreateTexture2D(&owned_desc, nullptr, &entry.texture);
    diagnostics_.last_create_owned_hr = hr;
    if (SUCCEEDED(hr) && entry.texture) {
      hr = entry.texture.As(&entry.mutex);
      diagnostics_.last_owned_mutex_query_hr = hr;
    }
    ComPtr<IDXGIResource1> resource;
    if (SUCCEEDED(hr) && entry.mutex) {
      hr = entry.texture.As(&resource);
      diagnostics_.last_query_resource_hr = hr;
    }
    if (SUCCEEDED(hr) && resource) {
      std::wstring shared_name;
      LPCWSTR name_ptr = nullptr;
      if (create_named) {
        shared_name = NextFrameSharedName();
        name_ptr = shared_name.c_str();
      }
      hr = resource->CreateSharedHandle(
          security_attributes,
          DXGI_SHARED_RESOURCE_READ | DXGI_SHARED_RESOURCE_WRITE, name_ptr,
          entry.shared_handle.Out());
      diagnostics_.last_create_owned_handle_hr = hr;
    }
    if (FAILED(hr) || !entry.shared_handle.IsValid()) {
      return false;
    }
    entry.token_sequence = next_token_sequence_++;
    if (entry.token_sequence == 0) {
      entry.token_sequence = next_token_sequence_++;
    }
    entries.push_back(std::move(entry));
  }

  replacement->entries = std::move(entries);
  replacement->host_process = std::move(host_process);
  replacement->width = source_desc.Width;
  replacement->height = source_desc.Height;
  replacement->format = source_desc.Format;
  replacement->named = create_named;
  replacement->generation = previous_generation + 1;
  if (replacement->generation == 0) {
    replacement->generation = 1;
  }
  replacement->helper_pid = helper_pid;
  replacement->helper_session_id = helper_session_id;
  replacement->helper_creation_time = helper_creation_time;
  replacement->host_pid = host_pid;
  return true;
}
