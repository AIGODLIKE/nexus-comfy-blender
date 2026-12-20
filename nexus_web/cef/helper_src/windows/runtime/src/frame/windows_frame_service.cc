// rand_s requires _CRT_RAND_S before <stdlib.h> is first included.
#define _CRT_RAND_S

#include "frame/windows_frame_service.h"

#include <cstdlib>
#include <sstream>
#include <utility>

namespace {

std::uint64_t RandomNameSalt() {
  // Draw from the OS CSPRNG (rand_s -> RtlGenRandom) so the diagnostic named
  // shared object cannot be guessed from the process id and a counter.
  unsigned int low = 0;
  unsigned int high = 0;
  if (rand_s(&low) != 0) {
    low = 0;
  }
  if (rand_s(&high) != 0) {
    high = 0;
  }
  return (static_cast<std::uint64_t>(high) << 32) | static_cast<std::uint64_t>(low);
}

std::wstring BuildFrameSharedName(std::uint64_t salt, std::uint64_t frame_serial) {
  std::wostringstream stream;
  stream << L"Local\\NexusWebUIRuntimeFrame_" << std::hex << salt << L"_"
         << frame_serial;
  return stream.str();
}

}  // namespace

WindowsFrameService::WindowsFrameService() {
  quarantined_entries_.reserve(kMaxQuarantinedEntries);
}

WindowsFrameService::~WindowsFrameService() {
  Shutdown();
}

void WindowsFrameService::Shutdown() {
  CollectRetiredSurfaceRings();
  for (auto& item : surface_rings_) {
    if (!ReleaseSurfaceRing(&item.second)) {
      AbandonSurfaceRingAtProcessExit(&item.second);
    }
    DiscardSurfaceRingReplacement(&item.second);
    ResetSurfaceFrameChannel(&item.second);
  }
  for (OwnedRingTexture& entry : quarantined_entries_) {
    (void)entry.shared_handle.Release();
    (void)entry.mutex.Detach();
    (void)entry.texture.Detach();
  }
  quarantined_entries_.clear();
  surface_rings_.clear();
  retiring_surface_ids_.clear();
  d3d_context_.Reset();
  d3d_device1_.Reset();
  d3d_device_.Reset();
}

bool WindowsFrameService::ReleaseSurface(const std::string& surface_id) {
  const auto found = surface_rings_.find(surface_id);
  if (found == surface_rings_.end()) {
    return true;
  }
  if (!ReleaseSurfaceRing(&found->second)) {
    retiring_surface_ids_.insert(surface_id);
    return false;
  }
  DiscardSurfaceRingReplacement(&found->second);
  ResetSurfaceFrameChannel(&found->second);
  retiring_surface_ids_.erase(surface_id);
  surface_rings_.erase(found);
  return true;
}

void WindowsFrameService::ReapRetiredSurfaces() {
  CollectRetiredSurfaceRings();
}

bool WindowsFrameService::BindSurfaceFrameChannel(
    const std::string& surface_id,
    NexusWebWindowsFrameSharedMemory* shared_memory,
    HANDLE shared_mapping) {
  const auto found = surface_rings_.find(surface_id);
  if (found == surface_rings_.end() || shared_memory == nullptr ||
      shared_mapping == nullptr ||
      retiring_surface_ids_.find(surface_id) != retiring_surface_ids_.end()) {
    return false;
  }
  SurfaceRing& ring = found->second;
  if (ring.bound_shared_memory != nullptr &&
      ring.bound_shared_memory != shared_memory) {
    return false;
  }
  if (ring.bound_shared_memory == nullptr) {
    HANDLE duplicate = nullptr;
    if (!DuplicateHandle(
            GetCurrentProcess(), shared_mapping, GetCurrentProcess(),
            &duplicate, 0, FALSE, DUPLICATE_SAME_ACCESS)) {
      return false;
    }
    nexus_web_helper::ScopedKernelHandle mapping(duplicate);
    nexus_web_helper::ScopedMappedView view(MapViewOfFile(
        mapping.Get(), FILE_MAP_READ | FILE_MAP_WRITE, 0, 0,
        sizeof(NexusWebWindowsFrameSharedMemory)));
    if (view.Get() == nullptr) {
      return false;
    }
    ring.frame_mapping = std::move(mapping);
    ring.frame_view = std::move(view);
    ring.bound_shared_memory = shared_memory;
    ring.shared_memory = static_cast<NexusWebWindowsFrameSharedMemory*>(
        ring.frame_view.Get());
  }
  return true;
}

void WindowsFrameService::CollectRetiredSurfaceRings() {
  for (auto it = retiring_surface_ids_.begin();
       it != retiring_surface_ids_.end();) {
    const auto found = surface_rings_.find(*it);
    if (found == surface_rings_.end()) {
      it = retiring_surface_ids_.erase(it);
      continue;
    }
    if (!ReleaseSurfaceRing(&found->second)) {
      ++it;
      continue;
    }
    DiscardSurfaceRingReplacement(&found->second);
    ResetSurfaceFrameChannel(&found->second);
    surface_rings_.erase(found);
    it = retiring_surface_ids_.erase(it);
  }
}

void WindowsFrameService::ResetSurfaceFrameChannel(SurfaceRing* ring) {
  if (ring == nullptr) {
    return;
  }
  ring->shared_memory = nullptr;
  ring->bound_shared_memory = nullptr;
  ring->frame_view.Reset();
  ring->frame_mapping.Reset();
}

void WindowsFrameService::AbandonSurfaceRingAtProcessExit(SurfaceRing* ring) {
  if (ring == nullptr) {
    return;
  }
  for (OwnedRingTexture& entry : ring->entries) {
    (void)entry.shared_handle.Release();
    (void)entry.mutex.Detach();
    (void)entry.texture.Detach();
  }
  ring->entries.clear();
  DiscardSurfaceRingReplacement(ring);
}

std::wstring WindowsFrameService::NextFrameSharedName() {
  const std::uint64_t frame_serial = next_shared_name_serial_;
  next_shared_name_serial_ += 1;
  return BuildFrameSharedName(RandomNameSalt(), frame_serial);
}
