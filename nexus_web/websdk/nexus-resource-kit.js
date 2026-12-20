/*
 * Nexus Resource Kit.
 *
 * Page-side comfort layer over window.acquireNexusWebUI(). Copy the packaged
 * websdk file into the page resource root and load it with a same-origin
 * relative <script> tag. It exposes
 * NexusResourceKit.attach(webui), which installs loadImage, loadImageBitmap,
 * and loadHDRBytes under webui.resource when possible.
 *
 * This is the single auto-attach entry point for the whole Resource IO
 * surface: if nexus-resource-io.js (and optionally nexus-resource-dom.js)
 * were loaded first as sibling <script> tags, attach() also builds a
 * `resourceIO` convenience API (pick/save/import events/DOM zero-code/
 * adapters -- see nexus-resource-io.js's own header) and installs it on the
 * returned object. Neither sibling file ever attaches to
 * window.acquireNexusWebUI() itself; only this file does, keeping one
 * auto-attach entry point regardless of how many websdk files are loaded.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(root);
  } else {
    root.NexusResourceKit = factory(root);
  }
}(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this), function (root) {
  'use strict';

  var VERSION = '0.1.0';
  var HDR_MIME = 'image/vnd.radiance';
  var DIAGNOSTIC_LIMIT = 64;

  function kitError(code, message, details) {
    var error = new Error(message || code);
    error.name = 'WebUIError';
    error.code = code;
    if (details && typeof details === 'object') {
      Object.keys(details).forEach(function (key) { error[key] = details[key]; });
    }
    return error;
  }

  function nowUnixMs() {
    return Date.now ? Date.now() : new Date().getTime();
  }

  function receiverDiagnostics() {
    if (!root || typeof root !== 'object') { return null; }
    var diagnostics = root.__nexusHostMessageDiagnostics;
    if (!diagnostics || typeof diagnostics !== 'object') {
      diagnostics = {
        decodeErrors: 0,
        handlerErrors: 0,
        queueDrops: 0,
        droppedMessages: 0,
        messages: []
      };
      root.__nexusHostMessageDiagnostics = diagnostics;
    }
    if (!Array.isArray(diagnostics.messages)) { diagnostics.messages = []; }
    return diagnostics;
  }

  function shortDigest(value) {
    var text = String(value || '');
    var hash = 2166136261;
    for (var i = 0; i < text.length; i += 1) {
      hash ^= text.charCodeAt(i);
      hash = Math.imul(hash, 16777619);
    }
    return (hash >>> 0).toString(16).padStart(8, '0').slice(0, 8);
  }

  function recordDiagnostic(kind, fields) {
    var diagnostics = receiverDiagnostics();
    if (!diagnostics) { return; }
    var payload = fields && typeof fields === 'object' ? fields : {};
    var ref = payload.ref && typeof payload.ref === 'object' ? payload.ref : null;
    var message = {
      source: 'receiver',
      direction: 'page_resource',
      kind: kind,
      atUnixMs: nowUnixMs()
    };
    Object.keys(payload).forEach(function (key) {
      if (key !== 'ref') { message[key] = payload[key]; }
    });
    if (ref) {
      message.resourceId = String(ref.resourceId || '');
      message.revision = Number(ref.revision || 0);
      message.mime = String(ref.mime || '');
      message.byteLength = Number(ref.byteLength || 0);
      message.resourceDigest = shortDigest([
        message.resourceId,
        message.revision,
        message.mime,
        message.byteLength,
        payload.stage || ''
      ].join('\u0000'));
    }
    diagnostics.messages.push(message);
    if (diagnostics.messages.length > DIAGNOSTIC_LIMIT) {
      diagnostics.messages.splice(0, diagnostics.messages.length - DIAGNOSTIC_LIMIT);
    }
  }

  function installSecurityPolicyDiagnostics() {
    if (!root || typeof root.addEventListener !== 'function' || root.__nexusResourceKitCspListenerInstalled) {
      return;
    }
    root.__nexusResourceKitCspListenerInstalled = true;
    root.addEventListener('securitypolicyviolation', function (event) {
      recordDiagnostic('resource_kit_csp_violation', {
        effectiveDirective: String(event && event.effectiveDirective || ''),
        violatedDirective: String(event && event.violatedDirective || ''),
        blockedURI: String(event && event.blockedURI || ''),
        disposition: String(event && event.disposition || '')
      });
    });
  }

  function refKey(ref) {
    return ref && ref.resourceId !== undefined && ref.resourceId !== null ? String(ref.resourceId) : '';
  }

  function refRevision(ref) {
    var revision = Number(ref && ref.revision);
    return Number.isFinite(revision) ? revision : 0;
  }

  function readyNumber(info, key) {
    var value = Number(info && info[key]);
    return Number.isFinite(value) ? value : 0;
  }

  function latestRefFor(cache, ref) {
    var key = refKey(ref);
    var cached = key ? cache[key] : null;
    if (cached && refRevision(cached) >= refRevision(ref)) { return cached; }
    return ref;
  }

  function rememberLatest(cache, ref) {
    var key = refKey(ref);
    var cached = key ? cache[key] : null;
    if (key && (!cached || refRevision(ref) >= refRevision(cached))) {
      cache[key] = ref;
    }
    return ref;
  }

  function asResourceRef(value) {
    if (value && typeof value === 'object' && value.resourceRef && typeof value.resourceRef === 'object') {
      return value.resourceRef;
    }
    if (value && typeof value === 'object') { return value; }
    throw kitError('invalid_params', 'Web resourceRef is required.');
  }

  function canonicalMime(value) {
    var mime = String(value || '').split(';', 1)[0].trim().toLowerCase();
    if (mime === 'image/hdr' || mime === 'image/x-radiance') { return HDR_MIME; }
    return mime;
  }

  function metaFromRef(ref, extra) {
    var meta = {
      resourceId: String(ref.resourceId || ''),
      kind: String(ref.kind || ''),
      mime: String(ref.mime || ''),
      byteLength: Number(ref.byteLength || 0),
      revision: Number(ref.revision || 0)
    };
    ['width', 'height', 'channels', 'format', 'colorSpace', 'publishSource', 'originalSourceError'].forEach(function (key) {
      if (ref[key] !== undefined) { meta[key] = ref[key]; }
    });
    if (extra && typeof extra === 'object') {
      Object.keys(extra).forEach(function (key) { meta[key] = extra[key]; });
    }
    return meta;
  }

  function assertImageRef(ref, allowHdr) {
    if (String(ref.kind || '') !== 'image') {
      throw kitError('invalid_params', 'Web resource must be an image.');
    }
    var mime = canonicalMime(ref.mime);
    if (mime === HDR_MIME && allowHdr) { return; }
    if (mime === HDR_MIME || mime.indexOf('image/') !== 0) {
      throw kitError('invalid_params', 'Web resource image MIME is unsupported.');
    }
  }

  function arrayBufferBytes(buffer) {
    if (buffer instanceof ArrayBuffer) { return new Uint8Array(buffer); }
    if (ArrayBuffer.isView(buffer)) {
      return new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
    }
    throw kitError('resource_not_available', 'Web resource bytes are not available.');
  }

  function requireRadianceHeader(buffer) {
    var bytes = arrayBufferBytes(buffer);
    var expected = '#?RADIANCE';
    if (bytes.length < expected.length) {
      throw kitError('invalid_params', 'Web HDR resource header is invalid.');
    }
    for (var i = 0; i < expected.length; i += 1) {
      if (bytes[i] !== expected.charCodeAt(i)) {
        throw kitError('invalid_params', 'Web HDR resource header is invalid.');
      }
    }
    var next = bytes[expected.length];
    if (next !== 10 && next !== 13) {
      throw kitError('invalid_params', 'Web HDR resource header is invalid.');
    }
  }

  function bufferToDataUrlWithBtoa(buffer, mime) {
    var bytes = arrayBufferBytes(buffer);
    var binary = '';
    for (var i = 0; i < bytes.length; i += 0x8000) {
      var chunk = bytes.subarray(i, Math.min(i + 0x8000, bytes.length));
      binary += String.fromCharCode.apply(null, Array.prototype.slice.call(chunk));
    }
    var encode = root && typeof root.btoa === 'function'
      ? root.btoa
      : (typeof btoa === 'function' ? btoa : null);
    if (!encode) { throw kitError('resource_not_available', 'Web image data URL support is unavailable.'); }
    return 'data:' + String(mime || 'application/octet-stream') + ';base64,' + encode(binary);
  }

  function bufferToDataUrl(buffer, mime) {
    if (root && typeof root.FileReader === 'function' && typeof root.Blob === 'function') {
      return new Promise(function (resolve, reject) {
        var reader = new root.FileReader();
        reader.onload = function () { resolve(String(reader.result || '')); };
        reader.onerror = function () {
          reject(kitError('resource_not_available', 'Web image data URL support is unavailable.'));
        };
        try {
          reader.readAsDataURL(new root.Blob([buffer], { type: String(mime || 'application/octet-stream') }));
        } catch (error) {
          reject(kitError('resource_not_available', 'Web image data URL support is unavailable.'));
        }
      });
    }
    return Promise.resolve().then(function () {
      return bufferToDataUrlWithBtoa(buffer, mime);
    });
  }

  function canvasExportable(image) {
    if (!root || !root.document || typeof root.document.createElement !== 'function') { return null; }
    try {
      var canvas = root.document.createElement('canvas');
      canvas.width = 1;
      canvas.height = 1;
      var context = canvas.getContext && canvas.getContext('2d');
      if (!context || !image) { return null; }
      context.drawImage(image, 0, 0, 1, 1);
      if (typeof canvas.toDataURL === 'function') { canvas.toDataURL('image/png'); }
      return true;
    } catch (error) {
      return false;
    }
  }

  function createImageFromBuffer(buffer, ref) {
    var mime = String(ref.mime || 'application/octet-stream');
    return new Promise(function (resolve, reject) {
      if (!root || typeof root.Image !== 'function') {
        reject(kitError('resource_not_available', 'Web Image constructor is unavailable.'));
        return;
      }
      var image = new root.Image();
      var objectUrl = '';
      var settled = false;
      var attemptedBlob = false;
      var currentTransport = '';
      function cleanup() {
        if (objectUrl && root.URL && typeof root.URL.revokeObjectURL === 'function') {
          root.URL.revokeObjectURL(objectUrl);
        }
        objectUrl = '';
      }
      function failPrepared() {
        if (!settled) {
          settled = true;
          cleanup();
          reject(kitError('resource_not_available', 'Web image could not be prepared.'));
        }
      }
      function failDecoded() {
        if (!settled) {
          settled = true;
          cleanup();
          reject(kitError('resource_not_available', 'Web image could not be decoded.'));
        }
      }
      function loadBlobUrl() {
        if (attemptedBlob) {
          failDecoded();
          return;
        }
        attemptedBlob = true;
        if (!root.Blob || !root.URL || typeof root.URL.createObjectURL !== 'function') {
          failDecoded();
          return;
        }
        try {
          objectUrl = root.URL.createObjectURL(new root.Blob([buffer], { type: mime }));
          currentTransport = 'blob';
          image.src = objectUrl;
        } catch (error) {
          failPrepared();
        }
      }
      function loadDataUrl() {
        bufferToDataUrl(buffer, mime).then(function (dataUrl) {
          if (settled) { return; }
          currentTransport = 'data_url';
          image.src = dataUrl;
        }, function () {
          loadBlobUrl();
        });
      }
      image.onload = function () {
        if (settled) { return; }
        settled = true;
        var exportable = canvasExportable(image);
        var transport = currentTransport || (objectUrl ? 'blob' : 'data_url');
        cleanup();
        resolve({ image: image, meta: { canvasExportable: exportable, transport: transport } });
      };
      image.onerror = function () {
        cleanup();
        if (currentTransport === 'data_url') {
          loadBlobUrl();
          return;
        }
        failDecoded();
      };
      image.crossOrigin = 'anonymous';
      loadDataUrl();
    });
  }

  function createBitmapFromBuffer(buffer, ref) {
    if (!root || typeof root.createImageBitmap !== 'function' || typeof root.Blob !== 'function') {
      throw kitError('resource_not_available', 'Web ImageBitmap support is unavailable.');
    }
    var blob = new root.Blob([buffer], { type: String(ref.mime || 'application/octet-stream') });
    return root.createImageBitmap(blob);
  }

  function createResourceKit(webui) {
    if (!webui || typeof webui !== 'object' || !webui.resource || typeof webui.resource !== 'object') {
      throw kitError('bridge_not_ready', 'Nexus WebUI resource bridge is unavailable.');
    }
    var latestRefs = Object.create(null);

    function withResync(resourceRef, stage, options, operation) {
      var inputRef = asResourceRef(resourceRef);
      var firstRef = latestRefFor(latestRefs, inputRef);
      recordDiagnostic('resource_kit_request', { stage: stage, ref: firstRef });
      return Promise.resolve().then(function () {
        return operation(firstRef).then(function (value) {
          rememberLatest(latestRefs, firstRef);
          return { value: value, ref: firstRef };
        });
      }).catch(function (error) {
        if (!error || error.code !== 'resync_required') { throw error; }
        var key = refKey(firstRef) || refKey(inputRef);
        if (!key || !webui.resource.info) { throw error; }
        recordDiagnostic('resource_kit_resync', { stage: stage, ref: firstRef });
        return webui.resource.info(key, options).then(function (info) {
          var refreshed = rememberLatest(latestRefs, asResourceRef(info));
          recordDiagnostic('resource_kit_retry', { stage: stage, ref: refreshed });
          return operation(refreshed).then(function (value) {
            rememberLatest(latestRefs, refreshed);
            return { value: value, ref: refreshed };
          });
        });
      });
    }

    function loadBytes(resourceRef, stage, options) {
      return withResync(resourceRef, stage, options, function (ref) {
        return webui.resource.arrayBuffer(ref, options);
      });
    }

    function loadHDRBytes(resourceRef, options) {
      return Promise.resolve().then(function () {
        var original = asResourceRef(resourceRef);
        assertImageRef(original, true);
        if (canonicalMime(original.mime) !== HDR_MIME) {
          throw kitError('invalid_params', 'Web HDR resource MIME is invalid.');
        }
        return loadBytes(original, 'loadHDRBytes', options).then(function (result) {
          assertImageRef(result.ref, true);
          if (canonicalMime(result.ref.mime) !== HDR_MIME) {
            throw kitError('invalid_params', 'Web HDR resource MIME is invalid.');
          }
          requireRadianceHeader(result.value);
          return {
            buffer: result.value,
            ref: result.ref,
            meta: metaFromRef(result.ref, { format: 'hdr' })
          };
        });
      });
    }

    function loadImage(resourceRef, options) {
      return Promise.resolve().then(function () {
        var original = asResourceRef(resourceRef);
        assertImageRef(original, false);
        return loadBytes(original, 'loadImage', options).then(function (result) {
          assertImageRef(result.ref, false);
          return createImageFromBuffer(result.value, result.ref).then(function (imageResult) {
            return {
              image: imageResult.image,
              ref: result.ref,
              meta: metaFromRef(result.ref, imageResult.meta)
            };
          });
        });
      });
    }

    function loadImageBitmap(resourceRef, options) {
      return Promise.resolve().then(function () {
        var original = asResourceRef(resourceRef);
        assertImageRef(original, false);
        return loadBytes(original, 'loadImageBitmap', options).then(function (result) {
          assertImageRef(result.ref, false);
          return Promise.resolve(createBitmapFromBuffer(result.value, result.ref)).then(function (bitmap) {
            return {
              bitmap: bitmap,
              ref: result.ref,
              meta: metaFromRef(result.ref, { transport: 'blob' })
            };
          });
        });
      });
    }

    return {
      loadImage: loadImage,
      loadImageBitmap: loadImageBitmap,
      loadHDRBytes: loadHDRBytes
    };
  }

  function installMethods(resource, kit) {
    try {
      resource.loadImage = function (resourceRef, options) { return kit.loadImage(resourceRef, options); };
      resource.loadImageBitmap = function (resourceRef, options) { return kit.loadImageBitmap(resourceRef, options); };
      resource.loadHDRBytes = function (resourceRef, options) { return kit.loadHDRBytes(resourceRef, options); };
    } catch (error) {
      return false;
    }
    try {
      resource.__nexusResourceKitVersion = VERSION;
    } catch (error) {
      // Method installation is the contract; the version marker is diagnostic.
    }
    return typeof resource.loadImage === 'function' &&
      typeof resource.loadImageBitmap === 'function' &&
      typeof resource.loadHDRBytes === 'function';
  }

  function wrapperFor(webui, kit) {
    var wrapped = {};
    Object.keys(webui).forEach(function (key) { wrapped[key] = webui[key]; });
    wrapped.resource = {};
    Object.keys(webui.resource).forEach(function (key) { wrapped.resource[key] = webui.resource[key]; });
    installMethods(wrapped.resource, kit);
    return wrapped;
  }

  function installResourceIO(target) {
    var factory = root && root.NexusResourceIO;
    if (!factory || typeof factory.createResourceIO !== 'function') { return; }
    try {
      target.resourceIO = factory.createResourceIO(target);
    } catch (error) {
      recordDiagnostic('resource_kit_resource_io_failed', {
        version: VERSION,
        errorCode: error && error.code ? String(error.code) : 'unknown'
      });
    }
  }

  function attach(webui) {
    var kit = createResourceKit(webui);
    var target = installMethods(webui.resource, kit) ? webui : wrapperFor(webui, kit);
    installSecurityPolicyDiagnostics();
    installResourceIO(target);
    recordDiagnostic('resource_kit_attached', {
      version: VERSION,
      attachMode: target === webui ? 'in_place' : 'wrapper'
    });
    if (webui && typeof webui.ready === 'function') {
      webui.ready().then(function (info) {
        recordDiagnostic('resource_kit_ready', {
          version: VERSION,
          protocolVersion: readyNumber(info, 'protocolVersion'),
          wireRevision: readyNumber(info, 'wireRevision'),
          readyFeatures: info && Array.isArray(info.features) ? info.features.slice() : []
        });
      }, function (error) {
        recordDiagnostic('resource_kit_ready_failed', {
          version: VERSION,
          errorCode: error && error.code ? String(error.code) : 'unknown'
        });
      });
    }
    return target;
  }

  if (root && typeof root === 'object') {
    root.NEXUS_RESOURCE_KIT_VERSION = VERSION;
  }

  if (root && typeof root.acquireNexusWebUI === 'function' && !root.__nexusResourceKitAutoAttached) {
    try {
      var originalAcquire = root.acquireNexusWebUI;
      var originalWebUI = originalAcquire();
      var attached = attach(originalWebUI);
      root.__nexusResourceKitAutoAttached = attached;
      if (attached !== originalWebUI) {
        root.acquireNexusWebUI = function () { return attached; };
      }
    } catch (error) {
      recordDiagnostic('resource_kit_attach_failed', {
        version: VERSION,
        errorCode: error && error.code ? String(error.code) : 'unknown'
      });
    }
  }

  return {
    NEXUS_RESOURCE_KIT_VERSION: VERSION,
    version: VERSION,
    attach: attach,
    createResourceKit: createResourceKit
  };
}));
