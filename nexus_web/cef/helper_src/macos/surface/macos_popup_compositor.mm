#include "surface/macos_popup_compositor.h"

#include <algorithm>
#include <array>
#include <cstdint>
#include <cmath>
#include <limits>

#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>

#include "nexus_web_macos_resource.h"

namespace {

constexpr int kOutputRingDepth = 3;

uint32_t FourCC(char a, char b, char c, char d) {
  return (static_cast<uint32_t>(a) << 24) |
         (static_cast<uint32_t>(b) << 16) |
         (static_cast<uint32_t>(c) << 8) | static_cast<uint32_t>(d);
}

MTLPixelFormat MetalPixelFormatForIOSurface(IOSurfaceRef surface) {
  if (!surface) {
    return MTLPixelFormatInvalid;
  }
  const uint32_t pixel_format =
      static_cast<uint32_t>(IOSurfaceGetPixelFormat(surface));
  if (pixel_format == FourCC('B', 'G', 'R', 'A')) {
    return MTLPixelFormatBGRA8Unorm;
  }
  if (pixel_format == FourCC('R', 'G', 'B', 'A')) {
    return MTLPixelFormatRGBA8Unorm;
  }
  return MTLPixelFormatInvalid;
}

int ScaleDipToPixel(int value, double scale) {
  return static_cast<int>(std::floor(static_cast<double>(value) *
                                     std::max(0.0001, scale)));
}

}  // namespace

struct MacOSPopupCompositor::Impl {
  struct OutputSlot {
    nexus_web::macos::UniqueCFRef<IOSurfaceRef> surface;
    id<MTLTexture> texture = nil;
    int width = 0;
    int height = 0;
    uint32_t pixel_format = 0;
    MTLPixelFormat metal_format = MTLPixelFormatInvalid;
  };

  struct LayerCandidate {
    id<MTLTexture> view = nil;
    int view_width = 0;
    int view_height = 0;
    uint32_t view_pixel_format = 0;
    MTLPixelFormat view_metal_format = MTLPixelFormatInvalid;
    id<MTLTexture> popup = nil;
    int popup_width = 0;
    int popup_height = 0;
    bool popup_visible = false;
    id<MTLTexture> imported = nil;
  };

  ~Impl() {
    output_surface = nullptr;
    output_width = 0;
    output_height = 0;
    for (OutputSlot& slot : output_slots) {
      ReleaseOutputSlot(slot);
    }
  }

  bool EnsureDevice() {
    if (device && command_queue) {
      return true;
    }
    id<MTLDevice> candidate_device = device;
    if (!candidate_device) {
      candidate_device = MTLCreateSystemDefaultDevice();
    }
    if (!candidate_device) {
      return false;
    }
    id<MTLCommandQueue> candidate_queue = command_queue;
    if (!candidate_queue) {
      candidate_queue = [candidate_device newCommandQueue];
    }
    if (!candidate_queue) {
      return false;
    }
    device = candidate_device;
    command_queue = candidate_queue;
    return true;
  }

  id<MTLTexture> ImportTexture(IOSurfaceRef surface) {
    if (!surface || !EnsureDevice()) {
      return nil;
    }
    const size_t surface_width = IOSurfaceGetWidth(surface);
    const size_t surface_height = IOSurfaceGetHeight(surface);
    if (surface_width > static_cast<size_t>(std::numeric_limits<int>::max()) ||
        surface_height > static_cast<size_t>(std::numeric_limits<int>::max())) {
      return nil;
    }
    const int width = static_cast<int>(surface_width);
    const int height = static_cast<int>(surface_height);
    const MTLPixelFormat metal_format = MetalPixelFormatForIOSurface(surface);
    if (width <= 0 || height <= 0 || metal_format == MTLPixelFormatInvalid) {
      return nil;
    }
    MTLTextureDescriptor* descriptor =
        [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:metal_format
                                                           width:width
                                                          height:height
                                                       mipmapped:NO];
    descriptor.usage = MTLTextureUsageShaderRead;
    descriptor.storageMode = MTLStorageModeShared;
    return [device newTextureWithDescriptor:descriptor
                                  iosurface:surface
                                      plane:0];
  }

  id<MTLTexture> CandidateLayerTexture(id<MTLTexture> current,
                                       int width,
                                       int height,
                                       MTLPixelFormat metal_format) {
    if (!EnsureDevice() || width <= 0 || height <= 0 ||
        metal_format == MTLPixelFormatInvalid) {
      return nil;
    }
    if (current && current.width == static_cast<NSUInteger>(width) &&
        current.height == static_cast<NSUInteger>(height) &&
        current.pixelFormat == metal_format) {
      return current;
    }
    MTLTextureDescriptor* descriptor =
        [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:metal_format
                                                           width:width
                                                          height:height
                                                       mipmapped:NO];
    descriptor.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    descriptor.storageMode = MTLStorageModePrivate;
    return [device newTextureWithDescriptor:descriptor];
  }

  static void ReleaseOutputSlot(OutputSlot& slot) {
    slot.texture = nil;
    slot.surface.Reset();
    slot.width = 0;
    slot.height = 0;
    slot.pixel_format = 0;
    slot.metal_format = MTLPixelFormatInvalid;
  }

  static bool OutputSlotMatches(const OutputSlot& slot,
                                int width,
                                int height,
                                uint32_t pixel_format,
                                MTLPixelFormat metal_format) {
    return slot.surface && slot.texture && slot.width == width &&
           slot.height == height && slot.pixel_format == pixel_format &&
           slot.metal_format == metal_format;
  }

  bool CreateOutputSlot(OutputSlot* candidate,
                        int width,
                        int height,
                        uint32_t pixel_format,
                        MTLPixelFormat metal_format) {
    if (!candidate || !EnsureDevice() || width <= 0 || height <= 0 ||
        pixel_format == 0 || metal_format == MTLPixelFormatInvalid) {
      return false;
    }
    NSDictionary* properties = @{
      (id)kIOSurfaceWidth : @(width),
      (id)kIOSurfaceHeight : @(height),
      (id)kIOSurfaceBytesPerElement : @4,
      (id)kIOSurfacePixelFormat : @(pixel_format),
    };
    candidate->surface.Reset(
        IOSurfaceCreate((__bridge CFDictionaryRef)properties));
    if (!candidate->surface) {
      return false;
    }
    MTLTextureDescriptor* descriptor =
        [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:metal_format
                                                           width:width
                                                          height:height
                                                       mipmapped:NO];
    descriptor.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    descriptor.storageMode = MTLStorageModeShared;
    candidate->texture = [device newTextureWithDescriptor:descriptor
                                                iosurface:candidate->surface.get()
                                                    plane:0];
    if (!candidate->texture) {
      ReleaseOutputSlot(*candidate);
      return false;
    }
    candidate->width = width;
    candidate->height = height;
    candidate->pixel_format = pixel_format;
    candidate->metal_format = metal_format;
    return true;
  }

  static void SwapOutputSlot(OutputSlot& left, OutputSlot& right) noexcept {
    left.surface.Swap(right.surface);
    id<MTLTexture> texture = left.texture;
    left.texture = right.texture;
    right.texture = texture;
    std::swap(left.width, right.width);
    std::swap(left.height, right.height);
    std::swap(left.pixel_format, right.pixel_format);
    std::swap(left.metal_format, right.metal_format);
  }

  static void EncodeTextureCopy(id<MTLBlitCommandEncoder> blit,
                                id<MTLTexture> source,
                                id<MTLTexture> destination,
                                int width,
                                int height) {
    [blit copyFromTexture:source
              sourceSlice:0
              sourceLevel:0
             sourceOrigin:MTLOriginMake(0, 0, 0)
               sourceSize:MTLSizeMake(width, height, 1)
                toTexture:destination
         destinationSlice:0
         destinationLevel:0
        destinationOrigin:MTLOriginMake(0, 0, 0)];
  }

  size_t SelectOutputSlotIndex(id<MTLTexture> avoided_texture) const {
    for (size_t offset = 0; offset < output_slots.size(); ++offset) {
      const size_t index = (next_output_slot + offset) % output_slots.size();
      if (!avoided_texture ||
          output_slots[index].texture != avoided_texture) {
        return index;
      }
    }
    return next_output_slot;
  }

  bool IsOutputTexture(id<MTLTexture> texture) const {
    if (!texture) {
      return false;
    }
    return std::any_of(
        output_slots.begin(), output_slots.end(),
        [texture](const OutputSlot& slot) { return slot.texture == texture; });
  }

  bool CopyViewDirect(IOSurfaceRef surface, int width, int height) {
    if (!surface || width <= 0 || height <= 0 ||
        IOSurfaceGetWidth(surface) != static_cast<size_t>(width) ||
        IOSurfaceGetHeight(surface) != static_cast<size_t>(height)) {
      return false;
    }
    id<MTLTexture> imported = ImportTexture(surface);
    if (!imported) {
      return false;
    }
    const uint32_t pixel_format =
        static_cast<uint32_t>(IOSurfaceGetPixelFormat(surface));
    const MTLPixelFormat metal_format = imported.pixelFormat;
    if (pixel_format == 0 || metal_format == MTLPixelFormatInvalid) {
      return false;
    }

    const size_t output_index = SelectOutputSlotIndex(nil);
    OutputSlot& published_slot = output_slots[output_index];
    OutputSlot candidate_output;
    OutputSlot* output = &published_slot;
    const bool replace_output = !OutputSlotMatches(
        published_slot, width, height, pixel_format, metal_format);
    if (replace_output) {
      if (!CreateOutputSlot(&candidate_output, width, height, pixel_format,
                            metal_format)) {
        return false;
      }
      output = &candidate_output;
    }

    id<MTLCommandBuffer> command_buffer = [command_queue commandBuffer];
    id<MTLBlitCommandEncoder> blit =
        command_buffer ? [command_buffer blitCommandEncoder] : nil;
    if (!command_buffer || !blit) {
      return false;
    }
    EncodeTextureCopy(blit, imported, output->texture, width, height);
    [blit endEncoding];
    [command_buffer commit];
    [command_buffer waitUntilCompleted];
    if (command_buffer.status != MTLCommandBufferStatusCompleted) {
      return false;
    }

    if (replace_output) {
      SwapOutputSlot(published_slot, candidate_output);
    }
    view_texture = published_slot.texture;
    view_texture_spare = nil;
    view_width = width;
    view_height = height;
    view_pixel_format = pixel_format;
    view_metal_format = metal_format;
    popup_visible = false;
    output_surface = published_slot.surface.get();
    output_width = published_slot.width;
    output_height = published_slot.height;
    next_output_slot = (output_index + 1) % output_slots.size();
    return true;
  }

  bool EncodeComposite(id<MTLBlitCommandEncoder> blit,
                       id<MTLTexture> candidate_view,
                       int candidate_view_width,
                       int candidate_view_height,
                       id<MTLTexture> candidate_popup,
                       int candidate_popup_width,
                       int candidate_popup_height,
                       bool candidate_popup_visible,
                       OutputSlot& output) {
    if (!candidate_view || candidate_view_width <= 0 ||
        candidate_view_height <= 0) {
      return false;
    }
    EncodeTextureCopy(blit, candidate_view, output.texture,
                      candidate_view_width, candidate_view_height);
    if (!candidate_popup_visible || !candidate_popup || !has_popup_rect ||
        candidate_popup_width <= 0 || candidate_popup_height <= 0) {
      return true;
    }
    const int dst_x = std::max(0, popup_x_px);
    const int dst_y = std::max(0, popup_y_px);
    const int src_x = popup_x_px < 0 ? -popup_x_px : 0;
    const int src_y = popup_y_px < 0 ? -popup_y_px : 0;
    if (dst_x >= candidate_view_width || dst_y >= candidate_view_height ||
        src_x >= candidate_popup_width || src_y >= candidate_popup_height) {
      return true;
    }
    const int copy_width = std::min(
        candidate_popup_width - src_x, candidate_view_width - dst_x);
    const int copy_height = std::min(
        candidate_popup_height - src_y, candidate_view_height - dst_y);
    if (copy_width <= 0 || copy_height <= 0) {
      return true;
    }
    [blit copyFromTexture:candidate_popup
              sourceSlice:0
              sourceLevel:0
             sourceOrigin:MTLOriginMake(src_x, src_y, 0)
               sourceSize:MTLSizeMake(copy_width, copy_height, 1)
                toTexture:output.texture
         destinationSlice:0
         destinationLevel:0
        destinationOrigin:MTLOriginMake(dst_x, dst_y, 0)];
    return true;
  }

  LayerCandidate CurrentLayerCandidate() const {
    LayerCandidate candidate;
    candidate.view = view_texture;
    candidate.view_width = view_width;
    candidate.view_height = view_height;
    candidate.view_pixel_format = view_pixel_format;
    candidate.view_metal_format = view_metal_format;
    candidate.popup = popup_texture;
    candidate.popup_width = popup_width;
    candidate.popup_height = popup_height;
    candidate.popup_visible = popup_visible;
    return candidate;
  }

  bool PrepareSourceLayer(MacOSPopupCompositor::Layer layer,
                          IOSurfaceRef surface,
                          int source_width,
                          int source_height,
                          LayerCandidate* candidate) {
    if (!candidate || !surface || source_width <= 0 || source_height <= 0) {
      return false;
    }
    if (IOSurfaceGetWidth(surface) != static_cast<size_t>(source_width) ||
        IOSurfaceGetHeight(surface) != static_cast<size_t>(source_height)) {
      return false;
    }
    candidate->imported = ImportTexture(surface);
    if (!candidate->imported) {
      return false;
    }
    const MTLPixelFormat imported_format = candidate->imported.pixelFormat;
    if (layer == MacOSPopupCompositor::Layer::kView) {
      id<MTLTexture> reusable_view = view_texture_spare;
      if (IsOutputTexture(reusable_view)) {
        reusable_view = nil;
      }
      candidate->view = CandidateLayerTexture(
          reusable_view, source_width, source_height, imported_format);
      if (!candidate->view) {
        return false;
      }
      candidate->view_width = source_width;
      candidate->view_height = source_height;
      candidate->view_pixel_format =
          static_cast<uint32_t>(IOSurfaceGetPixelFormat(surface));
      candidate->view_metal_format = imported_format;
      return true;
    }
    if (!popup_requested) {
      return true;
    }
    candidate->popup = CandidateLayerTexture(
        popup_texture_spare, source_width, source_height, imported_format);
    if (!candidate->popup) {
      return false;
    }
    candidate->popup_width = source_width;
    candidate->popup_height = source_height;
    candidate->popup_visible = true;
    return true;
  }

  static bool CandidateReady(const LayerCandidate& candidate) {
    return candidate.view && candidate.view_width > 0 &&
           candidate.view_height > 0 && candidate.view_pixel_format != 0 &&
           candidate.view_metal_format != MTLPixelFormatInvalid;
  }

  void EncodeSourceLayer(MacOSPopupCompositor::Layer layer,
                         const LayerCandidate& candidate,
                         id<MTLBlitCommandEncoder> blit) {
    if (!candidate.imported) {
      return;
    }
    if (layer == MacOSPopupCompositor::Layer::kView) {
      EncodeTextureCopy(blit, candidate.imported, candidate.view,
                        candidate.view_width, candidate.view_height);
    } else if (popup_requested) {
      EncodeTextureCopy(blit, candidate.imported, candidate.popup,
                        candidate.popup_width, candidate.popup_height);
    }
  }

  void PublishLayerCandidate(MacOSPopupCompositor::Layer layer,
                             const LayerCandidate& candidate) {
    if (candidate.imported && layer == MacOSPopupCompositor::Layer::kView) {
      id<MTLTexture> previous = view_texture;
      view_texture = candidate.view;
      view_texture_spare = previous;
    } else {
      view_texture = candidate.view;
    }
    view_width = candidate.view_width;
    view_height = candidate.view_height;
    view_pixel_format = candidate.view_pixel_format;
    view_metal_format = candidate.view_metal_format;
    if (candidate.imported && layer == MacOSPopupCompositor::Layer::kPopup &&
        popup_requested) {
      id<MTLTexture> previous = popup_texture;
      popup_texture = candidate.popup;
      popup_texture_spare = previous;
    } else {
      popup_texture = candidate.popup;
    }
    popup_width = candidate.popup_width;
    popup_height = candidate.popup_height;
    popup_visible = candidate.popup_visible;
  }

  bool ComposeWithOptionalSource(MacOSPopupCompositor::Layer layer,
                                 void* source_surface,
                                 int source_width,
                                 int source_height) {
    @autoreleasepool {
      if (!EnsureDevice()) {
        return false;
      }
      IOSurfaceRef iosurface = reinterpret_cast<IOSurfaceRef>(source_surface);
      if (source_surface && layer == MacOSPopupCompositor::Layer::kView &&
          !popup_requested) {
        return CopyViewDirect(iosurface, source_width, source_height);
      }
      if (!source_surface &&
          (!view_texture || view_width <= 0 || view_height <= 0)) {
        return false;
      }

      LayerCandidate candidate = CurrentLayerCandidate();
      if (source_surface && !PrepareSourceLayer(
                                layer, iosurface, source_width, source_height,
                                &candidate)) {
        return false;
      }
      if (!CandidateReady(candidate)) {
        return false;
      }

      const size_t output_index = SelectOutputSlotIndex(candidate.view);
      OutputSlot& published_slot = output_slots[output_index];
      OutputSlot candidate_output;
      OutputSlot* output = &published_slot;
      const bool replace_output = !OutputSlotMatches(
          published_slot, candidate.view_width, candidate.view_height,
          candidate.view_pixel_format, candidate.view_metal_format);
      if (replace_output) {
        if (!CreateOutputSlot(
                &candidate_output, candidate.view_width, candidate.view_height,
                candidate.view_pixel_format, candidate.view_metal_format)) {
          return false;
        }
        output = &candidate_output;
      }

      id<MTLCommandBuffer> command_buffer = [command_queue commandBuffer];
      if (!command_buffer) {
        return false;
      }
      id<MTLBlitCommandEncoder> blit = [command_buffer blitCommandEncoder];
      if (!blit) {
        return false;
      }
      EncodeSourceLayer(layer, candidate, blit);
      if (!EncodeComposite(
              blit, candidate.view, candidate.view_width, candidate.view_height,
              candidate.popup, candidate.popup_width, candidate.popup_height,
              candidate.popup_visible, *output)) {
        [blit endEncoding];
        return false;
      }
      [blit endEncoding];
      [command_buffer commit];
      [command_buffer waitUntilCompleted];
      if (command_buffer.status != MTLCommandBufferStatusCompleted) {
        return false;
      }

      PublishLayerCandidate(layer, candidate);
      if (replace_output) {
        SwapOutputSlot(published_slot, candidate_output);
      }
      output_surface = published_slot.surface.get();
      output_width = published_slot.width;
      output_height = published_slot.height;
      next_output_slot = (output_index + 1) % output_slots.size();
      return true;
    }
  }

  id<MTLDevice> device = nil;
  id<MTLCommandQueue> command_queue = nil;
  id<MTLTexture> view_texture = nil;
  id<MTLTexture> view_texture_spare = nil;
  id<MTLTexture> popup_texture = nil;
  id<MTLTexture> popup_texture_spare = nil;
  int view_width = 0;
  int view_height = 0;
  uint32_t view_pixel_format = 0;
  MTLPixelFormat view_metal_format = MTLPixelFormatInvalid;
  int popup_width = 0;
  int popup_height = 0;
  bool popup_requested = false;
  bool popup_visible = false;
  bool has_popup_rect = false;
  int popup_x_px = 0;
  int popup_y_px = 0;
  std::array<OutputSlot, kOutputRingDepth> output_slots;
  size_t next_output_slot = 0;
  IOSurfaceRef output_surface = nullptr;
  int output_width = 0;
  int output_height = 0;
};

MacOSPopupCompositor::MacOSPopupCompositor()
    : impl_(std::make_unique<Impl>()) {}

MacOSPopupCompositor::~MacOSPopupCompositor() = default;

void MacOSPopupCompositor::SetPopupVisible(bool visible) {
  impl_->popup_requested = visible;
  if (!visible) {
    impl_->popup_visible = false;
    impl_->has_popup_rect = false;
    impl_->popup_texture = nil;
    impl_->popup_texture_spare = nil;
    impl_->popup_width = 0;
    impl_->popup_height = 0;
  }
}

void MacOSPopupCompositor::SetPopupRectDip(int x,
                                           int y,
                                           int width,
                                           int height,
                                           double scale) {
  impl_->popup_x_px = ScaleDipToPixel(x, scale);
  impl_->popup_y_px = ScaleDipToPixel(y, scale);
  impl_->has_popup_rect = width > 0 && height > 0;
}

bool MacOSPopupCompositor::UpdateLayer(Layer layer,
                                       void* surface,
                                       int width,
                                       int height) {
  return impl_->ComposeWithOptionalSource(layer, surface, width, height);
}

bool MacOSPopupCompositor::ComposeCurrent() {
  return impl_->ComposeWithOptionalSource(Layer::kView, nullptr, 0, 0);
}

bool MacOSPopupCompositor::HasViewLayer() const {
  return impl_->view_texture != nil && impl_->view_width > 0 &&
         impl_->view_height > 0;
}

bool MacOSPopupCompositor::HasOutputFrame() const {
  return impl_->output_surface != nullptr && impl_->output_width > 0 &&
         impl_->output_height > 0;
}

void* MacOSPopupCompositor::OutputSurface() const {
  return impl_->output_surface;
}

int MacOSPopupCompositor::OutputWidth() const {
  return impl_->output_width;
}

int MacOSPopupCompositor::OutputHeight() const {
  return impl_->output_height;
}
