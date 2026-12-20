#include "nexus_web_bridge_windows_vk_internal.h"
#include "nexus_web_bridge_windows_vk_context.h"
#include "nexus_web_bridge_windows_vk_external.h"
#include "nexus_web_bridge_windows_vk_owner.h"
#include "nexus_web_bridge_windows_raii.h"
#include "nexus_web_bridge_windows_vk_state.h"

#include <cstdint>
#include <cstring>

namespace {

using nexus_web::windows::UniqueWinHandle;
using nexus_web::windows::BorrowedBlenderVkContext;
using nexus_web::windows::BorrowedBlenderVkContextMatchesSlot;
using nexus_web::windows::DxgiFormatToVkFormat;
using nexus_web::windows::GetBorrowedBlenderVkContext;

struct FrameEnvelope {
  std::uint32_t width = 0;
  std::uint32_t height = 0;
  std::uint64_t frame = 0;
};

struct AuthenticatedFrame {
  std::uint64_t capture_counter = 0;
  std::uint64_t host_pid = 0;
  std::uint64_t texture_generation = 0;
  std::uint64_t token_sequence = 0;
  std::uint32_t ring_slot = 0;
  std::uint32_t dxgi_format = 0;
  VkFormat source_format = VK_FORMAT_UNDEFINED;
  LUID adapter_luid{};
  char surface_id[256]{};
  char source_id[1024]{};
};

struct PreparedFrame {
  FrameEnvelope envelope;
  AuthenticatedFrame authenticated;
  BorrowedBlenderVkContext context;
};

class ImportedImageResources {
 public:
  explicit ImportedImageResources(VkDevice device) noexcept : device_(device) {}

  void DestroyImage(std::uint64_t image) const noexcept {
    vkDestroyImage(
        device_, reinterpret_cast<VkImage>(
                     static_cast<std::uintptr_t>(image)), nullptr);
  }

  void FreeMemory(std::uint64_t memory) const noexcept {
    vkFreeMemory(
        device_, reinterpret_cast<VkDeviceMemory>(
                     static_cast<std::uintptr_t>(memory)), nullptr);
  }

 private:
  VkDevice device_ = VK_NULL_HANDLE;  // borrowed
};

using ImportedImageOwner =
    nexus_web::windows::BasicImportedImageOwner<ImportedImageResources>;

bool SlotIsTerminal(const NexusWindowsCefGpuSlot* slot) {
  return slot == nullptr || slot->source_token_terminal != 0u ||
         slot->vk_device_lost_terminal != 0u ||
         slot->vk_device_lifetime_unknown != 0u ||
         slot->vk_sync_terminal != 0u || slot->retiring != 0u;
}

bool ParseFrameEnvelope(const char* frame_text, FrameEnvelope* envelope) {
  if (frame_text == nullptr || envelope == nullptr) {
    return false;
  }
  envelope->frame = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "frame"));
  return nexus_bridge_parse_u32_auto(
             nexus_bridge_find_value(frame_text, "width"), &envelope->width) &&
         nexus_bridge_parse_u32_auto(
             nexus_bridge_find_value(frame_text, "height"), &envelope->height) &&
         envelope->width != 0u && envelope->height != 0u &&
         envelope->frame != 0u;
}

bool ParseFrameLuid(const char* frame_text, LUID* luid) {
  std::uint32_t low = 0;
  std::uint32_t high = 0;
  if (frame_text == nullptr || luid == nullptr ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "adapter_luid_low"), &low) ||
      !nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "adapter_luid_high"), &high)) {
    return false;
  }
  luid->LowPart = static_cast<DWORD>(low);
  luid->HighPart = static_cast<LONG>(high);
  return true;
}

int ParseAuthenticatedFrame(const char* frame_text,
                            const FrameEnvelope& envelope,
                            AuthenticatedFrame* frame,
                            char* message,
                            std::uint32_t message_size) {
  frame->host_pid = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "host_pid"));
  if (frame->host_pid != static_cast<std::uint64_t>(GetCurrentProcessId())) {
    nexus_bridge_format_message(
        message, message_size,
        "host_pid windows CEF GPU frame host mismatch frame=%llu got=%llu self=%lu",
        static_cast<unsigned long long>(envelope.frame),
        static_cast<unsigned long long>(frame->host_pid),
        static_cast<unsigned long>(GetCurrentProcessId()));
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  nexus_bridge_copy_message(
      frame->surface_id, static_cast<std::uint32_t>(sizeof(frame->surface_id)),
      nexus_bridge_find_value(frame_text, "surface_id"));
  if (!nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "format"), &frame->dxgi_format) ||
      !DxgiFormatToVkFormat(frame->dxgi_format, &frame->source_format)) {
    nexus_bridge_format_message(
        message, message_size,
        "windows CEF GPU import format unsupported dxgi=%u frame=%llu surface=%s",
        frame->dxgi_format, static_cast<unsigned long long>(envelope.frame),
        frame->surface_id);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!ParseFrameLuid(frame_text, &frame->adapter_luid)) {
    nexus_bridge_copy_message(
        message, message_size, "windows CEF GPU adapter LUID missing");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

bool PhysicalDeviceMatchesLuid(VkPhysicalDevice physical_device,
                               const LUID& luid) {
  if (physical_device == VK_NULL_HANDLE || sizeof(LUID) != VK_LUID_SIZE) {
    return false;
  }
  VkPhysicalDeviceIDProperties id_properties{};
  id_properties.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ID_PROPERTIES;
  VkPhysicalDeviceProperties2 properties{};
  properties.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2;
  properties.pNext = &id_properties;
  vkGetPhysicalDeviceProperties2(physical_device, &properties);
  return id_properties.deviceLUIDValid == VK_TRUE &&
         std::memcmp(id_properties.deviceLUID, &luid, VK_LUID_SIZE) == 0;
}

bool ExtentSupported(VkPhysicalDevice physical_device,
                     const FrameEnvelope& frame,
                     char* message,
                     std::uint32_t message_size) {
  VkPhysicalDeviceProperties properties{};
  vkGetPhysicalDeviceProperties(physical_device, &properties);
  std::uint32_t limit = properties.limits.maxImageDimension2D;
  if (limit == 0u) {
    limit = 16384u;
  }
  if (frame.width <= limit && frame.height <= limit) {
    return true;
  }
  nexus_bridge_format_message(
      message, message_size,
      "windows CEF GPU frame dimensions exceed Vulkan limit size=%ux%u limit=%u",
      frame.width, frame.height, limit);
  return false;
}

int ParseFrameSourceIdentity(const char* frame_text,
                             const FrameEnvelope& envelope,
                             AuthenticatedFrame* frame,
                             char* message,
                             std::uint32_t message_size) {
  frame->texture_generation = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "texture_generation"));
  if (!nexus_bridge_parse_u32_auto(
          nexus_bridge_find_value(frame_text, "ring_slot"), &frame->ring_slot) ||
      frame->ring_slot >= NEXUS_WEB_BRIDGE_WINDOWS_FRAME_RING_MAX ||
      frame->texture_generation == 0u) {
    nexus_bridge_format_message(
        message, message_size,
        "windows CEF GPU import ring descriptor invalid gen=%llu slot=%u frame=%llu",
        static_cast<unsigned long long>(frame->texture_generation),
        frame->ring_slot, static_cast<unsigned long long>(envelope.frame));
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  frame->token_sequence = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "token_sequence"));
  if (frame->token_sequence == 0u) {
    nexus_bridge_copy_message(
        message, message_size, "windows CEF GPU source token missing");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  frame->capture_counter = nexus_bridge_parse_u64(
      nexus_bridge_find_value(frame_text, "capture_counter"));
  nexus_bridge_format_message(
      frame->source_id, static_cast<std::uint32_t>(sizeof(frame->source_id)),
      "surface=%s gen=%llu ring=%u token=%llu frame=%llu capture=%llu size=%ux%u dxgi=%u vk=%d luid=%08x:%08x",
      frame->surface_id,
      static_cast<unsigned long long>(frame->texture_generation),
      frame->ring_slot,
      static_cast<unsigned long long>(frame->token_sequence),
      static_cast<unsigned long long>(envelope.frame),
      static_cast<unsigned long long>(frame->capture_counter),
      envelope.width, envelope.height, frame->dxgi_format,
      static_cast<int>(frame->source_format),
      static_cast<unsigned int>(frame->adapter_luid.HighPart),
      static_cast<unsigned int>(frame->adapter_luid.LowPart));
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

bool NeedsCandidateTexture(const NexusWindowsCefGpuSlot* slot,
                           const FrameEnvelope& frame,
                           const AuthenticatedFrame& authenticated) {
  return slot->texture == nullptr ||
         slot->texture_generation != authenticated.texture_generation ||
         slot->width != frame.width || slot->height != frame.height;
}

int PrepareFrameState(NexusWindowsCefGpuSlot* slot,
                      const FrameEnvelope& frame,
                      const AuthenticatedFrame& authenticated,
                      const BorrowedBlenderVkContext& context,
                      bool* out_already_current,
                      char* message,
                      std::uint32_t message_size) {
  *out_already_current = false;
  if (slot->source_token_terminal != 0u) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU source token terminal; surface rebuild required");
    return NEXUS_WEB_WINDOWS_IMPORT_STATUS_SOURCE_TOKEN_TERMINAL;
  }
  if (slot->vk_device_lost_terminal != 0u ||
      slot->vk_device_lifetime_unknown != 0u ||
      slot->vk_sync_terminal != 0u) {
    nexus_bridge_format_message(
        message, message_size,
        "vulkan_terminal windows CEF GPU slot unavailable result=%d lost=%u lifetime_unknown=%u sync_terminal=%u",
        slot->vk_last_result, slot->vk_device_lost_terminal,
        slot->vk_device_lifetime_unknown, slot->vk_sync_terminal);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  const bool context_changed =
      slot->vk_device != 0u &&
      !BorrowedBlenderVkContextMatchesSlot(context, slot);
  int frame_order_status = NEXUS_WEB_BRIDGE_STATUS_ERROR;
  if (!nexus_bridge_validate_vk_frame_order(
          slot,
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              context.device)),
          context_changed ? 1 : 0,
          frame.frame, authenticated.source_id, authenticated.surface_id,
          message, message_size, &frame_order_status)) {
    *out_already_current =
        frame_order_status == NEXUS_WEB_BRIDGE_STATUS_OK;
    return frame_order_status;
  }
  if (!nexus_bridge_vk_prepare_device_transition(
          slot,
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              context.physical_device)),
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              context.device)),
          context.queue_family,
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              context.queue)),
          context.queue_mutex, context.backend_identity, message, message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  /* Check prior copies before claiming a source or replacing resources.
     Import and allocation below do not submit another copy before replacement. */
  if (slot->imported_generation != authenticated.texture_generation ||
      NeedsCandidateTexture(slot, frame, authenticated)) {
    const int wait_status = nexus_bridge_wait_windows_cef_gpu_slot_vk_copy(slot);
    if (wait_status != NEXUS_BRIDGE_VK_RESULT_READY) {
      nexus_bridge_copy_message(
          message, message_size, "windows CEF GPU resources waiting for prior copy");
      return wait_status == NEXUS_BRIDGE_VK_RESULT_PENDING
                 ? NEXUS_WEB_WINDOWS_IMPORT_STATUS_GPU_COPY_PENDING
                 : NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
  }
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

bool HasReusableRingEntry(const NexusWindowsCefGpuSlot* slot,
                          const AuthenticatedFrame& authenticated,
                          const BorrowedBlenderVkContext& context) {
  if (!BorrowedBlenderVkContextMatchesSlot(context, slot) ||
      slot->imported_generation != authenticated.texture_generation) {
    return false;
  }
  const NexusWindowsRingImport& entry = slot->ring[authenticated.ring_slot];
  return entry.image != 0u && entry.memory != 0u &&
         entry.source_handle != 0u;
}

int ValidateExternalCapabilityIfNeeded(
    const NexusWindowsCefGpuSlot* slot,
    const FrameEnvelope& frame,
    const AuthenticatedFrame& authenticated,
    const BorrowedBlenderVkContext& context,
    char* message,
    std::uint32_t message_size) {
  if (HasReusableRingEntry(slot, authenticated, context)) {
    return NEXUS_WEB_BRIDGE_STATUS_OK;
  }
  return nexus_bridge_vk_validate_external_image_support(
             static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
                 context.physical_device)),
             static_cast<int>(authenticated.source_format), frame.width,
             frame.height, message, message_size)
             ? NEXUS_WEB_BRIDGE_STATUS_OK
             : NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
}

int ImportRingEntry(NexusWindowsCefGpuSlot* slot,
                    const char* frame_text,
                    const FrameEnvelope& frame,
                    const AuthenticatedFrame& authenticated,
                    const BorrowedBlenderVkContext& context,
                    NexusWindowsRingImport** out_entry,
                    bool* out_reused,
                    char* message,
                    std::uint32_t message_size) {
  const bool generation_changed =
      slot->imported_generation != authenticated.texture_generation;
  NexusWindowsRingImport* entry = generation_changed
      ? nullptr
      : &slot->ring[authenticated.ring_slot];
  if (entry != nullptr && entry->image != 0u && entry->memory != 0u &&
      entry->source_handle != 0u) {
    *out_entry = entry;
    *out_reused = true;
    return NEXUS_WEB_BRIDGE_STATUS_OK;
  }

  HANDLE import_handle = nullptr;
  const int source_status = nexus_bridge_open_pending_frame_import_handle(
      slot, frame_text, authenticated.texture_generation,
      authenticated.ring_slot, nullptr, &import_handle,
      message, message_size);
  if (source_status != NEXUS_WEB_BRIDGE_STATUS_OK) {
    return source_status;
  }
  UniqueWinHandle import_owner(import_handle);
  ImportedImageOwner candidate{ImportedImageResources(context.device)};
  int32_t import_result = (int32_t)VK_ERROR_INITIALIZATION_FAILED;
  if (!nexus_bridge_vk_import_external_image(
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              context.physical_device)),
          static_cast<std::uint64_t>(reinterpret_cast<std::uintptr_t>(
              context.device)),
          static_cast<int>(authenticated.source_format), frame.width,
          frame.height, import_owner.Release(), candidate.Out(), message,
          message_size, &import_result)) {
    nexus_bridge_record_vk_result(slot, import_result);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  candidate.SetSourceHandle(nexus_bridge_take_pending_frame_source_handle(
      slot, frame_text, authenticated.texture_generation,
      authenticated.ring_slot));
  if (!candidate.Complete()) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU pending source ownership changed before commit");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (generation_changed &&
      !nexus_bridge_release_windows_cef_gpu_slot_ring(slot)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU generation blocked by unresolved copy");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  NexusBridgeVkCommitState commit_state{};
  commit_state.device_identity_matches =
      BorrowedBlenderVkContextMatchesSlot(context, slot) ? 1u : 0u;
  commit_state.resources_ready = candidate.Complete() ? 1u : 0u;
  commit_state.terminal = SlotIsTerminal(slot) ? 1u : 0u;
  if (!nexus_bridge_vk_ring_commit_allowed(&commit_state)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU ring commit blocked by device or terminal state");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  entry = &slot->ring[authenticated.ring_slot];
  *entry = candidate.Release();
  slot->imported_generation = authenticated.texture_generation;
  *out_entry = entry;
  *out_reused = false;
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

struct CandidateCopyContext {
  NexusBridgeVkCopyRequest request{};
  std::int32_t result = static_cast<std::int32_t>(
      VK_ERROR_INITIALIZATION_FAILED);
  int status = NEXUS_BRIDGE_VK_RESULT_ERROR;
  bool attempted = false;
};

int CopyToCandidate(void* raw_context,
                    std::uint64_t target_image,
                    int target_format) {
  auto* context = static_cast<CandidateCopyContext*>(raw_context);
  if (context == nullptr || target_image == 0u) {
    return 0;
  }
  context->request.target_image = target_image;
  context->request.target_format = target_format;
  context->request.target_old_layout = VK_IMAGE_LAYOUT_UNDEFINED;
  context->attempted = true;
  context->status = nexus_bridge_vk_copy_imported_image_to_texture(
      &context->request, &context->result);
  return context->status == NEXUS_BRIDGE_VK_RESULT_READY;
}

NexusBridgeVkCopyRequest BuildCopyRequest(
    NexusWindowsCefGpuSlot* slot,
    const FrameEnvelope& frame,
    const AuthenticatedFrame& authenticated,
    const BorrowedBlenderVkContext& context,
    const NexusWindowsRingImport& entry) {
  NexusBridgeVkCopyRequest request{};
  request.physical_device = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(context.physical_device));
  request.device = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(context.device));
  request.slot = slot;
  request.queue_family = context.queue_family;
  request.queue = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(context.queue));
  request.queue_mutex = context.queue_mutex;
  request.source_memory = entry.memory;
  request.source_image = entry.image;
  request.source_format = static_cast<int>(authenticated.source_format);
  request.width = frame.width;
  request.height = frame.height;
  return request;
}

int CopyFrameToTexture(const NexusBlenderGpuSymbols* symbols,
                       const NexusBlenderGpuOffsets* offsets,
                       const NexusBlenderGpuConstants* constants,
                       NexusWindowsCefGpuSlot* slot,
                       const FrameEnvelope& frame,
                       const AuthenticatedFrame& authenticated,
                       const BorrowedBlenderVkContext& context,
                       const NexusWindowsRingImport& entry,
                       char* message,
                       std::uint32_t message_size) {
  CandidateCopyContext copy_context;
  copy_context.request = BuildCopyRequest(
      slot, frame, authenticated, context, entry);
  if (NeedsCandidateTexture(slot, frame, authenticated)) {
    if (!nexus_bridge_vk_build_and_commit_candidate_texture(
            symbols, offsets, constants, slot,
            authenticated.texture_generation, frame.width, frame.height,
            CopyToCandidate, &copy_context, message, message_size)) {
      if (copy_context.attempted &&
          copy_context.status != NEXUS_BRIDGE_VK_RESULT_READY) {
        nexus_bridge_format_message(
            message, message_size,
            "vulkan_sync windows CEF GPU copy into candidate texture failed result=%d source_vk=%d target_vk=%d size=%ux%u path=%s",
            copy_context.result, static_cast<int>(authenticated.source_format),
            static_cast<int>(VK_FORMAT_R8G8B8A8_UNORM), frame.width,
            frame.height, "helper_source_token");
      }
      return copy_context.status == NEXUS_BRIDGE_VK_RESULT_PENDING
                 ? NEXUS_WEB_WINDOWS_IMPORT_STATUS_GPU_COPY_PENDING
                 : NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
    }
    return NEXUS_WEB_BRIDGE_STATUS_OK;
  }

  void* target_image_pointer = nullptr;
  std::memcpy(&target_image_pointer,
              static_cast<const std::uint8_t*>(slot->texture) +
                  offsets->vk_texture_image,
              sizeof(target_image_pointer));
  if (target_image_pointer == nullptr) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows Blender Vulkan texture image unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  const std::uint32_t blender_format = *(
      static_cast<const std::uint8_t*>(slot->texture) +
      offsets->vk_texture_device_format);
  if (static_cast<int>(blender_format) !=
      constants->texture_format_unorm_8_8_8_8) {
    nexus_bridge_format_message(
        message, message_size,
        "windows Blender Vulkan texture format unsupported blender_format=%u const_rgba8=%d source_vk=%d dxgi=%u",
        blender_format, constants->texture_format_unorm_8_8_8_8,
        static_cast<int>(authenticated.source_format),
        authenticated.dxgi_format);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  copy_context.request.target_image = static_cast<std::uint64_t>(
      reinterpret_cast<std::uintptr_t>(target_image_pointer));
  copy_context.request.target_format = VK_FORMAT_R8G8B8A8_UNORM;
  copy_context.request.target_old_layout = VK_IMAGE_LAYOUT_GENERAL;
  int32_t copy_result = (int32_t)VK_ERROR_INITIALIZATION_FAILED;
  const int copy_status = nexus_bridge_vk_copy_imported_image_to_texture(
      &copy_context.request, &copy_result);
  if (copy_status != NEXUS_BRIDGE_VK_RESULT_READY) {
    nexus_bridge_format_message(
        message, message_size,
        "vulkan_sync windows CEF GPU copy into Blender texture failed result=%d source_vk=%d target_vk=%d size=%ux%u path=%s",
        copy_result,
        static_cast<int>(authenticated.source_format),
        static_cast<int>(VK_FORMAT_R8G8B8A8_UNORM), frame.width,
        frame.height, "helper_source_token");
    return copy_status == NEXUS_BRIDGE_VK_RESULT_PENDING
               ? NEXUS_WEB_WINDOWS_IMPORT_STATUS_GPU_COPY_PENDING
               : NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

int PrepareAuthenticatedFrame(const NexusBlenderGpuSymbols* symbols,
                              const NexusBlenderGpuOffsets* offsets,
                              const NexusBlenderGpuConstants* constants,
                              NexusWindowsCefGpuSlot* slot,
                              const char* frame_text,
                              PreparedFrame* prepared,
                              char* message,
                              std::uint32_t message_size) {
  if (symbols == nullptr || offsets == nullptr || constants == nullptr ||
      slot == nullptr || frame_text == nullptr || prepared == nullptr) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU import dependencies unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!ParseFrameEnvelope(frame_text, &prepared->envelope)) {
    nexus_bridge_copy_message(
        message, message_size, "windows CEF GPU import frame metadata invalid");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  /* Only side-effect-free envelope parsing precedes authentication. Every
     identity, handle, device, token and resource check below trusts signed data. */
  if (!nexus_bridge_verify_frame_mac(slot, frame_text)) {
    nexus_bridge_format_message(
        message, message_size,
        "frame_mac windows CEF GPU frame authentication failed frame=%llu",
        static_cast<unsigned long long>(prepared->envelope.frame));
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  int status = ParseAuthenticatedFrame(
      frame_text, prepared->envelope, &prepared->authenticated, message,
      message_size);
  if (status != NEXUS_WEB_BRIDGE_STATUS_OK) {
    return status;
  }
  if (symbols->texture_create_2d == nullptr) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows Blender texture create symbol unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!GetBorrowedBlenderVkContext(symbols, offsets, &prepared->context)) {
    nexus_bridge_copy_message(
        message, message_size, "windows Blender Vulkan handles unavailable");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!PhysicalDeviceMatchesLuid(
          prepared->context.physical_device,
          prepared->authenticated.adapter_luid)) {
    nexus_bridge_format_message(
        message, message_size,
        "windows CEF GPU adapter LUID mismatch cef=%08x:%08x frame=%llu surface=%s",
        static_cast<unsigned int>(prepared->authenticated.adapter_luid.HighPart),
        static_cast<unsigned int>(prepared->authenticated.adapter_luid.LowPart),
        static_cast<unsigned long long>(prepared->envelope.frame),
        prepared->authenticated.surface_id);
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  if (!ExtentSupported(
          prepared->context.physical_device, prepared->envelope, message,
          message_size)) {
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  status = ParseFrameSourceIdentity(
      frame_text, prepared->envelope, &prepared->authenticated, message,
      message_size);
  return status;
}

int CommitFrame(NexusWindowsCefGpuSlot* slot,
                const FrameEnvelope& envelope,
                const AuthenticatedFrame& authenticated,
                const BorrowedBlenderVkContext& context,
                const NexusWindowsRingImport& entry,
                bool reused,
                char* message,
                std::uint32_t message_size) {
  NexusBridgeVkCommitState commit_state{};
  commit_state.device_identity_matches =
      BorrowedBlenderVkContextMatchesSlot(context, slot) ? 1u : 0u;
  commit_state.resources_ready =
      entry.source_handle != 0u && entry.image != 0u && entry.memory != 0u &&
              slot->imported_generation == authenticated.texture_generation
          ? 1u
          : 0u;
  commit_state.copy_succeeded = 1u;
  commit_state.target_texture_ready =
      slot->texture != nullptr &&
              slot->texture_generation == authenticated.texture_generation
          ? 1u
          : 0u;
  commit_state.terminal = SlotIsTerminal(slot) ? 1u : 0u;
  if (!nexus_bridge_vk_frame_commit_allowed(&commit_state)) {
    nexus_bridge_copy_message(
        message, message_size,
        "windows CEF GPU frame commit evidence incomplete");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
  slot->width = envelope.width;
  slot->height = envelope.height;
  slot->frame = envelope.frame;
  nexus_bridge_copy_message(
      slot->source_id, static_cast<std::uint32_t>(sizeof(slot->source_id)),
      authenticated.source_id);
  nexus_bridge_format_message(
      message, message_size,
      "windows CEF frame %s through Vulkan GPU path surface=%s gen=%llu ring=%u frame=%llu size=%ux%u path=%s",
      reused ? "reused" : "imported", authenticated.surface_id,
      static_cast<unsigned long long>(authenticated.texture_generation),
      authenticated.ring_slot,
      static_cast<unsigned long long>(envelope.frame), envelope.width,
      envelope.height, "helper_source_token");
  return NEXUS_WEB_BRIDGE_STATUS_OK;
}

int ImportFrame(const NexusBlenderGpuSymbols* symbols,
                const NexusBlenderGpuOffsets* offsets,
                const NexusBlenderGpuConstants* constants,
                NexusWindowsCefGpuSlot* slot,
                const char* frame_text,
                char* message,
                std::uint32_t message_size) {
  PreparedFrame prepared;
  int status = PrepareAuthenticatedFrame(
      symbols, offsets, constants, slot, frame_text, &prepared, message,
      message_size);
  if (status != NEXUS_WEB_BRIDGE_STATUS_OK) return status;
  status = ValidateExternalCapabilityIfNeeded(
      slot, prepared.envelope, prepared.authenticated, prepared.context,
      message, message_size);
  if (status != NEXUS_WEB_BRIDGE_STATUS_OK) return status;
  bool already_current = false;
  status = PrepareFrameState(
      slot, prepared.envelope, prepared.authenticated, prepared.context,
      &already_current, message, message_size);
  if (status != NEXUS_WEB_BRIDGE_STATUS_OK) return status;
  if (already_current) return NEXUS_WEB_BRIDGE_STATUS_OK;
  NexusWindowsRingImport* entry = nullptr;
  bool reused = false;
  status = ImportRingEntry(
      slot, frame_text, prepared.envelope, prepared.authenticated,
      prepared.context, &entry, &reused, message, message_size);
  if (status != NEXUS_WEB_BRIDGE_STATUS_OK) return status;
  status = CopyFrameToTexture(
      symbols, offsets, constants, slot, prepared.envelope,
      prepared.authenticated, prepared.context, *entry, message, message_size);
  if (status != NEXUS_WEB_BRIDGE_STATUS_OK) return status;
  return CommitFrame(
      slot, prepared.envelope, prepared.authenticated, prepared.context,
      *entry, reused, message, message_size);
}

}  // namespace

extern "C" int nexus_bridge_import_d3d11_frame_to_vk_texture(
    const NexusBlenderGpuSymbols* symbols,
    const NexusBlenderGpuOffsets* offsets,
    const NexusBlenderGpuConstants* constants,
    NexusWindowsCefGpuSlot* slot,
    const char* frame_text,
    char* message,
    std::uint32_t message_size) {
  try {
    return ImportFrame(
        symbols, offsets, constants, slot, frame_text, message, message_size);
  } catch (...) {
    nexus_bridge_copy_message(
        message, message_size, "windows CEF GPU import transaction failed");
    return NEXUS_WEB_BRIDGE_STATUS_UNSUPPORTED;
  }
}
