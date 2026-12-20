#include "nexus_web_bridge_windows_vk_context.h"
#include "nexus_web_bridge_windows_vk_state.h"

#include <cstdint>
#include <cstring>

namespace nexus_web::windows {

bool GetBorrowedBlenderVkContext(const NexusBlenderGpuSymbols* symbols,
                                 const NexusBlenderGpuOffsets* offsets,
                                 BorrowedBlenderVkContext* context) {
  if (symbols == nullptr || offsets == nullptr || context == nullptr ||
      symbols->gpu_backend_get == nullptr) {
    return false;
  }
  auto* backend = static_cast<std::uint8_t*>(symbols->gpu_backend_get());
  if (backend == nullptr) {
    return false;
  }
  context->backend_identity = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(backend));
  std::uint8_t* vk_device_object = backend + offsets->vk_backend_device;
  std::memcpy(&context->physical_device,
              vk_device_object + offsets->vk_device_physical_device,
              sizeof(context->physical_device));
  std::memcpy(&context->device,
              vk_device_object + offsets->vk_device_device,
              sizeof(context->device));
  std::memcpy(&context->queue_family,
              vk_device_object + offsets->vk_device_queue_family,
              sizeof(context->queue_family));
  std::memcpy(&context->queue,
              vk_device_object + offsets->vk_device_queue,
              sizeof(context->queue));
  void* queue_mutex = nullptr;
  std::memcpy(&queue_mutex,
              vk_device_object + offsets->vk_device_queue_mutex,
              sizeof(queue_mutex));
  context->queue_mutex = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(queue_mutex));
  return context->physical_device != VK_NULL_HANDLE &&
         context->device != VK_NULL_HANDLE && context->queue != VK_NULL_HANDLE &&
         context->queue_mutex != 0u && context->backend_identity != 0u;
}

bool BorrowedBlenderVkContextMatchesSlot(
    const BorrowedBlenderVkContext& context,
    const NexusWindowsCefGpuSlot* slot) {
  return slot != nullptr && slot->vk_device != 0u &&
         slot->vk_physical_device == static_cast<std::uint64_t>(
             reinterpret_cast<std::uintptr_t>(context.physical_device)) &&
         slot->vk_device == static_cast<std::uint64_t>(
             reinterpret_cast<std::uintptr_t>(context.device)) &&
         slot->vk_context_queue_family == context.queue_family &&
         slot->vk_context_queue == static_cast<std::uint64_t>(
             reinterpret_cast<std::uintptr_t>(context.queue)) &&
         slot->vk_context_queue_mutex == context.queue_mutex &&
         slot->vk_backend_identity == context.backend_identity;
}

}  // namespace nexus_web::windows

namespace {

bool CanDrawCommittedTexture(const NexusBlenderGpuSymbols* symbols,
                             const NexusBlenderGpuOffsets* offsets,
                             const NexusWindowsCefGpuSlot* slot) {
  if (slot == nullptr || slot->texture == nullptr) {
    return false;
  }
  nexus_web::windows::BorrowedBlenderVkContext context;
  if (!nexus_web::windows::GetBorrowedBlenderVkContext(
          symbols, offsets, &context)) {
    return false;
  }
  NexusBridgeVkDrawableState state{};
  state.current_physical_device = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(context.physical_device));
  state.drawable_physical_device = slot->vk_physical_device;
  state.current_device = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(context.device));
  state.drawable_device = slot->vk_device;
  state.current_queue = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(context.queue));
  state.drawable_queue = slot->vk_context_queue;
  state.current_queue_mutex = context.queue_mutex;
  state.drawable_queue_mutex = slot->vk_context_queue_mutex;
  state.current_backend_identity = context.backend_identity;
  state.drawable_backend_identity = slot->vk_backend_identity;
  state.current_queue_family = context.queue_family;
  state.drawable_queue_family = slot->vk_context_queue_family;
  state.texture_generation = slot->texture_generation;
  state.imported_generation = slot->imported_generation;
  state.frame = slot->frame;
  state.width = slot->width;
  state.height = slot->height;
  state.retiring = slot->retiring;
  state.source_token_terminal = slot->source_token_terminal;
  state.device_lost_terminal = slot->vk_device_lost_terminal;
  state.device_lifetime_unknown = slot->vk_device_lifetime_unknown;
  state.sync_terminal = slot->vk_sync_terminal;
  state.has_texture = slot->texture != nullptr ? 1u : 0u;
  state.has_source_id = slot->source_id[0] != '\0' ? 1u : 0u;
  return nexus_bridge_vk_drawable_state_allows(&state) != 0;
}

}  // namespace

extern "C" int nexus_bridge_vk_can_draw_committed_texture(
    const NexusBlenderGpuSymbols* symbols,
    const NexusBlenderGpuOffsets* offsets,
    const NexusWindowsCefGpuSlot* slot) {
  try {
    return CanDrawCommittedTexture(symbols, offsets, slot) ? 1 : 0;
  } catch (...) {
    return 0;
  }
}
