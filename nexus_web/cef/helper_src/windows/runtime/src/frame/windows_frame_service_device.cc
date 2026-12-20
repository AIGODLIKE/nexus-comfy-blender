#include "frame/windows_frame_service.h"

#include <utility>

#include "win/utf8.h"

using Microsoft::WRL::ComPtr;

namespace {

struct D3DDeviceCandidate {
  ComPtr<ID3D11Device> device;
  ComPtr<ID3D11Device1> device1;
  ComPtr<ID3D11DeviceContext> context;
  ComPtr<ID3D11Texture2D> texture;
  DXGI_ADAPTER_DESC1 adapter_desc{};
  HRESULT device_hr = E_FAIL;
  HRESULT open_hr = E_FAIL;
};

bool OpenTextureOnAdapter(IDXGIAdapter1* adapter,
                          HANDLE cef_handle,
                          D3DDeviceCandidate* candidate) {
  if (adapter == nullptr || candidate == nullptr) {
    return false;
  }
  adapter->GetDesc1(&candidate->adapter_desc);
  if ((candidate->adapter_desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) != 0) {
    return false;
  }
  D3D_FEATURE_LEVEL levels[] = {
      D3D_FEATURE_LEVEL_11_1,
      D3D_FEATURE_LEVEL_11_0,
      D3D_FEATURE_LEVEL_10_1,
      D3D_FEATURE_LEVEL_10_0,
  };
  D3D_FEATURE_LEVEL selected_level = D3D_FEATURE_LEVEL_11_0;
  candidate->device_hr = D3D11CreateDevice(
      adapter, D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0, levels,
      ARRAYSIZE(levels), D3D11_SDK_VERSION, &candidate->device,
      &selected_level, &candidate->context);
  UNREFERENCED_PARAMETER(selected_level);
  if (FAILED(candidate->device_hr) || !candidate->device ||
      !candidate->context) {
    return false;
  }
  candidate->device_hr = candidate->device.As(&candidate->device1);
  if (FAILED(candidate->device_hr) || !candidate->device1) {
    return false;
  }
  candidate->open_hr = candidate->device1->OpenSharedResource1(
      cef_handle, IID_PPV_ARGS(&candidate->texture));
  return SUCCEEDED(candidate->open_hr) && candidate->texture;
}

}  // namespace

bool WindowsFrameService::PrepareForD3DDeviceChange() {
  if (!d3d_device_) {
    return true;
  }
  bool owners_resolved = true;
  for (auto& item : surface_rings_) {
    // A staged replacement was built on the current D3D device and has never
    // been published, so it is always safe to discard before switching devices.
    DiscardSurfaceRingReplacement(&item.second);
    if (!ReleaseSurfaceRing(&item.second)) {
      owners_resolved = false;
    }
  }
  if (!owners_resolved) {
    return false;
  }
  for (auto& item : surface_rings_) {
    item.second.view_layer = LayerTexture();
    item.second.popup_layer = LayerTexture();
  }
  return true;
}

bool WindowsFrameService::OpenCefTexture(
    HANDLE cef_handle,
    ComPtr<ID3D11Texture2D>* cef_texture) {
  if (cef_handle == nullptr || cef_texture == nullptr) {
    diagnostics_.last_open_cef_hr = E_POINTER;
    return false;
  }
  cef_texture->Reset();
  if (d3d_device_ && d3d_device1_ && d3d_context_ &&
      SUCCEEDED(d3d_device_->GetDeviceRemovedReason())) {
    diagnostics_.last_open_cef_hr = d3d_device1_->OpenSharedResource1(
        cef_handle,
        IID_PPV_ARGS(cef_texture->ReleaseAndGetAddressOf()));
    if (SUCCEEDED(diagnostics_.last_open_cef_hr) && *cef_texture) {
      return true;
    }
    cef_texture->Reset();
  }

  ComPtr<IDXGIFactory1> factory;
  HRESULT hr = CreateDXGIFactory1(IID_PPV_ARGS(&factory));
  if (FAILED(hr)) {
    diagnostics_.last_d3d_device_hr = hr;
    diagnostics_.last_open_cef_hr = hr;
    return false;
  }
  for (UINT adapter_index = 0;; ++adapter_index) {
    ComPtr<IDXGIAdapter1> adapter;
    hr = factory->EnumAdapters1(adapter_index, &adapter);
    if (hr == DXGI_ERROR_NOT_FOUND) {
      diagnostics_.last_open_cef_hr = E_FAIL;
      return false;
    }
    if (FAILED(hr)) {
      diagnostics_.last_d3d_device_hr = hr;
      diagnostics_.last_open_cef_hr = hr;
      return false;
    }
    D3DDeviceCandidate candidate;
    if (!OpenTextureOnAdapter(adapter.Get(), cef_handle, &candidate)) {
      diagnostics_.last_d3d_device_hr = candidate.device_hr;
      diagnostics_.last_open_cef_hr = candidate.open_hr;
      continue;
    }
    if (!PrepareForD3DDeviceChange()) {
      diagnostics_.last_open_cef_hr = E_PENDING;
      return false;
    }
    d3d_context_ = std::move(candidate.context);
    d3d_device1_ = std::move(candidate.device1);
    d3d_device_ = std::move(candidate.device);
    *cef_texture = std::move(candidate.texture);
    diagnostics_.adapter_name = Narrow(candidate.adapter_desc.Description);
    diagnostics_.adapter_luid = candidate.adapter_desc.AdapterLuid;
    diagnostics_.last_d3d_device_hr = S_OK;
    diagnostics_.last_open_cef_hr = S_OK;
    return true;
  }
}
