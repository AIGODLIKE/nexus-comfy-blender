// Shim for extensions/core/load3d/load3dHost.ts
console.warn('[ComfyUI Notice] "extensions/core/load3d/load3dHost.js" is an internal module, not part of the public API. Future updates may break this import.');
export const load3dHost = window.comfyAPI.load3dHost.load3dHost;
export const adaptNexusLoad3d = window.comfyAPI.load3dHost.adaptNexusLoad3d;
export const exportLoad3dModel = window.comfyAPI.load3dHost.exportLoad3dModel;
