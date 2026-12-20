/* Unified image/text/binary imports, pick/save helpers and receipts over the bridge.
 * Load same-origin scripts in this order: IO, optional DOM, then kit (the attach entry point).
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(root);
  } else {
    root.NexusResourceIO = factory(root);
  }
}(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this), function (root) {
  'use strict';

  var VERSION = '0.1.1';
  var READ_CONCURRENCY = 4;
  var UPLOAD_CONCURRENCY = 3;
  var RECEIPT_DEBOUNCE_MS = 100;
  var RECEIPT_LIMITS = {"records":128,"itemIds":256,"bytes":32768,"depth":10,"values":1024};
  var MAX_COMMIT_ITEMS = 64;

  function ioError(code, message, details) {
    var error = new Error(message || code);
    error.name = 'WebUIError';
    error.code = code;
    if (details && typeof details === 'object') {
      Object.keys(details).forEach(function (key) { error[key] = details[key]; });
    }
    return error;
  }

  function nowUnixMs() { return Date.now ? Date.now() : new Date().getTime(); }

  function diagnosticsStore() {
    if (!root || typeof root !== 'object') { return null; }
    var store = root.__nexusHostMessageDiagnostics;
    if (!store || typeof store !== 'object') {
      store = { decodeErrors: 0, handlerErrors: 0, queueDrops: 0, droppedMessages: 0, messages: [] };
      root.__nexusHostMessageDiagnostics = store;
    }
    if (!Array.isArray(store.messages)) { store.messages = []; }
    return store;
  }

  function recordDiagnostic(kind, fields) {
    var store = diagnosticsStore();
    if (!store) { return; }
    var message = { source: 'receiver', direction: 'page_resource_io', kind: kind, atUnixMs: nowUnixMs() };
    var payload = fields && typeof fields === 'object' ? fields : {};
    Object.keys(payload).forEach(function (key) { message[key] = payload[key]; });
    store.messages.push(message);
    if (store.messages.length > 64) { store.messages.splice(0, store.messages.length - 64); }
  }

  function isFn(value) { return typeof value === 'function'; }
  function assign2(target, source) {
    if (source && typeof source === 'object') {
      Object.keys(source).forEach(function (key) { target[key] = source[key]; });
    }
    return target;
  }

  function removeListener(list, handler) {
    var index = list.indexOf(handler);
    if (index >= 0) { list.splice(index, 1); }
  }

  function throttledMap(items, limit, worker) {
    var results = new Array(items.length);
    var index = 0;
    function next() {
      if (index >= items.length) { return Promise.resolve(); }
      var current = index;
      index += 1;
      return Promise.resolve().then(function () {
        return worker(items[current], current);
      }).then(function (value) {
        results[current] = value;
        return next();
      });
    }
    var lanes = [];
    var laneCount = Math.max(1, Math.min(limit, items.length));
    for (var i = 0; i < laneCount; i += 1) { lanes.push(next()); }
    return Promise.all(lanes).then(function () { return results; });
  }

  var localIdCounter = 0;
  function newLocalId(prefix) {
    localIdCounter += 1;
    return prefix + '_' + nowUnixMs().toString(36) + '_' + localIdCounter.toString(36);
  }

  function arrayBufferBytes(buffer) {
    if (buffer instanceof ArrayBuffer) { return new Uint8Array(buffer); }
    if (buffer && ArrayBuffer.isView(buffer)) {
      return new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
    }
    return new Uint8Array(0);
  }

  function decodeUtf8(buffer) {
    var bytes = arrayBufferBytes(buffer);
    if (root && typeof root.TextDecoder === 'function') {
      return new root.TextDecoder('utf-8').decode(bytes);
    }
    var binary = '';
    for (var i = 0; i < bytes.length; i += 1) { binary += String.fromCharCode(bytes[i]); }
    try { return decodeURIComponent(escape(binary)); } catch (error) { return binary; }
  }

  function encodeUtf8(text) {
    var value = text == null ? '' : String(text);
    if (root && typeof root.TextEncoder === 'function') { return new root.TextEncoder().encode(value); }
    var utf8 = unescape(encodeURIComponent(value));
    var bytes = new Uint8Array(utf8.length);
    for (var i = 0; i < utf8.length; i += 1) { bytes[i] = utf8.charCodeAt(i); }
    return bytes;
  }

  var MIME_FILTER_GLOBS = {"*":"*","*/*":"*","*.*":"*",".*":"*","application/octet-stream":"*","image/*":["*.png","*.jpg","*.jpeg","*.gif","*.webp"],"text/plain":["*.txt","*.text"],"image/png":["*.png"],"image/jpeg":["*.jpg","*.jpeg"],"image/webp":["*.webp"],"image/gif":["*.gif"],"image/svg+xml":["*.svg"],"application/json":["*.json"],"text/csv":["*.csv"],"text/markdown":["*.md"],"text/css":["*.css"],"image/vnd.radiance":["*.hdr"],"application/vnd.excalidraw+json":["*.excalidraw"],"image/hdr":["*.hdr"],"image/jpg":["*.jpg","*.jpeg"],"image/x-radiance":["*.hdr"]};

  function globsForAcceptToken(token) {
    if (Object.prototype.hasOwnProperty.call(MIME_FILTER_GLOBS, token)) { return MIME_FILTER_GLOBS[token]; }
    if (token.charAt(0) === '.') { return token.length > 1 ? ['*' + token] : []; }
    var slash = token.indexOf('/');
    if (slash >= 0) {
      var subtype = token.slice(slash + 1);
      return slash > 0 && /^[a-z0-9][a-z0-9-]*$/.test(subtype) && subtype.indexOf('x-') !== 0 ? ['*.' + subtype] : '*';
    }
    var ext = token.replace(/^\*+\.?/, '');
    return ext ? ['*.' + ext] : (/^\*+$/.test(token) ? '*' : []);
  }

  // Display hint for the native file dialog only; host resource_io.imports.accept enforces policy.
  function globFromAccept(accept, fallback) {
    if (!accept) { return fallback ? globFromAccept(fallback) : '*'; }
    var list = (Array.isArray(accept) ? accept : String(accept).split(/[,;]+/))
      .map(function (token) { return String(token || '').trim().toLowerCase(); }).filter(Boolean);
    if (!list.length) { return fallback ? globFromAccept(fallback) : '*'; }
    var parts = [];
    for (var i = 0; i < list.length; i += 1) {
      var matched = globsForAcceptToken(list[i]);
      if (matched === '*') { return '*'; }
      matched.forEach(function (glob) { if (parts.indexOf(glob) < 0) { parts.push(glob); } });
    }
    return parts.join(';') || '*';
  }

  function callOperation(resourceOps, name, args, onEnvelope) {
    if (!isFn(resourceOps[name])) {
      return Promise.reject(ioError('unsupported_feature', 'WebUI resource.' + name + ' is not available.'));
    }
    return Promise.resolve(resourceOps[name](...args)).then(function (envelope) {
      if (onEnvelope) { onEnvelope(envelope); }
      if (envelope && typeof envelope === 'object' && Object.prototype.hasOwnProperty.call(envelope, 'result')) {
        return envelope.result === undefined ? null : envelope.result;
      }
      return envelope;
    });
  }

  function selectionOptions(options) {
    options = options || {};
    return { initialPath: options.initialPath || null, timeoutMs: options.timeoutMs };
  }

  function withSaveSelection(resourceOps, name, options, save) {
    var operationId = '';
    return callOperation(resourceOps, name, [options], function (envelope) {
      operationId = envelope && envelope.operationId || '';
    }).then(function (picked) {
      if (picked && picked.destinationRef && !isFn(resourceOps.upload)) {
        throw ioError('unsupported_feature', 'WebUI resource.upload is not available.');
      }
      return save(picked);
    }).catch(function (error) {
      if (!operationId) { throw error; }
      return Promise.resolve().then(function () { return resourceOps.cancelOperation(operationId); }).catch(function (cleanupError) {
        recordDiagnostic('resource_io_save_cleanup_failed', { errorCode: (cleanupError && cleanupError.code) || 'unknown' });
      }).then(function () { throw error; });
    });
  }

  function viewportSize() {
    var doc = root && root.document;
    var width = (root && root.innerWidth) || (doc && doc.documentElement && doc.documentElement.clientWidth) || 0;
    var height = (root && root.innerHeight) || (doc && doc.documentElement && doc.documentElement.clientHeight) || 0;
    return { width: width, height: height };
  }

  // Fallback rule (spec): missing / invalid / out-of-bounds clientPoint all
  // fall back to the viewport center so adapters always have a usable point.
  function placementFor(clientPoint) {
    var size = viewportSize();
    var viewportCenter = { x: size.width / 2, y: size.height / 2 };
    var reason = null;
    var point = clientPoint;
    if (!point || typeof point.x !== 'number' || typeof point.y !== 'number' || !isFinite(point.x) || !isFinite(point.y)) {
      reason = point ? 'invalid' : 'missing';
      point = null;
    } else if (size.width > 0 && size.height > 0 && (point.x < 0 || point.y < 0 || point.x > size.width || point.y > size.height)) {
      reason = 'out_of_bounds';
    }
    return {
      coordinateSpace: 'css',
      clientPoint: clientPoint || null,
      viewportCenter: viewportCenter,
      fallbackPoint: reason ? viewportCenter : point,
      fallbackReason: reason
    };
  }

  // Compute targetElement locally: only explicit import markers or bare canvases
  // accept the hit-tested point. Never modify arbitrary page structure.
  function hitTestElement(point) {
    var doc = root && root.document;
    if (!doc || typeof doc.elementFromPoint !== 'function' || !point) { return null; }
    var hit;
    try { hit = doc.elementFromPoint(point.x, point.y); } catch (error) { return null; }
    if (!hit || typeof hit.closest !== 'function') { return null; }
    return hit.closest('[data-nexus-import],canvas');
  }

  function classifyAndRead(resourceOps, files) {
    var images = [];
    var texts = [];
    var binaries = [];
    var rejectedExtra = [];
    var receiptEntries = [];
    return throttledMap(files, READ_CONCURRENCY, function (item, index) {
      var kind = item && item.resourceRef && item.resourceRef.kind;
      var itemId = item && item.itemId;
      if (kind === 'image' && isFn(resourceOps.loadImage)) {
        return resourceOps.loadImage(item.resourceRef).then(function (loaded) {
          images[index] = { item: item, image: loaded.image, ref: loaded.ref, meta: loaded.meta };
          receiptEntries.push({ itemId: itemId, ok: true });
        }, function (error) {
          rejectedExtra.push({ name: item.name, code: 'decode_failed', message: (error && error.message) || 'Image could not be decoded.' });
          receiptEntries.push({ itemId: itemId, ok: false, message: 'decode_failed', error: (error && error.code) || 'decode_failed' });
        });
      }
      if (kind === 'text' && isFn(resourceOps.arrayBuffer)) {
        return resourceOps.arrayBuffer(item.resourceRef).then(function (buffer) {
          texts[index] = { item: item, text: decodeUtf8(buffer), ref: item.resourceRef };
          receiptEntries.push({ itemId: itemId, ok: true });
        }, function (error) {
          rejectedExtra.push({ name: item.name, code: 'decode_failed', message: (error && error.message) || 'Text could not be read.' });
          receiptEntries.push({ itemId: itemId, ok: false, message: 'decode_failed', error: (error && error.code) || 'decode_failed' });
        });
      }
      // Binary entries are lazy metadata. Keep their host resource leased until
      // the page explicitly releases it or the bounded import lease expires.
      binaries.push({ item: item, ref: item.resourceRef });
      return null;
    }).then(function () {
      return { images: images.filter(Boolean), texts: texts.filter(Boolean), binaries: binaries, rejectedExtra: rejectedExtra, receiptEntries: receiptEntries };
    });
  }

  function buildImportEvent(resourceOps, raw, defaultSource) {
    raw = raw && typeof raw === 'object' ? raw : {};
    var files = Array.isArray(raw.files) ? raw.files : [];
    var rejected = Array.isArray(raw.rejected) ? raw.rejected.slice() : [];
    var placement = placementFor(raw.clientPoint);
    var importId = raw.importId || null;
    return classifyAndRead(resourceOps, files).then(function (classified) {
      var event = {
        importId: importId,
        traceId: importId || newLocalId('trace'),
        source: raw.source || defaultSource || 'drop',
        point: placement.fallbackPoint,
        placement: placement,
        files: files,
        images: classified.images,
        texts: classified.texts,
        binaries: classified.binaries,
        rejected: rejected.concat(classified.rejectedExtra),
        targetElement: null,
        raw: raw
      };
      return { event: event, receiptEntries: classified.receiptEntries };
    });
  }

  function receiptMessageFits(webui, records) {
    // Budget the actual identity and the bridge's existing 64-character request-id headroom.
    var message = {
      protocolVersion: 1, messageType: 'request', requestId: 'req_' + 'x'.repeat(60),
      sessionId: webui.__nexusSessionId || '', documentId: webui.__nexusDocumentId || '',
      channel: 'resource', method: 'resource.reportImport', records: records
    };
    // Fixed shape: depth 4; nine envelope values; eight per record, plus its itemIds strings.
    var values = 9 + records.reduce(function (total, record) { return total + 8 + record.itemIds.length; }, 0);
    return records.length <= RECEIPT_LIMITS.records && RECEIPT_LIMITS.depth >= 4 && values <= RECEIPT_LIMITS.values &&
      unescape(encodeURIComponent(JSON.stringify(message))).length <= RECEIPT_LIMITS.bytes;
  }

  function createReceiptQueue(webui) {
    var pending = [];
    var timer = null;
    var sending = false;
    function failed(error) {
      sending = false;
      // Retain unconfirmed entries until the next import/disposal flush.
      recordDiagnostic('resource_io_report_import_failed', { errorCode: (error && error.code) || 'unknown' });
    }
    function flush() {
      timer = null;
      if (sending || !pending.length) { return; }
      var resourceOps = webui.resource || {};
      if (!isFn(resourceOps.reportImport)) { return; }
      var records = [];
      for (var consumed = 0; consumed < pending.length; consumed += 1) {
        var entry = pending[consumed];
        var matching = records.find(function (record) {
          return record.importId === entry.importId && record.traceId === entry.traceId &&
            record.receipt === entry.receipt && record.ok === entry.ok &&
            record.message === entry.message && record.error === entry.error &&
            record.itemIds.length < RECEIPT_LIMITS.itemIds;
        });
        if (matching) { matching.itemIds.push(entry.itemIds[0]); }
        else { records.push(Object.assign({}, entry, { itemIds: entry.itemIds.slice() })); }
        if (!receiptMessageFits(webui, records)) {
          if (matching) { matching.itemIds.pop(); } else { records.pop(); }
          break;
        }
      }
      if (!consumed) { failed({ code: 'payload_too_large' }); return; }
      sending = true;
      Promise.resolve().then(function () { return resourceOps.reportImport(records); }).then(function () {
        pending.splice(0, consumed);
        sending = false;
        flush();
      }, failed);
    }
    function queueEvent(event, receiptEntries) {
      (receiptEntries || []).forEach(function (entry) {
        if (!entry || !entry.itemId) { return; }
        pending.push({
          importId: event.importId || '',
          traceId: event.traceId || event.importId || '',
          receipt: entry.ok ? 'resource_loaded' : 'failed',
          itemIds: [entry.itemId],
          ok: entry.ok !== false,
          message: entry.message || null,
          error: entry.error || null
        });
      });
      if (timer === null && !sending && pending.length) { timer = root.setTimeout(flush, RECEIPT_DEBOUNCE_MS); }
    }
    function flushNow() {
      if (timer !== null) { root.clearTimeout(timer); timer = null; }
      flush();
    }
    return { queueEvent: queueEvent, flushNow: flushNow };
  }

  function saveResultFromOutcome(outcome, cancelled) {
    if (cancelled || (outcome && outcome.cancelled === true)) {
      return { ok: false, cancelled: true, fileName: null, byteLength: null, code: null, message: 'cancelled' };
    }
    return {
      ok: !!(outcome && outcome.ok),
      cancelled: false,
      fileName: (outcome && outcome.fileName) || null,
      byteLength: (outcome && outcome.byteLength != null) ? outcome.byteLength : null,
      code: (outcome && outcome.code) || null,
      message: (outcome && outcome.message) || ''
    };
  }

  function createResourceIO(webui, options) {
    if (!webui || typeof webui !== 'object' || !webui.resource) {
      throw ioError('bridge_not_ready', 'Nexus WebUI resource bridge is unavailable.');
    }
    if (webui.__nexusResourceIOInstance) { return webui.__nexusResourceIOInstance; }
    options = options || {};
    var resourceOps = webui.resource;
    var listeners = { onImport: [], onFiles: [], onImages: [], onText: [] };
    var receiptQueue = createReceiptQueue(webui);
    var domExtension = null;
    var subscriptionHandle = null;
    var subscriptionPromise = null;
    var disposed = false;

    function safeCall(handler, event, meta) {
      if (disposed) { return; }
      try {
        handler(event, assign2({}, meta));
      } catch (error) {
        recordDiagnostic('resource_io_listener_failed', { errorCode: (error && error.code) || 'unknown' });
      }
    }

    function deliver(event, receiptEntries, meta, targeted) {
      receiptQueue.queueEvent(event, receiptEntries);
      if (disposed) { receiptQueue.flushNow(); return null; }
      listeners.onImport.slice().forEach(function (handler) { safeCall(handler, event, meta); });
      if (event.files.length) { listeners.onFiles.slice().forEach(function (handler) { safeCall(handler, event, meta); }); }
      if (event.images.length) { listeners.onImages.slice().forEach(function (handler) { safeCall(handler, event, meta); }); }
      if (event.texts.length) { listeners.onText.slice().forEach(function (handler) { safeCall(handler, event, meta); }); }
      if (!disposed && !targeted && domExtension && isFn(domExtension.dispatch) && event.targetElement) {
        Promise.resolve(domExtension.dispatch({ element: event.targetElement, event: event, webui: webui })).then(null, function (error) {
          recordDiagnostic('resource_io_dom_dispatch_failed', { errorCode: (error && error.code) || 'unknown' });
        });
      }
      return disposed ? null : event;
    }

    function deliverFromRaw(raw, defaultSource, meta, targeted) {
      if (disposed) { return Promise.resolve(null); }
      return buildImportEvent(resourceOps, raw, defaultSource).then(function (built) {
        if (!disposed) { built.event.targetElement = hitTestElement(built.event.point); }
        return deliver(built.event, built.receiptEntries, meta, targeted);
      });
    }

    function ensureSubscribed() {
      if (disposed) { return Promise.resolve(null); }
      if (subscriptionPromise) { return subscriptionPromise; }
      var ready = webui.externalFiles && isFn(webui.externalFiles.onImport)
        ? Promise.resolve()
        : Promise.reject(ioError('unsupported_feature', 'WebUI externalFiles.onImport is not available.'));
      subscriptionPromise = ready.then(function () {
        if (disposed) { return null; }
        return webui.externalFiles.onImport(function (payload, meta) {
          deliverFromRaw(payload, payload && payload.source, assign2({}, meta));
        });
      }).then(function (handle) {
        if (disposed && handle && isFn(handle.release)) { return Promise.resolve(handle.release()).then(function () { return handle; }); }
        if (!disposed) { subscriptionHandle = handle; }
        return handle;
      }, function (error) {
        subscriptionPromise = null;
        throw error;
      });
      return subscriptionPromise;
    }

    function subscribe(kind, handler) {
      if (!isFn(handler)) { return Promise.reject(ioError('invalid_params', 'A handler function is required.')); }
      return ensureSubscribed().then(function () {
        if (!disposed) { listeners[kind].push(handler); }
        var released = disposed;
        var handle = {
          release: function () {
            if (!released) { released = true; removeListener(listeners[kind], handler); }
            return Promise.resolve({ unsubscribed: true });
          }
        };
        handle.unsubscribe = handle.release;
        return handle;
      });
    }

    function runPick(kind, pickOptions, targeted) {
      var directory = kind === 'directory';
      var params = selectionOptions(pickOptions);
      if (!directory) {
        params.filterGlob = globFromAccept(pickOptions && pickOptions.accept, kind === 'files' ? '' : 'image/*');
        if (pickOptions && pickOptions.multiple !== undefined) { params.multiple = pickOptions.multiple; }
      }
      return callOperation(resourceOps, directory ? 'importDirectory' : 'pickFiles', [params]).then(function (result) {
        if (result && result.cancelled) { return null; }
        return deliverFromRaw(result, directory ? 'import_directory' : 'pick_files', {
          name: 'nexus.external_files.import', subscriptionId: null, dropped: false
        }, targeted);
      });
    }

    function pickFiles(pickOptions) { return runPick('files', pickOptions); }
    function pickImages(pickOptions) { return runPick('images', pickOptions); }
    function importDirectory(pickOptions) { return runPick('directory', pickOptions); }

    function pickSaveDirectory(pickOptions) {
      return callOperation(resourceOps, 'pickSaveDirectory', [selectionOptions(pickOptions)]);
    }

    function saveFile(bytes, saveOptions) {
      saveOptions = saveOptions || {};
      return withSaveSelection(resourceOps, 'pickSaveTarget', assign2(selectionOptions(saveOptions), {
        filterGlob: globFromAccept(saveOptions.accept),
        suggestedName: saveOptions.name || null
      }), function (picked) {
        if (!picked || picked.cancelled || !picked.destinationRef) { return saveResultFromOutcome(null, true); }
        return resourceOps.upload(bytes, { mime: saveOptions.mime, timeoutMs: saveOptions.timeoutMs }).then(function (uploaded) {
          var item = {
            destinationId: picked.destinationRef.destinationId,
            resourceId: uploaded.resourceId,
            suggestedName: saveOptions.name || null,
            onConflict: saveOptions.onConflict || 'confirm'
          };
          return callOperation(resourceOps, 'commitSaveResource', [item, { timeoutMs: saveOptions.timeoutMs }]);
        }).then(function (outcome) { return saveResultFromOutcome(outcome, false); });
      });
    }

    function saveFiles(items, saveOptions) {
      saveOptions = saveOptions || {};
      if (!items || !items.length) { return Promise.reject(ioError('invalid_params', 'saveFiles requires at least one item.')); }
      if (items.length > MAX_COMMIT_ITEMS) {
        return Promise.reject(ioError('invalid_params', 'saveFiles supports at most ' + MAX_COMMIT_ITEMS + ' items per call.'));
      }
      return withSaveSelection(resourceOps, 'pickSaveDirectory', selectionOptions(saveOptions), function (picked) {
        if (!picked || picked.cancelled || !picked.destinationRef) { return [saveResultFromOutcome(null, true)]; }
        var destinationId = picked.destinationRef.destinationId;
        return throttledMap(items, UPLOAD_CONCURRENCY, function (entry) {
          return resourceOps.upload(entry.bytes, { mime: entry.mime, timeoutMs: saveOptions.timeoutMs }).then(function (uploaded) {
            return {
              destinationId: destinationId,
              resourceId: uploaded.resourceId,
              suggestedName: entry.name || null,
              onConflict: entry.onConflict || saveOptions.onConflict || 'confirm'
            };
          });
        }).then(function (commitItems) {
          return callOperation(resourceOps, 'commitSaveResources', [{ items: commitItems }, { timeoutMs: saveOptions.timeoutMs }]);
        }).then(function (outcomes) {
          var list = Array.isArray(outcomes) ? outcomes : [outcomes];
          return list.map(function (outcome) { return saveResultFromOutcome(outcome, false); });
        });
      });
    }

    function saveText(text, saveOptions) {
      return saveFile(encodeUtf8(text), assign2({ mime: 'text/plain' }, saveOptions));
    }

    function saveJSON(value, saveOptions) {
      var text;
      try {
        text = JSON.stringify(value, null, 2);
      } catch (error) {
        return Promise.reject(ioError('invalid_params', 'saveJSON value is not serializable.'));
      }
      return saveText(text, assign2({ mime: 'application/json' }, saveOptions));
    }

    function saveCanvas(canvas, saveOptions) {
      saveOptions = saveOptions || {};
      if (!canvas || !isFn(canvas.toBlob)) {
        return Promise.reject(ioError('invalid_params', 'saveCanvas requires a canvas element.'));
      }
      var mime = saveOptions.mime || 'image/png';
      return new Promise(function (resolve, reject) {
        try {
          canvas.toBlob(function (blob) {
            if (!blob) { reject(ioError('resource_not_available', 'Canvas could not be exported.')); return; }
            resolve(blob);
          }, mime);
        } catch (error) {
          reject(ioError('resource_not_available', 'Canvas could not be exported.'));
        }
      }).then(function (blob) { return saveFile(blob, assign2({ mime: mime }, saveOptions)); });
    }

    function callActionWithResource(actionName, callOptions) {
      callOptions = callOptions || {};
      if (!webui.action || !isFn(webui.action.callWithResource)) {
        return Promise.reject(ioError('unsupported_feature', 'WebUI action.callWithResource is not available.'));
      }
      return webui.action.callWithResource(actionName, {
        resource: callOptions.resource,
        mime: callOptions.mime,
        params: callOptions.params
      }, callOptions.requestOptions);
    }

    function unsupportedDomFeature() {
      return Promise.reject(ioError('unsupported_feature', 'Nexus Resource DOM support is not loaded; include nexus-resource-dom.js.'));
    }

    function dispose() {
      if (disposed) { return; }
      disposed = true;
      // Adapter cleanup can attach a new instance to the same page.
      try {
        if (webui.__nexusResourceIOInstance === resourceIO) { webui.__nexusResourceIOInstance = null; }
      } catch (error) { /* a frozen webui does not support memoization */ }
      Object.keys(listeners).forEach(function (kind) { listeners[kind].length = 0; });
      receiptQueue.flushNow();
      if (domExtension && isFn(domExtension.disposeDom)) { domExtension.disposeDom(); }
      if (subscriptionHandle && isFn(subscriptionHandle.release)) {
        Promise.resolve(subscriptionHandle.release()).catch(function (error) {
          recordDiagnostic('resource_io_unsubscribe_failed', { errorCode: (error && error.code) || 'unknown' });
        });
      }
    }

    var resourceIO = {
      onImport: function (handler) { return subscribe('onImport', handler); },
      onFiles: function (handler) { return subscribe('onFiles', handler); },
      onImages: function (handler) { return subscribe('onImages', handler); },
      onText: function (handler) { return subscribe('onText', handler); },
      pickFiles: pickFiles,
      pickImages: pickImages,
      importDirectory: importDirectory,
      pickSaveDirectory: pickSaveDirectory,
      saveFile: saveFile,
      saveFiles: saveFiles,
      saveText: saveText,
      saveJSON: saveJSON,
      saveCanvas: saveCanvas,
      callActionWithResource: callActionWithResource,
      registerAdapter: unsupportedDomFeature,
      enableDOM: unsupportedDomFeature,
      dispose: dispose
    };

    function installDomExtensionIfAvailable() {
      var domFactory = root && root.NexusResourceDOM;
      if (!domFactory || !isFn(domFactory.installInto)) { return; }
      try {
        var installed = domFactory.installInto(resourceIO, {
          webui: webui,
          pickForTarget: runPick,
          hitTestElement: hitTestElement,
          ioError: ioError,
          throttledMap: throttledMap,
          arrayBufferBytes: arrayBufferBytes
        });
        if (installed) {
          domExtension = installed;
          if (isFn(installed.registerAdapter)) { resourceIO.registerAdapter = installed.registerAdapter; }
          if (isFn(installed.enableDOM)) { resourceIO.enableDOM = installed.enableDOM; }
        }
      } catch (error) {
        recordDiagnostic('resource_io_dom_install_failed', { errorCode: (error && error.code) || 'unknown' });
      }
    }

    // Install DOM targets/adapters before the first import subscription goes live.
    installDomExtensionIfAvailable();
    ensureSubscribed().then(null, function (error) {
      recordDiagnostic('resource_io_external_files_unavailable', { errorCode: (error && error.code) || 'unknown' });
    });

    try { webui.__nexusResourceIOInstance = resourceIO; } catch (error) { /* frozen webui: instance just won't be memoized */ }
    return resourceIO;
  }

  if (root && typeof root === 'object') {
    root.NEXUS_RESOURCE_IO_VERSION = VERSION;
  }

  return {
    NEXUS_RESOURCE_IO_VERSION: VERSION,
    version: VERSION,
    createResourceIO: createResourceIO
  };
}));
