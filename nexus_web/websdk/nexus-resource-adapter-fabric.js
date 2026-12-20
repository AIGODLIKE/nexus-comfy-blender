/*
 * Nexus Resource Adapter: Fabric.js (protocol example).
 *
 * Optional, independent adapter demonstrating the third-party/complex-
 * component adapter protocol consumed by resourceIO.registerAdapter() (see
 * nexus-resource-io.js's header). This file is NOT auto-registered and not
 * part of the core kit's auto-attach chain -- a plugin author who embeds a
 * Fabric.js canvas editor loads this file with its own <script> tag (after
 * Fabric.js itself) and opts in explicitly:
 *
 *   webui.resourceIO.registerAdapter(
 *     NexusResourceAdapterFabric.create({ canvas: myFabricCanvasInstance })
 *   );
 *
 * Adapted library: fabric.js (http://fabricjs.com), targeting the 5.x/6.x
 * object API (fabric.Image.fromURL / fabric.FabricImage.fromURL,
 * fabric.Textbox, canvas.add,
 * canvas.requestRenderAll). If a fabric.js major version changes those entry
 * points, update ADAPTED_LIBRARY_VERSION_RANGE and the calls below to match.
 * fabric.js itself is never bundled or required here -- see fabricNamespace()
 * -- this file loads fine even when fabric.js is absent; canHandle() then
 * just always returns false.
 *
 * Why a dedicated adapter instead of the built-in <canvas> pixel adapter:
 * Fabric keeps its own object model (selectable/movable/undoable shapes) on
 * top of the canvas; drawing raw pixels via drawImage would bypass that
 * model entirely. This adapter instead calls Fabric's own public API to
 * insert real objects -- "complex components should go through their own
 * API, not be force-fit into a generic pixel/File strategy" (Resource IO
 * adapter spec).
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(root);
  } else {
    root.NexusResourceAdapterFabric = factory(root);
  }
}(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this), function (root) {
  'use strict';

  var VERSION = '0.1.0';
  var ADAPTED_LIBRARY = 'fabric';
  var ADAPTED_LIBRARY_VERSION_RANGE = '^5.0.0 || ^6.0.0';
  var DEFAULT_ID = 'nexus.adapter.fabric';
  var DEFAULT_PRIORITY = 60;

  function fabricNamespace() {
    return root && root.fabric;
  }

  function isInside(host, element) {
    if (!host || !element) { return false; }
    if (element === host) { return true; }
    return typeof host.contains === 'function' && host.contains(element);
  }

  // Fabric keeps two stacked <canvas> elements (lower/upper) per instance,
  // wrapped in a container div; matching any of the three is how canHandle
  // recognizes "this drop landed on my editor".
  function ownsElement(canvasInstance, element) {
    if (!canvasInstance || !element) { return false; }
    return element === canvasInstance.lowerCanvasEl
      || element === canvasInstance.upperCanvasEl
      || isInside(canvasInstance.wrapperEl, element);
  }

  function toFabricPoint(canvasInstance, fabricLib, ctx) {
    var anchor = canvasInstance.upperCanvasEl || canvasInstance.lowerCanvasEl;
    var local = ctx.localPoint(anchor);
    // localPoint is in backing pixels. Fabric's viewport is in logical pixels.
    var viewportPoint = new fabricLib.Point(
      local.x * canvasInstance.getWidth() / anchor.width,
      local.y * canvasInstance.getHeight() / anchor.height
    );
    return fabricLib.util.transformPoint(viewportPoint, fabricLib.util.invertTransform(canvasInstance.viewportTransform));
  }

  function fabricImageFactory(fabricLib) {
    return fabricLib && (fabricLib.FabricImage || fabricLib.Image);
  }

  function addImageAt(canvasInstance, fabricLib, image, point) {
    var imageFactory = fabricImageFactory(fabricLib);
    if (!imageFactory || typeof imageFactory.fromURL !== 'function') { return Promise.resolve(); }
    return new Promise(function (resolve, reject) {
      function place(fabricImage) {
        if (!fabricImage) { resolve(); return; }
        fabricImage.set({ left: point.x, top: point.y, originX: 'center', originY: 'center' });
        canvasInstance.add(fabricImage);
        resolve();
      }
      // Fabric 6 renamed Image to FabricImage and returns a Promise. Fabric 5
      // exposes Image and requires the callback as its second argument.
      var maybePromise = imageFactory === fabricLib.FabricImage
        ? imageFactory.fromURL(image.src)
        : imageFactory.fromURL(image.src, place);
      if (maybePromise && typeof maybePromise.then === 'function') { maybePromise.then(place, reject); }
    });
  }

  function addTextAt(canvasInstance, fabricLib, text, point) {
    if (!fabricLib.Textbox) { return; }
    var textbox = new fabricLib.Textbox(text, { left: point.x, top: point.y, originX: 'center', originY: 'center' });
    canvasInstance.add(textbox);
  }

  function create(options) {
    options = options || {};
    var canvasInstance = options.canvas;
    var fabricLib = options.fabric || fabricNamespace();
    var id = options.id || DEFAULT_ID;

    function canHandle(ctx) {
      return !!(canvasInstance && fabricLib && ownsElement(canvasInstance, ctx.element));
    }

    function importContent(ctx) {
      if (!canvasInstance || !fabricLib) { return Promise.resolve(); }
      var point = toFabricPoint(canvasInstance, fabricLib, ctx);
      var placedImages = ctx.importEvent.images.map(function (entry) {
        return addImageAt(canvasInstance, fabricLib, entry.image, point);
      });
      ctx.importEvent.texts.forEach(function (entry) { addTextAt(canvasInstance, fabricLib, entry.text, point); });
      return Promise.all(placedImages).then(function () {
        if (typeof canvasInstance.requestRenderAll === 'function') { canvasInstance.requestRenderAll(); }
      });
    }

    function exportContent() {
      if (!canvasInstance || typeof canvasInstance.getElement !== 'function') {
        return Promise.reject(new Error('Fabric adapter export requires a live canvas instance.'));
      }
      var element = canvasInstance.getElement();
      return new Promise(function (resolve, reject) {
        if (typeof element.toBlob !== 'function') { reject(new Error('Canvas element does not support toBlob.')); return; }
        element.toBlob(function (blob) {
          if (!blob) { reject(new Error('Fabric canvas could not be exported.')); return; }
          resolve({ blob: blob, mime: blob.type || 'image/png' });
        }, 'image/png');
      });
    }

    return {
      id: id,
      priority: typeof options.priority === 'number' ? options.priority : DEFAULT_PRIORITY,
      canHandle: canHandle,
      import: importContent,
      export: exportContent
    };
  }

  return {
    NEXUS_RESOURCE_ADAPTER_FABRIC_VERSION: VERSION,
    version: VERSION,
    ADAPTED_LIBRARY: ADAPTED_LIBRARY,
    ADAPTED_LIBRARY_VERSION_RANGE: ADAPTED_LIBRARY_VERSION_RANGE,
    create: create
  };
}));
