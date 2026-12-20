#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>

#include "../common/nexus_web_present_rect.h"
#include "../../include/nexus_web_bridge.h"
#include "../../include/nexus_web_bridge_contract.h"
#include "nexus_web_bridge_macos_gpu.h"
#include "nexus_web_frame_broker_runtime.h"
#include "nexus_web_latest_mach_frame.h"
#include "nexus_web_macos_resource.h"

#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <utility>

/*
 * Nexus UI Web native bridge, macOS Route A.
 *
 * This file is intentionally narrow: it receives IOSurface handles from a CEF
 * helper process, imports the surface as a Metal texture, wraps that texture in
 * Blender's internal GPU texture type, and draws a textured quad inside a
 * Blender draw callback. It must not decide UI policy, focus, permissions,
 * logging verbosity, helper restart strategy, or frame scheduling.
 *
 * The public entry points are plain C functions so Python can load the dylib
 * with ctypes without understanding C++ or Objective-C++ objects. Internally we
 * use Objective-C++ because Route A touches IOSurface, Metal, Mach ports and
 * Blender's C++ GPU backend in the same translation unit.
 *
 * Important invariant:
 *   Drawing must only be called while Blender owns a valid GPU context. The
 *   Python WebRuntime is responsible for calling slot_draw from a draw handler.
 */

struct NexusRouteACEFProbeResult {
  uint32_t status;
  uint32_t receive_status;
  uint32_t import_status;
  uint32_t draw_status;
  uint32_t native_surface_id;
  uint32_t surface_width;
  uint32_t surface_height;
  uint32_t bytes_per_row;
  uint32_t pixel_format;
  uint32_t fresh_frame;
  uint32_t frame_sequence;
  uint32_t paint_count;
  uint32_t queue_depth_at_start;
  uint32_t received_frame_count;
  uint64_t context_ptr;
  uint64_t framebuffer_ptr;
  uint64_t texture_ptr;
  uint64_t metal_texture_ptr;
  int32_t viewport[4];
  int32_t old_scissor[4];
  int32_t draw_rect[4];
  int32_t texture_size[2];
  char message[256];
};

namespace {

BlenderGpuSymbols& g_symbols = NexusWebBlenderGpuSymbols();
void* g_image_shader = nullptr;
uint32_t g_pos_attr = UINT32_MAX;
uint32_t g_tex_coord_attr = UINT32_MAX;
void* g_bootstrap_texture = nullptr;
id<MTLTexture> g_bootstrap_metal_texture = nil;
bool g_global_gpu_release_pending = false;

constexpr uint32_t kMaxRouteASlots = 8;
// Blender does not expose blender::gpu::MTLTexture's concrete size here.
// Keep 16 KiB as the accepted object bound; anything past it is treated as
// private layout drift and rejected before the texture is published.
constexpr size_t kWrappedTextureCapacity = 16 * 1024;
// Allocate a much larger self-owned block so a future overrun is likely to hit
// our sentinel region instead of unrelated heap memory.
constexpr size_t kWrappedTextureGuardSize = 48 * 1024;
constexpr size_t kWrappedTextureStorageSize =
    kWrappedTextureCapacity + kWrappedTextureGuardSize;
constexpr unsigned char kWrappedTextureGuardByte = 0xDE;
constexpr int kTextureFormatUNorm8888 = 12;
constexpr int kGpuTexture2D = 1 << 1;
constexpr int kGpuTextureUsageShaderRead = 1 << 0;
constexpr uint32_t kUpstreamPayloadOffset = 128;
constexpr uint32_t kUpstreamMaxSurfaceIdBytes = 64;
constexpr uint32_t kUpstreamMaxKindBytes = 32;
constexpr uint8_t kUpstreamStateReady = 2;
constexpr uint8_t kUpstreamStateConsumed = 3;
constexpr uint8_t kUpstreamChannelWebUI = 1;
constexpr uint8_t kUpstreamChannelBridge = 2;
constexpr uint32_t kUpstreamStateOffset = 0;
constexpr uint32_t kUpstreamChannelOffset = 1;
constexpr uint32_t kUpstreamKindLenOffset = 2;
constexpr uint32_t kUpstreamSurfaceLenOffset = 3;
constexpr uint32_t kUpstreamSequenceOffset = 8;
constexpr uint32_t kUpstreamPayloadLenOffset = 16;
constexpr uint32_t kUpstreamSurfaceOffset = 24;
constexpr uint32_t kUpstreamKindOffset = 88;

struct IOSurfaceMetadata {
  int width = 0;
  int height = 0;
  uint32_t surface_id = 0;
  uint32_t bytes_per_row = 0;
  uint32_t pixel_format = 0;
  MTLPixelFormat metal_format = MTLPixelFormatInvalid;
};

struct ActiveDrawTarget {
  void* context = nullptr;
  void* framebuffer = nullptr;
};

// One slot represents one Web drawing channel. It owns one Mach receive
// port and the current imported texture. WebRuntime decides how many slots are
// allowed; the bridge only enforces this hard upper bound.
struct RouteASlot {
  nexus_web::macos::MachReceiveRight receive_port;
  nexus_web::macos::FrameBrokerSlotState broker;
  id<MTLTexture> external_metal_texture = nil;
  nexus_web::macos::UniqueCFRef<IOSurfaceRef> external_iosurface;
  void* wrapped_texture_storage = nullptr;
  void* wrapped_texture = nullptr;
  NexusPresentRect presentation = {};
  int32_t texture_width = 0;
  int32_t texture_height = 0;
  uint32_t texture_surface_id = 0;
  uint32_t texture_bytes_per_row = 0;
  uint32_t texture_pixel_format = 0;
  uint32_t frame_sequence = 0;
  uint32_t paint_count = 0;
  bool texture_release_pending = false;
};

RouteASlot g_route_a_slots[kMaxRouteASlots];
nexus_web::macos::FrameBrokerRuntime g_broker_runtime;

uint32_t LoadUpstream32(const uint8_t* slot, uint32_t offset) {
  uint32_t value = 0;
  memcpy(&value, slot + offset, sizeof(value));
  return value;
}

uint64_t LoadUpstream64(const uint8_t* slot, uint32_t offset) {
  uint64_t value = 0;
  memcpy(&value, slot + offset, sizeof(value));
  return value;
}

uint8_t LoadUpstreamStateAcquire(const uint8_t* slot) {
  return __atomic_load_n(slot + kUpstreamStateOffset, __ATOMIC_ACQUIRE);
}

void StoreUpstreamStateRelease(uint8_t* slot, uint8_t state) {
  __atomic_store_n(slot + kUpstreamStateOffset, state, __ATOMIC_RELEASE);
}

int CopyReadyUpstreamSlotAndConsume(void* raw_slot,
                                    uint64_t expected_sequence,
                                    uint32_t payload_capacity,
                                    uint8_t* logical_channel_out,
                                    char* surface_out,
                                    uint32_t surface_capacity,
                                    uint32_t* surface_len_out,
                                    char* kind_out,
                                    uint32_t kind_capacity,
                                    uint32_t* kind_len_out,
                                    uint8_t* payload_out,
                                    uint32_t payload_out_capacity,
                                    uint32_t* payload_len_out) {
  if (!raw_slot || !logical_channel_out || !surface_out || !surface_len_out ||
      !kind_out || !kind_len_out || !payload_out || !payload_len_out ||
      surface_capacity < kUpstreamMaxSurfaceIdBytes ||
      kind_capacity < kUpstreamMaxKindBytes ||
      payload_out_capacity < payload_capacity) {
    return -1;
  }
  uint8_t* slot = static_cast<uint8_t*>(raw_slot);
  if (LoadUpstreamStateAcquire(slot) != kUpstreamStateReady) {
    return 0;
  }
  const uint64_t sequence = LoadUpstream64(slot, kUpstreamSequenceOffset);
  if (sequence != expected_sequence) {
    return 0;
  }
  const uint8_t logical_channel = slot[kUpstreamChannelOffset];
  const uint8_t kind_len = slot[kUpstreamKindLenOffset];
  const uint8_t surface_len = slot[kUpstreamSurfaceLenOffset];
  const uint32_t payload_len = LoadUpstream32(slot, kUpstreamPayloadLenOffset);
  if ((logical_channel != kUpstreamChannelWebUI &&
       logical_channel != kUpstreamChannelBridge) ||
      surface_len == 0 || surface_len > kUpstreamMaxSurfaceIdBytes ||
      kind_len == 0 || kind_len > kUpstreamMaxKindBytes ||
      payload_len == 0 || payload_len > payload_capacity) {
    StoreUpstreamStateRelease(slot, kUpstreamStateConsumed);
    return -1;
  }
  memcpy(surface_out, slot + kUpstreamSurfaceOffset, surface_len);
  memcpy(kind_out, slot + kUpstreamKindOffset, kind_len);
  memcpy(payload_out, slot + kUpstreamPayloadOffset, payload_len);
  const uint64_t sequence_after = LoadUpstream64(slot, kUpstreamSequenceOffset);
  if (sequence_after != expected_sequence ||
      LoadUpstreamStateAcquire(slot) != kUpstreamStateReady) {
    StoreUpstreamStateRelease(slot, kUpstreamStateConsumed);
    return -1;
  }
  *logical_channel_out = logical_channel;
  *surface_len_out = surface_len;
  *kind_len_out = kind_len;
  *payload_len_out = payload_len;
  StoreUpstreamStateRelease(slot, kUpstreamStateConsumed);
  return 1;
}

void SetMessage(RouteADiagnostic* result, const char* message) {
  if (!result) {
    return;
  }
  snprintf(result->message, sizeof(result->message), "%s", message ? message : "");
}

void SetCEFMessage(NexusRouteACEFProbeResult* result, const char* message) {
  if (!result) {
    return;
  }
  snprintf(result->message, sizeof(result->message), "%s", message ? message : "");
}

void WriteMessage(char* message, uint32_t message_size, const char* value) {
  if (!message || message_size == 0) {
    return;
  }
  snprintf(message, message_size, "%s", value ? value : "");
}

uint32_t AddFloatAttr(void* format, const char* name, uint32_t component_len) {
  const BlenderStringRef attr_name = {name, static_cast<int64_t>(strlen(name))};
  constexpr int GPU_COMP_F32 = 6;
  constexpr int GPU_FETCH_FLOAT = 0;
  return g_symbols.vertformat_attr_add_legacy(
      format, attr_name, GPU_COMP_F32, component_len, GPU_FETCH_FLOAT);
}

bool EnsureImageResources(RouteADiagnostic* result) {
  void* candidate_shader = g_image_shader;
  const bool created_shader = candidate_shader == nullptr;
  if (created_shader) {
    candidate_shader =
        g_symbols.shader_create_from_info_name("gpu_shader_3D_image");
    if (!candidate_shader) {
      SetMessage(result, "image_shader_create_failed");
      return false;
    }
  }

  // Blender's immediate vertex format is draw-scoped. immEnd consumes and
  // resets it, so attribute ids must be rebuilt for every textured quad even
  // though the shader itself is retained across draws.
  void* format = g_symbols.imm_vertex_format();
  if (!format) {
    if (created_shader) {
      g_symbols.shader_free(candidate_shader);
    }
    SetMessage(result, "imm_vertex_format_failed");
    return false;
  }

  const uint32_t candidate_pos_attr = AddFloatAttr(format, "pos", 3);
  if (candidate_pos_attr == UINT32_MAX) {
    if (created_shader) {
      g_symbols.shader_free(candidate_shader);
    }
    SetMessage(result, "pos_attr_failed");
    return false;
  }

  const uint32_t candidate_tex_coord_attr = AddFloatAttr(format, "texCoord", 2);
  if (candidate_tex_coord_attr == UINT32_MAX) {
    if (created_shader) {
      g_symbols.shader_free(candidate_shader);
    }
    SetMessage(result, "tex_coord_attr_failed");
    return false;
  }

  g_image_shader = candidate_shader;
  g_pos_attr = candidate_pos_attr;
  g_tex_coord_attr = candidate_tex_coord_attr;
  return true;
}

void DestroyRouteASlotTextureOnly(RouteASlot& slot) {
  if (slot.wrapped_texture && g_symbols.mtl_texture_dtor) {
    g_symbols.mtl_texture_dtor(slot.wrapped_texture);
  }
  slot.wrapped_texture = nullptr;
  if (slot.wrapped_texture_storage) {
    free(slot.wrapped_texture_storage);
    slot.wrapped_texture_storage = nullptr;
  }
  if (slot.external_metal_texture) {
    [slot.external_metal_texture release];
    slot.external_metal_texture = nil;
  }
  slot.external_iosurface.Reset();

  slot.texture_width = 0;
  slot.texture_height = 0;
  slot.texture_surface_id = 0;
  slot.texture_bytes_per_row = 0;
  slot.texture_pixel_format = 0;
  slot.texture_release_pending = false;
}

void SwapRouteASlotTexture(RouteASlot& left, RouteASlot& right) noexcept {
  std::swap(left.external_metal_texture, right.external_metal_texture);
  left.external_iosurface.Swap(right.external_iosurface);
  std::swap(left.wrapped_texture_storage, right.wrapped_texture_storage);
  std::swap(left.wrapped_texture, right.wrapped_texture);
  std::swap(left.texture_width, right.texture_width);
  std::swap(left.texture_height, right.texture_height);
  std::swap(left.texture_surface_id, right.texture_surface_id);
  std::swap(left.texture_bytes_per_row, right.texture_bytes_per_row);
  std::swap(left.texture_pixel_format, right.texture_pixel_format);
  std::swap(left.texture_release_pending, right.texture_release_pending);
}

void ClearRouteASlotFrameChannel(RouteASlot& slot) {
  slot.broker.Clear();
  slot.presentation = {};
}

void SwapRouteASlotFrameChannel(RouteASlot& left, RouteASlot& right) noexcept {
  left.receive_port.Swap(right.receive_port);
  left.broker.Swap(right.broker);
}

bool SlotHasFrameChannel(const RouteASlot& slot) {
  return slot.broker.HasIdentity();
}

int PollRouteASlotBrokerOperation(RouteASlot& slot,
                                 char* message,
                                 uint32_t message_size) {
  return g_broker_runtime.Poll(slot.broker, message, message_size);
}

int StopRouteASlot(RouteASlot& slot) {
  if (!slot.broker.stopping) {
    if (SlotHasFrameChannel(slot)) {
      char broker_message[NEXUS_WEB_BRIDGE_MESSAGE_SIZE] = {};
      const int unregister_status =
          g_broker_runtime.BeginUnregister(
              slot.broker, broker_message, sizeof(broker_message));
      (void)unregister_status;
    } else {
      slot.broker.stopping = true;
    }
    slot.receive_port.Reset();
    slot.texture_release_pending = slot.wrapped_texture != nullptr;
    slot.frame_sequence = 0;
    slot.paint_count = 0;
  }

  if (slot.texture_release_pending && g_symbols.loaded &&
      g_symbols.context_active_get && g_symbols.context_active_get()) {
    DestroyRouteASlotTextureOnly(slot);
  }
  if (slot.broker.operation_pending) {
    char broker_message[NEXUS_WEB_BRIDGE_MESSAGE_SIZE] = {};
    const int broker_status = PollRouteASlotBrokerOperation(
        slot, broker_message, sizeof(broker_message));
    (void)broker_status;
  }
  if (slot.broker.operation_pending || slot.texture_release_pending) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_PENDING;
  }
  if (slot.broker.operation_terminal) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL;
  }
  ClearRouteASlotFrameChannel(slot);
  return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
}

void DrainPendingSlotTexturesInActiveContext() {
  for (RouteASlot& slot : g_route_a_slots) {
    if (slot.texture_release_pending) {
      DestroyRouteASlotTextureOnly(slot);
    }
  }
}

bool HasPendingSlotTextureDrain() {
  for (const RouteASlot& slot : g_route_a_slots) {
    if (slot.texture_release_pending) {
      return true;
    }
  }
  return false;
}

bool HasGlobalGpuResources() { return g_image_shader || g_bootstrap_texture; }
void DestroyBootstrapTexture(void) {
  if (g_bootstrap_texture && g_symbols.texture_free) {
    g_symbols.texture_free(g_bootstrap_texture);
  }
  g_bootstrap_texture = nullptr;
  g_bootstrap_metal_texture = nil;
}

void DestroyGlobalGpuResourcesInActiveContext() {
  if (!g_symbols.loaded || !g_symbols.context_active_get ||
      !g_symbols.context_active_get()) {
    g_global_gpu_release_pending =
        g_global_gpu_release_pending || HasGlobalGpuResources();
    return;
  }
  for (RouteASlot& slot : g_route_a_slots) {
    DestroyRouteASlotTextureOnly(slot);
  }
  if (g_image_shader && g_symbols.shader_free) {
    g_symbols.shader_free(g_image_shader);
  }
  g_image_shader = nullptr;
  g_pos_attr = UINT32_MAX;
  g_tex_coord_attr = UINT32_MAX;
  DestroyBootstrapTexture();
  g_global_gpu_release_pending = false;
}

void DrainPendingGpuResourcesInActiveContext() {
  if (g_global_gpu_release_pending) {
    DestroyGlobalGpuResourcesInActiveContext();
  } else {
    DrainPendingSlotTexturesInActiveContext();
  }
}

bool HasPendingGpuResourceDrain() { return g_global_gpu_release_pending || HasPendingSlotTextureDrain(); }
bool EnsureBootstrapDevice(RouteADiagnostic* result, id<MTLDevice>* out_device) {
  // Blender owns the Metal device. Creating a tiny ordinary Blender GPUTexture
  // gives us a safe way to ask Blender's Metal backend for that device before we
  // import an external IOSurface texture.
  if (!g_bootstrap_texture) {
    constexpr int mip_len = 1;
    g_bootstrap_texture = g_symbols.texture_create_2d(
        "nexus_route_a_device_probe",
        1,
        1,
        mip_len,
        kTextureFormatUNorm8888,
        kGpuTextureUsageShaderRead,
        nullptr);
  }
  if (!g_bootstrap_texture) {
    SetMessage(result, "bootstrap_texture_create_failed");
    return false;
  }

  g_bootstrap_metal_texture = g_symbols.mtl_texture_get_metal_handle(g_bootstrap_texture);
  if (!g_bootstrap_metal_texture || !g_bootstrap_metal_texture.device) {
    SetMessage(result, "bootstrap_metal_device_missing");
    return false;
  }

  *out_device = g_bootstrap_metal_texture.device;
  return true;
}

MTLPixelFormat MetalPixelFormatForIOSurface(IOSurfaceRef surface) {
  const uint32_t pixel_format = IOSurfaceGetPixelFormat(surface);
  switch (pixel_format) {
    case 'BGRA':
      return MTLPixelFormatBGRA8Unorm;
    case 'RGBA':
      return MTLPixelFormatRGBA8Unorm;
    default:
      return MTLPixelFormatInvalid;
  }
}

RouteASlot* GetRouteASlot(uint32_t slot_index, NexusRouteACEFProbeResult* result) {
  if (slot_index >= kMaxRouteASlots) {
    if (result) {
      result->status = NEXUS_WEB_ROUTE_A_STATUS_SLOT_INDEX_INVALID;
      SetCEFMessage(result, "invalid_route_a_slot_index");
    }
    return nullptr;
  }
  return &g_route_a_slots[slot_index];
}

bool ReadIOSurfaceMetadata(IOSurfaceRef surface,
                           IOSurfaceMetadata* metadata,
                           NexusRouteACEFProbeResult* result) {
  if (!surface) {
    result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_NULL_IOSURFACE;
    SetCEFMessage(result, "null_slot_iosurface");
    return false;
  }

  metadata->width = static_cast<int>(IOSurfaceGetWidth(surface));
  metadata->height = static_cast<int>(IOSurfaceGetHeight(surface));
  metadata->surface_id = static_cast<uint32_t>(IOSurfaceGetID(surface));
  metadata->bytes_per_row = static_cast<uint32_t>(IOSurfaceGetBytesPerRow(surface));
  metadata->pixel_format = static_cast<uint32_t>(IOSurfaceGetPixelFormat(surface));
  metadata->metal_format = MetalPixelFormatForIOSurface(surface);

  result->native_surface_id = metadata->surface_id;
  result->surface_width = static_cast<uint32_t>(metadata->width);
  result->surface_height = static_cast<uint32_t>(metadata->height);
  result->bytes_per_row = metadata->bytes_per_row;
  result->pixel_format = metadata->pixel_format;

  if (metadata->width <= 0 || metadata->height <= 0) {
    result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_INVALID_IOSURFACE_SIZE;
    SetCEFMessage(result, "invalid_slot_iosurface_size");
    return false;
  }
  return true;
}

bool CanReuseSlotTexture(const RouteASlot& slot, const IOSurfaceMetadata& metadata) {
  return slot.wrapped_texture && slot.texture_surface_id == metadata.surface_id &&
         slot.texture_width == metadata.width && slot.texture_height == metadata.height &&
         slot.texture_pixel_format == metadata.pixel_format &&
         slot.texture_bytes_per_row == metadata.bytes_per_row;
}

bool ImportIOSurfaceSlotTexture(RouteASlot& slot,
                                IOSurfaceRef surface,
                                const IOSurfaceMetadata& metadata,
                                id<MTLDevice> device,
                                NexusRouteACEFProbeResult* result) {
  RouteASlot candidate;

  MTLTextureDescriptor* desc =
      [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:metadata.metal_format
                                                         width:metadata.width
                                                        height:metadata.height
                                                     mipmapped:NO];
  desc.usage = MTLTextureUsageShaderRead;
  desc.storageMode = MTLStorageModeShared;
  candidate.external_metal_texture =
      [device newTextureWithDescriptor:desc iosurface:surface plane:0];
  if (!candidate.external_metal_texture) {
    result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_METAL_TEXTURE_IMPORT_FAILED;
    SetCEFMessage(result, "slot_iosurface_metal_texture_import_failed");
    return false;
  }

  void* storage = nullptr;
  if (posix_memalign(&storage, 64, kWrappedTextureStorageSize) != 0 || !storage) {
    [candidate.external_metal_texture release];
    candidate.external_metal_texture = nil;
    result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_WRAPPED_TEXTURE_STORAGE_ALLOC_FAILED;
    SetCEFMessage(result, "slot_wrapped_iosurface_storage_alloc_failed");
    return false;
  }
  memset(storage, 0, kWrappedTextureStorageSize);
  memset(static_cast<unsigned char*>(storage) + kWrappedTextureCapacity,
         kWrappedTextureGuardByte,
         kWrappedTextureGuardSize);
  candidate.wrapped_texture_storage = storage;

  CFRetain(surface);
  candidate.external_iosurface.Reset(surface);

  g_symbols.mtl_texture_external_ctor(candidate.wrapped_texture_storage,
                                      "nexus_route_a_cef_iosurface_slot_texture",
                                      kTextureFormatUNorm8888,
                                      kGpuTexture2D,
                                      candidate.external_metal_texture);
  candidate.wrapped_texture = candidate.wrapped_texture_storage;

  auto reject_constructed_texture = [&](const char* message) {
    DestroyRouteASlotTextureOnly(candidate);
    SetCEFMessage(result, message);
    return false;
  };

  const unsigned char* guard =
      static_cast<unsigned char*>(storage) + kWrappedTextureCapacity;
  for (size_t i = 0; i < kWrappedTextureGuardSize; ++i) {
    if (guard[i] != kWrappedTextureGuardByte) {
      result->import_status =
          NEXUS_WEB_ROUTE_A_IMPORT_STATUS_WRAPPED_TEXTURE_SENTINEL_CORRUPTED;
      return reject_constructed_texture("slot_wrapped_texture_sentinel_corrupted");
    }
  }

  id<MTLTexture> reported = g_symbols.mtl_texture_get_metal_handle(storage);
  if (reported != candidate.external_metal_texture) {
    result->import_status =
        NEXUS_WEB_ROUTE_A_IMPORT_STATUS_WRAPPED_TEXTURE_HANDLE_MISMATCH;
    return reject_constructed_texture("slot_wrapped_texture_handle_mismatch");
  }

  candidate.texture_width = metadata.width;
  candidate.texture_height = metadata.height;
  candidate.texture_surface_id = metadata.surface_id;
  candidate.texture_bytes_per_row = metadata.bytes_per_row;
  candidate.texture_pixel_format = metadata.pixel_format;

  SwapRouteASlotTexture(slot, candidate);
  DestroyRouteASlotTextureOnly(candidate);
  return true;
}

void FillFrameResultFromSlot(const RouteASlot& slot, NexusRouteACEFProbeResult* result) {
  result->native_surface_id = slot.texture_surface_id;
  result->surface_width = static_cast<uint32_t>(slot.texture_width);
  result->surface_height = static_cast<uint32_t>(slot.texture_height);
  result->bytes_per_row = slot.texture_bytes_per_row;
  result->pixel_format = slot.texture_pixel_format;
  result->frame_sequence = slot.frame_sequence;
  result->paint_count = slot.paint_count;
  result->texture_ptr = reinterpret_cast<uint64_t>(slot.wrapped_texture);
  result->metal_texture_ptr = reinterpret_cast<uint64_t>((__bridge void*)slot.external_metal_texture);
  result->texture_size[0] = slot.texture_width;
  result->texture_size[1] = slot.texture_height;
}

bool EnsureWrappedIOSurfaceSlotTexture(RouteASlot& slot,
                                       IOSurfaceRef surface,
                                       NexusRouteACEFProbeResult* result) {
  IOSurfaceMetadata metadata;
  if (!ReadIOSurfaceMetadata(surface, &metadata, result)) {
    return false;
  }

  id<MTLDevice> device = nil;
  RouteADiagnostic diagnostic = {};
  if (!EnsureBootstrapDevice(&diagnostic, &device)) {
    result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_BOOTSTRAP_DEVICE_MISSING;
    SetCEFMessage(result, diagnostic.message);
    return false;
  }

  if (metadata.metal_format == MTLPixelFormatInvalid) {
    result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_UNSUPPORTED_PIXEL_FORMAT;
    SetCEFMessage(result, "unsupported_slot_iosurface_pixel_format");
    return false;
  }

  if (!CanReuseSlotTexture(slot, metadata)) {
    // Build the replacement first. A malformed or unsupported frame must not
    // destroy the last drawable texture.
    if (!ImportIOSurfaceSlotTexture(slot, surface, metadata, device, result)) {
      return false;
    }
  }

  FillFrameResultFromSlot(slot, result);
  result->import_status = NEXUS_WEB_ROUTE_A_IMPORT_STATUS_OK;
  return true;
}

int ReceiveAndWrapLatestCEFSlotFrame(RouteASlot& slot,
                                     NexusRouteACEFProbeResult* result) {
  if (!slot.receive_port) {
    result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_UNAVAILABLE;
    SetCEFMessage(result, "slot_mach_not_started");
    return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_UNAVAILABLE;
  }

  NexusWebLatestMachFrame frame = {};
  const int frame_status =
      nexus_web_receive_latest_mach_frame(slot.receive_port.get(), &frame);
  result->queue_depth_at_start = frame.queued_at_start;
  result->received_frame_count = frame.received_count;
  if (frame_status == NEXUS_WEB_LATEST_MACH_FRAME_STATUS_FAILED) {
    result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_MACH_RECEIVE_FAILED;
    snprintf(result->message, sizeof(result->message),
             "slot_mach_port_status:%d", frame.error_code);
    return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_MACH_RECEIVE_FAILED;
  }
  if (frame_status == NEXUS_WEB_LATEST_MACH_FRAME_RECEIVE_FAILED) {
    result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_MACH_RECEIVE_FAILED;
    snprintf(result->message, sizeof(result->message),
             "slot_mach_msg_receive:%d", frame.error_code);
    return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_MACH_RECEIVE_FAILED;
  }
  if (frame_status == NEXUS_WEB_LATEST_MACH_FRAME_INVALID) {
    result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_INVALID_MESSAGE;
    SetCEFMessage(result, "slot_bad_mach_message");
    return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_INVALID_MESSAGE;
  }
  if (frame_status == NEXUS_WEB_LATEST_MACH_FRAME_EMPTY) {
    result->receive_status = slot.wrapped_texture
                                 ? NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_OK
                                 : NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_FIRST_FRAME_PENDING;
    return 0;
  }

  @autoreleasepool {
    // The helper can lie in its metadata, but it cannot fake IOSurface's own
    // properties. After lookup we trust IOSurfaceGetWidth/Height/PixelFormat,
    // not the width/height fields carried in the Mach message.
    nexus_web::macos::MachSendRight surface_port(frame.surface_port);
    nexus_web::macos::UniqueCFRef<IOSurfaceRef> surface(
        IOSurfaceLookupFromMachPort(surface_port.get()));
    if (!surface) {
      result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_SURFACE_LOOKUP_FAILED;
      SetCEFMessage(result, "slot_iosurface_lookup_from_mach_port_failed");
      return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_SURFACE_LOOKUP_FAILED;
    }
    const bool imported =
        EnsureWrappedIOSurfaceSlotTexture(slot, surface.get(), result);
    if (!imported) {
      result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_GPU_IMPORT_FAILED;
      return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_GPU_IMPORT_FAILED;
    }
  }

  slot.frame_sequence = frame.sequence;
  slot.paint_count = frame.paint_count;
  result->fresh_frame = 1;
  result->frame_sequence = frame.sequence;
  result->paint_count = frame.paint_count;
  result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_OK;
  return NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_OK;
}

}  // namespace

static bool ConfigStringPresent(const char* value) {
  return value && value[0] != '\0';
}

static int PrepareSlotReceivePort(RouteASlot& slot,
                                  uint32_t slot_index,
                                  const NexusWebBridgeSlotStartConfig* config,
                                  char* message,
                                  uint32_t message_size) {
  if (!config || config->struct_size != sizeof(NexusWebBridgeSlotStartConfig)) {
    WriteMessage(message, message_size, "invalid_slot_start_config");
    return 10;
  }
  if (config->frame_transport != NEXUS_WEB_FRAME_TRANSPORT_MACOS_XPC) {
    WriteMessage(message, message_size, "unsupported_frame_transport");
    return 11;
  }
  if (!ConfigStringPresent(config->frame_channel_id) ||
      !ConfigStringPresent(config->frame_auth_token) ||
      !ConfigStringPresent(config->frame_broker_service) ||
      !ConfigStringPresent(config->runtime_id) ||
      !ConfigStringPresent(config->helper_key) ||
      !ConfigStringPresent(config->session_id)) {
    WriteMessage(message, message_size, "missing_frame_channel_config");
    return 12;
  }

  const kern_return_t kr = slot.receive_port.AllocateWithSendRight();
  if (kr != KERN_SUCCESS) {
    if (message && message_size > 0) {
      snprintf(message, message_size, "mach_port_allocate:%d", kr);
    }
    return 13;
  }

  slot.broker.broker_service = config->frame_broker_service;
  slot.broker.channel_id = config->frame_channel_id;
  slot.broker.auth_token = config->frame_auth_token;
  slot.broker.runtime_id = config->runtime_id;
  slot.broker.helper_key = config->helper_key;
  slot.broker.session_id = config->session_id;
  slot.broker.surface_slot_index = config->slot_index;
  slot.broker.slot_index = slot_index;

  return 0;
}

static int RegisterPreparedSlot(RouteASlot& slot,
                                char* message,
                                uint32_t message_size) {
  const int broker_status = g_broker_runtime.Register(
      slot.broker, slot.receive_port.get(), message, message_size);
  if (broker_status == NEXUS_WEB_FRAME_BROKER_TERMINAL) {
    return 15;
  }
  return 0;
}

static int BridgeSlotMachStart(uint32_t slot_index,
                               const NexusWebBridgeSlotStartConfig* config,
                               char* message,
                               uint32_t message_size) {
  WriteMessage(message, message_size, "");
  if (slot_index >= kMaxRouteASlots) {
    WriteMessage(message, message_size, "invalid_route_a_slot_index");
    return NEXUS_WEB_ROUTE_A_STATUS_SLOT_INDEX_INVALID;
  }

  RouteASlot candidate;
  const int prepare_status = PrepareSlotReceivePort(
      candidate, slot_index, config, message, message_size);
  if (prepare_status != 0) {
    return prepare_status;
  }

  RouteASlot& slot = g_route_a_slots[slot_index];
  if (SlotHasFrameChannel(slot)) {
    const int stop_status = StopRouteASlot(slot);
    if (stop_status == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING) {
      WriteMessage(message, message_size, "previous_slot_teardown_pending");
      return 16;
    }
    if (stop_status == NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL) {
      WriteMessage(message, message_size, "previous_slot_teardown_terminal");
      return 17;
    }
  }

  const int register_status =
      RegisterPreparedSlot(candidate, message, message_size);
  if (register_status != 0) {
    return register_status;
  }
  SwapRouteASlotFrameChannel(slot, candidate);
  WriteMessage(message, message_size,
               slot.broker.operation_pending
                   ? "frame_broker_registration_pending"
                   : "ok");
  return 0;
}

static bool PrepareActiveDrawTarget(RouteADiagnostic* diagnostic,
                                    NexusRouteACEFProbeResult* result,
                                    ActiveDrawTarget* target) {
  if (!NexusWebLoadBlenderSymbols(diagnostic)) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_STALE_BRIDGE_SYMBOLS;
    SetCEFMessage(result, diagnostic->message);
    return false;
  }

  target->context = g_symbols.context_active_get();
  target->framebuffer = g_symbols.framebuffer_active_get();
  result->context_ptr = reinterpret_cast<uint64_t>(target->context);
  result->framebuffer_ptr = reinterpret_cast<uint64_t>(target->framebuffer);

  if (!target->context) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_NO_GPU_CONTEXT;
    SetCEFMessage(result, "no_active_gpu_context");
    return false;
  }
  if (!target->framebuffer) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_NO_FRAMEBUFFER;
    SetCEFMessage(result, "no_active_framebuffer");
    return false;
  }
  return true;
}

static int PumpSlotFrames(RouteASlot& slot,
                          NexusRouteACEFProbeResult* result) {
  const int receive = ReceiveAndWrapLatestCEFSlotFrame(slot, result);
  if (receive == 0 || receive == NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_OK) {
    return 0;
  }
  result->status = receive;
  return receive;
}

static void DrawSlotTexturedQuad(const ActiveDrawTarget& target,
                                 RouteASlot& slot,
                                 NexusRouteACEFProbeResult* result) {
  g_symbols.framebuffer_viewport_get(target.framebuffer, result->viewport);
  g_symbols.scissor_get(result->old_scissor);

  nexus_present_rect(&slot.presentation, result->draw_rect, slot.texture_width, slot.texture_height);
  const int32_t texture_size[2] = {slot.texture_width, slot.texture_height};
  NexusWebDrawClippedTexture(g_image_shader, slot.wrapped_texture, g_pos_attr,
                            g_tex_coord_attr, texture_size, result->draw_rect,
                            result->viewport);
}

static int BridgeSlotPumpAndDraw(uint32_t slot_index,
                                 int32_t x,
                                 int32_t y,
                                 int32_t width,
                                 int32_t height,
                                 NexusRouteACEFProbeResult* result) {
  if (!result) {
    return 1;
  }

  memset(result, 0, sizeof(*result));
  result->draw_rect[0] = x;
  result->draw_rect[1] = y;
  result->draw_rect[2] = width;
  result->draw_rect[3] = height;
  result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_FIRST_FRAME_PENDING;

  RouteASlot* slot = GetRouteASlot(slot_index, result);
  if (!slot) {
    return NEXUS_WEB_ROUTE_A_STATUS_SLOT_INDEX_INVALID;
  }
  result->import_status =
      slot->wrapped_texture ? NEXUS_WEB_ROUTE_A_IMPORT_STATUS_OK
                            : NEXUS_WEB_ROUTE_A_IMPORT_STATUS_FIRST_FRAME_PENDING;

  if (slot->broker.stopping) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_FIRST_FRAME_PENDING;
    SetCEFMessage(result, "route_a_slot_teardown_pending");
    return NEXUS_WEB_ROUTE_A_STATUS_FIRST_FRAME_PENDING;
  }
  char runtime_message[NEXUS_WEB_BRIDGE_MESSAGE_SIZE] = {};
  const bool runtime_healthy = g_broker_runtime.IsHealthyForSlot(
      slot->broker, runtime_message, sizeof(runtime_message));
  if (!runtime_healthy) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
    result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_UNAVAILABLE;
    SetCEFMessage(
        result,
        runtime_message[0] == '\0' ? "frame_broker_runtime_unavailable"
                                    : runtime_message);
    return NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
  }
  if (slot->broker.operation_pending) {
    char broker_message[NEXUS_WEB_BRIDGE_MESSAGE_SIZE] = {};
    const int broker_status = PollRouteASlotBrokerOperation(
        *slot, broker_message, sizeof(broker_message));
    if (broker_status == NEXUS_WEB_FRAME_BROKER_PENDING) {
      result->status = NEXUS_WEB_ROUTE_A_STATUS_FIRST_FRAME_PENDING;
      SetCEFMessage(result, "frame_broker_registration_pending");
      return NEXUS_WEB_ROUTE_A_STATUS_FIRST_FRAME_PENDING;
    }
    if (broker_status == NEXUS_WEB_FRAME_BROKER_TERMINAL) {
      result->status = NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
      result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_UNAVAILABLE;
      SetCEFMessage(result, broker_message);
      return NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
    }
  }
  if (!slot->broker.registered) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
    result->receive_status = NEXUS_WEB_ROUTE_A_RECEIVE_STATUS_UNAVAILABLE;
    SetCEFMessage(result, "frame_broker_registration_missing");
    return NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
  }

  RouteADiagnostic diagnostic = {};
  ActiveDrawTarget target;
  if (!PrepareActiveDrawTarget(&diagnostic, result, &target)) {
    return static_cast<int>(result->status);
  }
  DrainPendingGpuResourcesInActiveContext();
  result->import_status =
      slot->wrapped_texture ? NEXUS_WEB_ROUTE_A_IMPORT_STATUS_OK
                            : NEXUS_WEB_ROUTE_A_IMPORT_STATUS_FIRST_FRAME_PENDING;
  if (width <= 0 || height <= 0) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_INVALID_DRAW_RECT;
    SetCEFMessage(result, "invalid_rect");
    return NEXUS_WEB_ROUTE_A_STATUS_INVALID_DRAW_RECT;
  }

  const int receive = PumpSlotFrames(*slot, result);
  if (receive != 0) {
    return receive;
  }

  if (!slot->wrapped_texture) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_FIRST_FRAME_PENDING;
    SetCEFMessage(result, "waiting_for_first_slot_cef_iosurface_texture");
    return NEXUS_WEB_ROUTE_A_STATUS_FIRST_FRAME_PENDING;
  }

  FillFrameResultFromSlot(*slot, result);

  if (!EnsureImageResources(&diagnostic)) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
    result->draw_status = NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
    SetCEFMessage(result, diagnostic.message);
    return NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
  }

  DrawSlotTexturedQuad(target, *slot, result);

  result->status = NEXUS_WEB_ROUTE_A_STATUS_OK;
  result->draw_status = NEXUS_WEB_ROUTE_A_STATUS_OK;
  SetCEFMessage(result, "route_a_slot_cef_iosurface_draw_ok");
  return NEXUS_WEB_ROUTE_A_STATUS_OK;
}

static int BridgeSlotStop(uint32_t slot_index) {
  if (slot_index >= kMaxRouteASlots) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
  }
  const int status = StopRouteASlot(g_route_a_slots[slot_index]);
  if (status == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING) {
    return status;
  }
  for (uint32_t i = 0; i < kMaxRouteASlots; ++i) {
    if (i == slot_index) {
      continue;
    }
    const RouteASlot& slot = g_route_a_slots[i];
    if (SlotHasFrameChannel(slot) || slot.broker.operation_pending ||
        slot.texture_release_pending) {
      return status;
    }
  }
  DestroyGlobalGpuResourcesInActiveContext();
  return HasPendingGpuResourceDrain() ? NEXUS_WEB_BRIDGE_TEARDOWN_PENDING
                                      : status;
}

static int BridgeSlotsStopAll(void) {
  bool pending = false;
  bool terminal = false;
  for (uint32_t i = 0; i < kMaxRouteASlots; i++) {
    const int status = StopRouteASlot(g_route_a_slots[i]);
    if (status == NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL) {
      terminal = true;
    } else if (status == NEXUS_WEB_BRIDGE_TEARDOWN_PENDING) {
      pending = true;
    }
  }
  if (pending) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_PENDING;
  }
  return terminal ? NEXUS_WEB_BRIDGE_TEARDOWN_TERMINAL
                  : NEXUS_WEB_BRIDGE_TEARDOWN_COMPLETE;
}

static int BridgeShutdown(void) {
  int aggregate = BridgeSlotsStopAll();
  DestroyGlobalGpuResourcesInActiveContext();
  if (HasPendingGpuResourceDrain()) {
    return NEXUS_WEB_BRIDGE_TEARDOWN_PENDING;
  }
  if (aggregate != NEXUS_WEB_BRIDGE_TEARDOWN_PENDING) {
    g_broker_runtime.Reset();
  }
  return aggregate;
}

namespace {

void SetProbeMessage(NexusWebBridgeProbeResult* result, const char* message) {
  if (!result) {
    return;
  }
  snprintf(result->message, sizeof(result->message), "%s", message ? message : "");
}

static_assert(sizeof(NexusWebBridgeFrameResult) == sizeof(NexusRouteACEFProbeResult),
              "Python-facing frame result must match the exported C ABI layout");

int BridgeProbe(NexusWebBridgeProbeResult* result) {
  if (!result) {
    return 1;
  }

  memset(result, 0, sizeof(*result));
  result->abi_version = NEXUS_WEB_BRIDGE_ABI_VERSION;
  result->struct_size = static_cast<uint32_t>(sizeof(*result));
  result->max_slots = kMaxRouteASlots;

  RouteADiagnostic diagnostic = {};
  if (!NexusWebLoadBlenderSymbols(&diagnostic)) {
    result->status = NEXUS_WEB_ROUTE_A_STATUS_STALE_BRIDGE_SYMBOLS;
    result->route_a_available = 0;
    SetProbeMessage(result, diagnostic.message);
    return NEXUS_WEB_ROUTE_A_STATUS_STALE_BRIDGE_SYMBOLS;
  }

  void* context = g_symbols.context_active_get();
  void* framebuffer = g_symbols.framebuffer_active_get();
  result->context_ptr = reinterpret_cast<uint64_t>(context);
  result->framebuffer_ptr = reinterpret_cast<uint64_t>(framebuffer);
  result->status = NEXUS_WEB_ROUTE_A_STATUS_OK;
  result->route_a_available = 1;
  SetProbeMessage(result, HasPendingGpuResourceDrain()
                              ? "route_a_available_gpu_drain_pending"
                              : "route_a_available");
  return NEXUS_WEB_ROUTE_A_STATUS_OK;
}

}  // namespace

extern "C" const char* nexus_web_bridge_version(void) {
  return "nexus_web_bridge_macos_route_a_1.0.0";
}

extern "C" uint32_t nexus_web_bridge_abi_version(void) {
  return NEXUS_WEB_BRIDGE_ABI_VERSION;
}

extern "C" uint32_t nexus_web_bridge_probe_result_size(void) {
  return static_cast<uint32_t>(sizeof(NexusWebBridgeProbeResult));
}

extern "C" uint32_t nexus_web_bridge_frame_result_size(void) {
  return static_cast<uint32_t>(sizeof(NexusWebBridgeFrameResult));
}

extern "C" uint32_t nexus_web_bridge_max_slots(void) {
  return kMaxRouteASlots;
}

extern "C" int nexus_web_bridge_probe(NexusWebBridgeProbeResult* result) {
#if __has_feature(cxx_exceptions)
  try {
#endif
    return BridgeProbe(result);
#if __has_feature(cxx_exceptions)
  } catch (...) {
    if (result) {
      memset(result, 0, sizeof(*result));
      result->abi_version = NEXUS_WEB_BRIDGE_ABI_VERSION;
      result->struct_size = static_cast<uint32_t>(sizeof(*result));
      result->max_slots = kMaxRouteASlots;
      result->status = NEXUS_WEB_ROUTE_A_STATUS_STALE_BRIDGE_SYMBOLS;
      SetProbeMessage(result, "bridge_probe_internal_error");
    }
    return NEXUS_WEB_ROUTE_A_STATUS_STALE_BRIDGE_SYMBOLS;
  }
#endif
}

extern "C" int nexus_web_bridge_upstream_copy_ready_and_consume(
    void* slot,
    uint64_t expected_sequence,
    uint32_t payload_capacity,
    uint8_t* logical_channel_out,
    char* surface_out,
    uint32_t surface_capacity,
    uint32_t* surface_len_out,
    char* kind_out,
    uint32_t kind_capacity,
    uint32_t* kind_len_out,
    uint8_t* payload_out,
    uint32_t payload_out_capacity,
    uint32_t* payload_len_out) {
  return CopyReadyUpstreamSlotAndConsume(
      slot, expected_sequence, payload_capacity, logical_channel_out,
      surface_out, surface_capacity, surface_len_out, kind_out, kind_capacity,
      kind_len_out, payload_out, payload_out_capacity, payload_len_out);
}

extern "C" int nexus_web_bridge_slot_start(uint32_t slot_index,
                                            const NexusWebBridgeSlotStartConfig* config,
                                            char* message,
                                            uint32_t message_size) {
#if __has_feature(cxx_exceptions)
  try {
#endif
    return BridgeSlotMachStart(slot_index, config, message, message_size);
#if __has_feature(cxx_exceptions)
  } catch (...) {
    WriteMessage(message, message_size, "bridge_slot_start_internal_error");
    return 15;
  }
#endif
}

extern "C" int nexus_web_bridge_slot_draw(uint32_t slot_index,
                                           int32_t x,
                                           int32_t y,
                                           int32_t width,
                                           int32_t height,
                                           NexusWebBridgeFrameResult* result) {
#if __has_feature(cxx_exceptions)
  try {
#endif
    return BridgeSlotPumpAndDraw(
        slot_index,
        x,
        y,
        width,
        height,
        reinterpret_cast<NexusRouteACEFProbeResult*>(result));
#if __has_feature(cxx_exceptions)
  } catch (...) {
    if (result) {
      memset(result, 0, sizeof(*result));
      result->status = NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
      snprintf(result->message, sizeof(result->message), "%s",
               "bridge_slot_draw_internal_error");
    }
    return NEXUS_WEB_ROUTE_A_STATUS_DRAW_RESOURCE_SETUP_FAILED;
  }
#endif
}

extern "C" int nexus_web_bridge_slot_stop(uint32_t slot_index) {
  return BridgeSlotStop(slot_index);
}

extern "C" int nexus_web_bridge_shutdown(void) {
  return BridgeShutdown();
}
