/*
 * Nexus file input takeover.
 *
 * Makes the browser-standard `<input type="file">` import work inside the
 * helper's windowless (OSR) browser. There, CEF cannot populate `input.files`
 * after its own native file dialog (the dialog opens and returns a path, but
 * the renderer never reads the file into the control). Instead of relying on
 * that, this module intercepts file-input activation, routes it through the
 * reliable cross-platform `resource.pickFiles` operation (a Blender file
 * browser), reads the chosen bytes, and injects real `File` objects back into
 * the input before firing `input` and `change`. Page code that uses the standard pattern --
 * including third-party libraries that create a detached `<input type="file">`
 * and call `.click()` on it -- then works unmodified.
 *
 * Two activation paths are covered:
 * - Programmatic `input.click()` (incl. detached inputs and closed Shadow DOM
 *   controls a document listener cannot inspect) via a guarded
 *   `HTMLInputElement.prototype.click` patch that still dispatches a normal
 *   `click` event so page handlers run first and reads final attributes before
 *   `.click()` returns. Non-file inputs call through to the native method.
 * - Real clicks and label activations in the document or open Shadow DOM, via
 *   one capture-phase `click` listener that inspects `composedPath()` and
 *   defers suppressing the native dialog until page handlers finish.
 * The two never double-fire: each click event is deduplicated across both paths.
 *
 * Requirements and boundaries:
 * - Zero-declaration: `pickFiles` works without any `resource_io` declaration;
 *   a declared `resource_io.imports` only customizes the accept list / limits.
 * - Copy into the page resource root and load with a same-origin relative
 *   `<script>` tag. This never attaches to
 *   `webui.resource` (that stays nexus-resource-kit.js's job) and never
 *   subscribes to external files. It uses the resource bridge to pick and
 *   read files, then releases its own import items when receipts are available.
 * - No blob: URLs or network use; injected File bytes come straight from the
 *   resource bridge, so this stays within the page CSP.
 */
(function (root) {
  'use strict';

  if (!root || typeof root !== 'object') { return; }
  var doc = root.document;
  var InputProto = root.HTMLInputElement && root.HTMLInputElement.prototype;
  if (!doc || !InputProto || typeof InputProto.click !== 'function') { return; }
  if (root.__nexusFileInputTakeoverInstalled) { return; }
  root.__nexusFileInputTakeoverInstalled = true;

  var VERSION = '0.1.1';
  var READ_CONCURRENCY = 4;
  var RECEIPT_ITEM_LIMIT = 256;
  var nextPick = 0;
  var latestSelection = new WeakMap();
  var enabled = true;

  function nowUnixMs() {
    return (root.Date && root.Date.now) ? root.Date.now() : new Date().getTime();
  }

  // Mirror nexus-resource-io.js's diagnostics ring so takeover failures land in
  // the same __nexusHostMessageDiagnostics store the rest of the SDK uses.
  function recordDiagnostic(kind, error) {
    var store = root.__nexusHostMessageDiagnostics;
    if (!store || typeof store !== 'object') {
      store = { decodeErrors: 0, handlerErrors: 0, queueDrops: 0, droppedMessages: 0, messages: [] };
      root.__nexusHostMessageDiagnostics = store;
    }
    if (!Array.isArray(store.messages)) { store.messages = []; }
    store.messages.push({
      source: 'receiver',
      direction: 'page_file_input_takeover',
      kind: kind,
      atUnixMs: nowUnixMs(),
      errorCode: (error && error.code) ? String(error.code) : 'unknown'
    });
    if (store.messages.length > 64) { store.messages.splice(0, store.messages.length - 64); }
  }

  function resourceBridge() {
    var acquire = root.acquireNexusWebUI;
    if (typeof acquire !== 'function') { return null; }
    var webui;
    try { webui = acquire(); } catch (error) { return null; }
    if (!webui || !webui.resource) { return null; }
    var ops = webui.resource;
    if (typeof ops.pickFiles !== 'function' || typeof ops.arrayBuffer !== 'function') { return null; }
    return ops;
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

  function unwrapOperation(envelope) {
    if (envelope && typeof envelope === 'object' && Object.prototype.hasOwnProperty.call(envelope, 'result')) {
      return envelope.result === undefined ? null : envelope.result;
    }
    return envelope;
  }

  function toBytes(buffer) {
    if (buffer instanceof root.ArrayBuffer) { return new root.Uint8Array(buffer); }
    if (buffer && root.ArrayBuffer && root.ArrayBuffer.isView(buffer)) {
      return new root.Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
    }
    return new root.Uint8Array(0);
  }

  var EventProto = root.Event && root.Event.prototype;
  var nativePreventDefault = EventProto && EventProto.preventDefault;
  var returnValueDesc = EventProto && Object.getOwnPropertyDescriptor
    ? Object.getOwnPropertyDescriptor(EventProto, 'returnValue')
    : null;
  var handledClicks = typeof root.WeakSet === 'function' ? new root.WeakSet() : null;
  var clickingElements = typeof root.WeakSet === 'function' ? new root.WeakSet() : null;
  var activeClickDepth = 0;

  function scheduleMicrotask(fn) {
    if (typeof root.queueMicrotask === 'function') { root.queueMicrotask(fn); return; }
    if (root.Promise && typeof root.Promise.resolve === 'function') { root.Promise.resolve().then(fn); return; }
    fn();
  }

  function createClickEvent() {
    var init = { bubbles: true, cancelable: true, composed: true, button: 0 };
    if (typeof root.MouseEvent === 'function') { return new root.MouseEvent('click', init); }
    if (typeof root.Event === 'function') { return new root.Event('click', init); }
    if (doc.createEvent) {
      var ev = doc.createEvent('MouseEvents');
      ev.initEvent('click', true, true);
      return ev;
    }
    return null;
  }

  function eventPath(event) {
    if (event && typeof event.composedPath === 'function') {
      try {
        var composed = event.composedPath();
        if (Array.isArray(composed) && composed.length) { return composed; }
      } catch (error) { /* fall back to target */ }
    }
    return event && event.target ? [event.target] : [];
  }

  function ancestorChain(el) {
    var chain = [];
    var node = el;
    while (node) {
      chain.push(node);
      if (node.parentNode) { node = node.parentNode; }
      else if (node.host) { node = node.host; }
      else { break; }
    }
    if (chain[chain.length - 1] === doc && root && typeof root.addEventListener === 'function') {
      chain.push(root);
    }
    return chain;
  }

  function canListen(node) {
    return !!(node && typeof node.addEventListener === 'function' && typeof node.removeEventListener === 'function');
  }

  function callPreventDefault(event) {
    if (nativePreventDefault) {
      try { nativePreventDefault.call(event); return; } catch (error) { /* fallback */ }
    }
    if (event && typeof event.preventDefault === 'function') { event.preventDefault(); }
  }

  function defineProp(target, name, descriptor) {
    try { Object.defineProperty(target, name, descriptor); return true; } catch (error) { return false; }
  }

  function restoreOwnProp(target, name, prevDesc) {
    try {
      if (prevDesc) { Object.defineProperty(target, name, prevDesc); }
      else { delete target[name]; }
    } catch (error) { /* ignore */ }
  }

  function hookMethod(event, name, fn, restores) {
    var prevDesc = Object.getOwnPropertyDescriptor ? Object.getOwnPropertyDescriptor(event, name) : null;
    if (defineProp(event, name, { configurable: true, writable: true, value: fn })) {
      restores.push(function () {
        if (event[name] === fn) { restoreOwnProp(event, name, prevDesc); }
      });
    }
  }

  function hookClickEvent(event, state, options, scheduleFinalize) {
    var restores = [];
    var origPrevent = event.preventDefault;
    if (typeof origPrevent === 'function') {
      hookMethod(event, 'preventDefault', function () {
        state.pagePrevented = true;
        return origPrevent.apply(this, arguments);
      }, restores);
    }

    if (returnValueDesc && returnValueDesc.get && returnValueDesc.set) {
      var prevRv = Object.getOwnPropertyDescriptor ? Object.getOwnPropertyDescriptor(event, 'returnValue') : null;
      var rvGet = function () { return returnValueDesc.get.call(this); };
      var rvSet = function (val) {
        if (val === false) { state.pagePrevented = true; }
        return returnValueDesc.set.call(this, val);
      };
      if (defineProp(event, 'returnValue', { configurable: true, get: rvGet, set: rvSet })) {
        restores.push(function () {
          var cur = Object.getOwnPropertyDescriptor ? Object.getOwnPropertyDescriptor(event, 'returnValue') : null;
          if (cur && cur.set === rvSet) { restoreOwnProp(event, 'returnValue', prevRv); }
        });
      }
    }

    var origStop = event.stopPropagation;
    if (typeof origStop === 'function') {
      hookMethod(event, 'stopPropagation', function () {
        state.stopped = true;
        var ret = origStop.apply(this, arguments);
        if (options.fromDocCapture && event.currentTarget === doc && event.eventPhase === 1) {
          scheduleFinalize();
        }
        return ret;
      }, restores);
    }

    var origStopImm = event.stopImmediatePropagation;
    if (typeof origStopImm === 'function') {
      hookMethod(event, 'stopImmediatePropagation', function () {
        state.stopped = true;
        if (!options.fromDocCapture && !state.pagePrevented && !event.defaultPrevented && options.shouldSuppressNow()) {
          state.suppressedByUs = true;
          callPreventDefault(event);
        }
        var ret = origStopImm.apply(this, arguments);
        if (options.fromDocCapture) { scheduleFinalize(); }
        return ret;
      }, restores);
    }

    return function () {
      for (var i = restores.length - 1; i >= 0; i -= 1) { restores[i](); }
    };
  }

  function wrapOnclickHandlers(event, path, state) {
    var restores = [];
    for (var i = 0; i < path.length; i += 1) {
      var node = path[i];
      if (!node || typeof node.onclick !== 'function') { continue; }
      (function (target, orig) {
        var wrapper = function (ev) {
          var result = orig.apply(this, arguments);
          if (!wrapper.__nexusDisposed && ev === event && result === false) { state.pagePrevented = true; }
          return result;
        };
        wrapper.__nexusOrig = orig;
        wrapper.__nexusDisposed = false;
        try {
          target.onclick = wrapper;
          restores.push(function () {
            wrapper.__nexusDisposed = true;
            if (target.onclick === wrapper) {
              var next = orig;
              while (next && next.__nexusDisposed) { next = next.__nexusOrig; }
              target.onclick = next;
            }
          });
        } catch (error) { /* non-writable onclick */ }
      }(node, node.onclick));
    }
    return function () {
      for (var j = restores.length - 1; j >= 0; j -= 1) { restores[j](); }
    };
  }

  function attachTrailingListeners(event, path, fromDocCapture, state, finalize) {
    var cleanups = [];
    var docIndex = fromDocCapture ? path.indexOf(doc) : path.length;
    if (docIndex < 0) { docIndex = path.length; }
    var nonBubbling = !!(event && event.bubbles === false);
    var lastBubble = null;
    if (nonBubbling) {
      if (canListen(path[0])) { lastBubble = path[0]; }
    } else {
      for (var j = path.length - 1; j >= 0; j -= 1) {
        if (canListen(path[j])) { lastBubble = path[j]; break; }
      }
    }
    if (!lastBubble) { return { attached: false, cleanup: function () {} }; }
    function addTrail(node, capture, isFinal) {
      var listener = function (ev) {
        if (ev !== event || state.finalized) { return; }
        if (state.stopped || isFinal) { finalize(); }
      };
      node.addEventListener('click', listener, capture);
      cleanups.push(function () { node.removeEventListener('click', listener, capture); });
    }
    for (var i = 0; i < path.length; i += 1) {
      if (!canListen(path[i])) { continue; }
      if (i > 0 && i < docIndex) { addTrail(path[i], true, false); }
      if (!nonBubbling || i === 0) { addTrail(path[i], false, path[i] === lastBubble); }
    }
    return {
      attached: true,
      cleanup: function () {
        for (var k = 0; k < cleanups.length; k += 1) { cleanups[k](); }
      }
    };
  }

  function trackClick(event, path, options) {
    activeClickDepth += 1;
    var state = {
      finalized: false,
      stopped: false,
      microtaskScheduled: false,
      suppressedByUs: false,
      pagePrevented: !!(event && event.defaultPrevented)
    };
    var unhook = function () {};
    var restoreOnclick = function () {};
    var trail = { attached: false, cleanup: function () {} };

    function finalize() {
      if (state.finalized) { return; }
      state.finalized = true;
      trail.cleanup();
      restoreOnclick();
      unhook();
      var pageCancelled = state.pagePrevented || (!state.suppressedByUs && !!(event && event.defaultPrevented));
      try {
        options.onFinalize(event, pageCancelled, state.suppressedByUs);
      } finally {
        activeClickDepth = Math.max(0, activeClickDepth - 1);
        if (options.onDispatchEnd) { options.onDispatchEnd(); }
      }
    }

    function scheduleFinalize() {
      if (state.finalized || state.microtaskScheduled) { return; }
      state.microtaskScheduled = true;
      scheduleMicrotask(finalize);
    }

    unhook = hookClickEvent(event, state, options, scheduleFinalize);
    restoreOnclick = wrapOnclickHandlers(event, path, state);
    trail = attachTrailingListeners(event, path, options.fromDocCapture, state, finalize);
    if (options.fromDocCapture && !trail.attached) { scheduleFinalize(); }
    return finalize;
  }

  function dispatchManagedClick(el, options) {
    var event = createClickEvent();
    if (!event) {
      options.onFinalize(null, false, false);
      return;
    }
    if (handledClicks) { handledClicks.add(event); }
    var finalize = trackClick(event, ancestorChain(el), {
      fromDocCapture: false,
      shouldSuppressNow: options.shouldSuppressNow,
      onFinalize: options.onFinalize,
      onDispatchEnd: options.onDispatchEnd
    });
    try {
      el.dispatchEvent(event);
    } finally {
      finalize();
    }
  }

  function throttledMap(items, limit, worker) {
    var results = new Array(items.length);
    var index = 0;
    function next() {
      if (index >= items.length) { return root.Promise.resolve(); }
      var current = index;
      index += 1;
      return root.Promise.resolve().then(function () { return worker(items[current]); }).then(function (value) {
        results[current] = value;
        return next();
      });
    }
    var lanes = [];
    var laneCount = Math.max(1, Math.min(limit, items.length || 1));
    for (var i = 0; i < laneCount; i += 1) { lanes.push(next()); }
    return root.Promise.all(lanes).then(function () { return results; });
  }

  async function readFile(resourceOps, item) {
    if (!item || !item.resourceRef || typeof root.File !== 'function') { return null; }
    try {
      var bytes = toBytes(await resourceOps.arrayBuffer(item.resourceRef));
      if (!bytes.length) { recordDiagnostic('file_input_empty_read', null); return null; }
      return new root.File([bytes], item.name || 'file', { type: item.mime || 'application/octet-stream' });
    } catch (error) { recordDiagnostic('file_input_read_failed', error); return null; }
  }

  // Each pick owns its receipt queue. Only completed or skipped items enter it.
  // Keep one report in flight; a slow or failed report never holds up the input.
  function createItemReporter(resourceOps, importId) {
    if (!importId || typeof resourceOps.reportImport !== 'function') { return function () {}; }
    var released = [];
    var failed = [];
    var scheduled = false;
    async function flush() {
      while (released.length || failed.length) {
        var ok = released.length > 0;
        var ids = (ok ? released : failed).splice(0, RECEIPT_ITEM_LIMIT);
        try {
          await resourceOps.reportImport([{
            importId: importId, traceId: importId, itemIds: ids,
            receipt: ok ? 'released' : 'failed', ok: ok, error: ok ? null : 'file_input_read_failed'
          }]);
        } catch (error) { recordDiagnostic('file_input_receipt_failed', error); }
      }
      scheduled = false;
    }
    return function (item, ok) {
      if (!item || !item.itemId) { return; }
      (ok ? released : failed).push(item.itemId);
      if (!scheduled) { scheduled = true; root.Promise.resolve().then(flush); }
    };
  }

  // input.files is set via a DataTransfer's FileList -- the documented, spec-
  // supported way that works in Chromium/CEF. If even that assignment is
  // rejected we report and bail (the caller fires 'cancel') rather than force a
  // shadowing own-property, which would desync from a later input.value = ''.
  function assignFiles(input, files) {
    if (typeof root.DataTransfer !== 'function') { return false; }
    var transfer;
    try { transfer = new root.DataTransfer(); } catch (error) { return false; }
    files.forEach(function (file) {
      try { transfer.items.add(file); } catch (error) { /* one bad file must not abort the batch */ }
    });
    try {
      if (!transfer.files.length) { return false; }
      input.files = transfer.files;
      return true;
    } catch (error) {
      recordDiagnostic('file_input_assign_failed', error);
      return false;
    }
  }

  // All file selection events bubble. Only 'input' crosses a shadow boundary.
  function fireEvent(input, name) {
    var event;
    if (typeof root.Event === 'function') {
      event = new root.Event(name, { bubbles: true, composed: name === 'input' });
    } else if (doc.createEvent) {
      event = doc.createEvent('Event');
      event.initEvent(name, true, false);
    } else {
      return;
    }
    input.dispatchEvent(event);
  }

  function fireCancel(input) { fireEvent(input, 'cancel'); }

  async function takeover(input) {
    var resourceOps = resourceBridge();
    if (!resourceOps) {
      // No bridge (the resource wire is absent, e.g. outside a Nexus Web
      // window). The native picker was already suppressed by the caller, so
      // there is nothing to fall back to; record why the click produced no
      // dialog and stop.
      recordDiagnostic('file_input_bridge_unavailable', null);
      return;
    }
    var accept = input.getAttribute('accept');
    var multiple = !!input.multiple;
    var pick = ++nextPick;
    var result;
    try {
      result = unwrapOperation(await resourceOps.pickFiles({
        filterGlob: globFromAccept(accept),
        initialPath: null,
        multiple: multiple
      }));
    } catch (error) { recordDiagnostic('file_input_pick_failed', error); }
    var files = result && !result.cancelled && Array.isArray(result.files) ? result.files : [];
    var superseded = latestSelection.get(input) > pick;
    if (!files.length) {
      if (!superseded) { fireCancel(input); }
      return;
    }
    var report = createItemReporter(resourceOps, result.importId);
    if (superseded) {
      files.forEach(function (item) { report(item, true); });
      return;
    }
    latestSelection.set(input, pick);
    var selected = multiple ? files : files.slice(0, 1);
    files.slice(selected.length).forEach(function (item) { report(item, true); });
    var nativeFiles = await throttledMap(selected, READ_CONCURRENCY, async function (item) {
      if (latestSelection.get(input) !== pick) { report(item, true); return null; }
      var file = await readFile(resourceOps, item);
      report(item, !!file);
      return file;
    });
    // A newer selection may have completed on this input while its old bytes were in flight.
    if (latestSelection.get(input) !== pick) { return; }
    nativeFiles = nativeFiles.filter(Boolean);
    if (!nativeFiles.length || !assignFiles(input, nativeFiles)) { fireCancel(input); return; }
    fireEvent(input, 'input');
    fireEvent(input, 'change');
  }

  function activate(input) {
    takeover(input).catch(function (error) { recordDiagnostic('file_input_takeover_failed', error); });
  }

  function isFileInput(el) {
    return !!(el && el.tagName === 'INPUT' && el.type === 'file');
  }

  function isDisabledInput(el) {
    return !!(el && (el.disabled || (typeof el.matches === 'function' && el.matches(':disabled'))));
  }

  function findFileInputInPath(path) {
    for (var i = 0; i < path.length; i += 1) {
      if (isFileInput(path[i])) { return path[i]; }
    }
    return null;
  }

  function finalizeFileClick(input, event, pageCancelled, suppressedByUs) {
    if (pageCancelled || !enabled || !isFileInput(input) || isDisabledInput(input)) { return; }
    if (event && !suppressedByUs) { callPreventDefault(event); }
    activate(input);
  }

  var nativeClick = InputProto.click;
  InputProto.click = function () {
    if (!enabled || !isFileInput(this)) { return nativeClick.apply(this, arguments); }
    if (isDisabledInput(this) || (clickingElements && clickingElements.has(this))) { return; }
    var input = this;
    if (typeof input.dispatchEvent !== 'function') { activate(input); return; }
    if (clickingElements) { clickingElements.add(input); }
    try {
      dispatchManagedClick(input, {
        shouldSuppressNow: function () { return enabled && isFileInput(input) && !isDisabledInput(input); },
        onFinalize: function (event, pageCancelled, suppressedByUs) {
          finalizeFileClick(input, event, pageCancelled, suppressedByUs);
        }
      });
    } finally {
      if (clickingElements) { clickingElements.delete(input); }
    }
  };

  doc.addEventListener('click', function (event) {
    if (!enabled || !event || (handledClicks && handledClicks.has(event))) { return; }
    if (typeof event.button === 'number' && event.button !== 0) { return; }
    var path = eventPath(event);
    var input = findFileInputInPath(path);
    if (!input || isDisabledInput(input)) { return; }
    if (handledClicks) { handledClicks.add(event); }
    if (event.defaultPrevented) { return; }
    trackClick(event, path, {
      fromDocCapture: true,
      shouldSuppressNow: function () { return enabled && isFileInput(input) && !isDisabledInput(input); },
      onFinalize: function (ev, pageCancelled, suppressedByUs) {
        finalizeFileClick(input, ev, pageCancelled, suppressedByUs);
      }
    });
  }, true);

  root.NexusFileInputTakeover = {
    version: VERSION,
    enable: function () { enabled = true; },
    disable: function () { enabled = false; }
  };
  root.NEXUS_FILE_INPUT_TAKEOVER_VERSION = VERSION;
}(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this)));
