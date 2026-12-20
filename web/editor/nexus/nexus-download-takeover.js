/*
 * Nexus download takeover.
 *
 * The export-direction sibling of nexus-file-input-takeover.js. Pages trigger a
 * "save this to disk" the standard way -- build a Blob, wrap it in an object
 * URL, point a hidden `<a download>` at it and call `.click()`. Inside the
 * helper's windowless (OSR) browser we route that through the reliable
 * cross-platform `resource.pickSaveTarget` + `upload` + `commitSaveResource`
 * operations (a Blender save dialog + atomic write) instead of the browser's
 * own download. Page code that uses the standard `<a download>` pattern --
 * including third-party libraries -- then saves through Blender unmodified.
 *
 * The one subtlety: pages routinely revoke the object URL synchronously right
 * after `.click()` (e.g. `a.click(); URL.revokeObjectURL(url)`), so the bytes
 * are gone before any async read could run. We therefore patch
 * `URL.createObjectURL` to remember url -> Blob; the click handler grabs that
 * Blob reference (which keeps the bytes alive) before the revoke can drop it.
 *
 * Two activation paths, mirroring the input takeover:
 * - Programmatic `anchor.click()` via a guarded `HTMLAnchorElement.prototype
 *   .click` patch that preserves normal click event dispatch (incl. detached
 *   and closed Shadow DOM anchors) and captures final href/download/Blob state
 *   before `.click()` returns.
 * - Real clicks on `<a download>` (incl. nested elements inside open Shadow
 *   DOM) via one capture-phase click listener that inspects `composedPath()`,
 *   defers suppressing the native download until page handlers finish, and
 *   defers dropping revoked Blob URLs until the active click dispatch ends.
 *
 * Requirements and boundaries:
 * - Zero-declaration: the save operations work without any `resource_io`
 *   declaration; a declared `resource_io.exports` only customizes accept /
 *   limits.
 * - Copy into the page resource root and load with a same-origin relative
 *   `<script>` tag. Never attaches to
 *   `webui.resource`; only reads `acquireNexusWebUI().resource.pickSaveTarget /
 *   upload / commitSaveResource`. Reads bytes straight off the captured Blob
 *   (Blob.arrayBuffer), so it needs no blob:/network fetch of its own.
 */
(function (root) {
  'use strict';

  if (!root || typeof root !== 'object') { return; }
  var doc = root.document;
  var AnchorProto = root.HTMLAnchorElement && root.HTMLAnchorElement.prototype;
  if (!doc || !AnchorProto || typeof AnchorProto.click !== 'function') { return; }
  if (root.__nexusDownloadTakeoverInstalled) { return; }
  root.__nexusDownloadTakeoverInstalled = true;

  var VERSION = '0.1.1';
  var enabled = true;
  // Object URL -> Blob, so a download can still be read after the page revokes
  // the URL synchronously right after .click(). Entries are dropped on revoke;
  // a takeover already in flight keeps its own Blob reference regardless.
  var urlToBlob = {};
  var pendingRevokes = [];

  function nowUnixMs() {
    return (root.Date && root.Date.now) ? root.Date.now() : new Date().getTime();
  }

  function recordDiagnostic(kind, error) {
    var store = root.__nexusHostMessageDiagnostics;
    if (!store || typeof store !== 'object') {
      store = { decodeErrors: 0, handlerErrors: 0, queueDrops: 0, droppedMessages: 0, messages: [] };
      root.__nexusHostMessageDiagnostics = store;
    }
    if (!Array.isArray(store.messages)) { store.messages = []; }
    store.messages.push({
      source: 'receiver',
      direction: 'page_download_takeover',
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
    if (typeof ops.pickSaveTarget !== 'function' || typeof ops.upload !== 'function'
      || typeof ops.commitSaveResource !== 'function') { return null; }
    return ops;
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

  function flushPendingRevokes() {
    if (activeClickDepth > 0 || !pendingRevokes.length) { return; }
    var list = pendingRevokes.splice(0, pendingRevokes.length);
    for (var i = 0; i < list.length; i += 1) {
      if (urlToBlob[list[i].url] === list[i].blob) { delete urlToBlob[list[i].url]; }
    }
  }

  // A Blender filter_glob hint from the download name's extension (display
  // only; the host enforces the window's declared export accept list).
  function globFromName(name) {
    var text = String(name || '');
    var dot = text.lastIndexOf('.');
    if (dot < 0) { return ''; }
    var ext = text.slice(dot).toLowerCase();
    return /^\.[a-z0-9]+$/.test(ext) ? '*' + ext : '';
  }

  function usesChinese() {
    return /^zh/i.test(doc.documentElement.lang || root.navigator.language);
  }

  function confirmReplacement(fileName) {
    return new root.Promise(function (resolve) {
      var dialog = doc.createElement('dialog');
      var question = doc.createElement('p');
      var cancel = doc.createElement('button');
      var replace = doc.createElement('button');
      var chinese = usesChinese();
      question.textContent = chinese ? '替换已有文件“' + fileName + '”？' : 'Replace the existing file “' + fileName + '”?';
      dialog.setAttribute('aria-label', question.textContent);
      cancel.textContent = chinese ? '取消' : 'Cancel';
      replace.textContent = chinese ? '替换' : 'Replace';
      cancel.autofocus = true;
      cancel.onclick = function () { dialog.close(); };
      replace.onclick = function () { dialog.close('replace'); };
      dialog.addEventListener('close', function () {
        dialog.remove();
        resolve(dialog.returnValue === 'replace');
      }, {once: true});
      dialog.append(question, cancel, replace);
      doc.body.appendChild(dialog);
      try { dialog.showModal(); } catch (error) { dialog.remove(); throw error; }
    });
  }

  function saveViaBridge(resourceOps, name, mime, bytes) {
    var operationId = '';
    var pickParams = { suggestedName: name || null, initialPath: null };
    var filterGlob = globFromName(name);
    if (filterGlob) { pickParams.filterGlob = filterGlob; }
    return root.Promise.resolve(resourceOps.pickSaveTarget(pickParams)).then(function (envelope) {
      operationId = envelope && envelope.operationId || '';
      return unwrapOperation(envelope);
    }).then(function (picked) {
      if (!picked || picked.cancelled || !picked.destinationRef) { return null; }
      var existing = picked.destinationRef.existingFileName;
      var confirmation = existing ? confirmReplacement(existing) : root.Promise.resolve(true);
      return confirmation.then(function (accepted) {
        if (!accepted) { return resourceOps.cancelOperation(operationId); }
        return resourceOps.upload(bytes, { mime: mime }).then(function (uploaded) {
          return resourceOps.commitSaveResource({
            destinationId: picked.destinationRef.destinationId,
            resourceId: uploaded.resourceId,
            suggestedName: name || null,
            onConflict: existing ? 'overwrite' : 'confirm'
          });
        });
      }).then(unwrapOperation).then(function (result) {
        if (result && result.ok === false) {
          var error = new Error(result.message || 'Save operation failed.');
          error.code = result.code;
          throw error;
        }
        return result;
      });
    }).catch(function (error) {
      if (!operationId) { throw error; }
      return root.Promise.resolve().then(function () {
        return resourceOps.cancelOperation(operationId);
      }).catch(function (cleanupError) {
        recordDiagnostic('download_cleanup_failed', cleanupError);
      }).then(function () { throw error; });
    });
  }

  function reportSaveFailure(error, kind) {
    recordDiagnostic(kind || 'download_takeover_failed', error);
    if (!doc.body) { return; }
    var notice = doc.createElement('div');
    var chinese = usesChinese();
    notice.setAttribute('role', 'alert');
    notice.textContent = chinese ? '文件未保存，请检查保存位置后重试。' : 'File was not saved. Check the destination and try again.';
    if (error && error.code === 'name_conflict') {
      notice.textContent = chinese ? '已存在同名文件。请选择其他文件名后重试。' : 'A file with this name already exists. Choose another name and try again.';
    } else if (error && error.code === 'write_failed') {
      notice.textContent = chinese
        ? '无法在所选位置保存文件。如果目标是移动盘，请先保存到电脑，再复制到移动盘。'
        : 'Could not write to the selected location. For a removable drive, save on your computer first, then copy to the drive.';
    }
    notice.style.cssText = 'position:fixed;bottom:1rem;left:1rem;z-index:2147483647;padding:.6rem 1rem;background:#322;color:white';
    doc.body.appendChild(notice);
    root.setTimeout(function () { notice.remove(); }, 8000);
  }

  function takeoverDownload(name, href, blob) {
    var resourceOps = resourceBridge();
    if (!resourceOps) {
      // No bridge (the resource wire is absent, e.g. outside a Nexus Web
      // window). The native download was already suppressed; record why
      // nothing was saved and stop.
      recordDiagnostic('download_bridge_unavailable', null);
      return;
    }
    var mime = (blob && blob.type) || 'application/octet-stream';
    var bytesPromise;
    if (blob && typeof blob.arrayBuffer === 'function') {
      // Preferred: read straight off the captured Blob -- no CSP/network needed
      // and immune to the URL having already been revoked.
      bytesPromise = blob.arrayBuffer();
    } else if (typeof root.fetch === 'function') {
      // Fallback for hrefs we did not capture (e.g. a data: URL). A blob: href
      // is usually already revoked by now, which is exactly why we capture.
      bytesPromise = root.fetch(href).then(function (response) {
        if (!response.ok) { throw new Error('Could not read download: HTTP ' + response.status); }
        mime = response.headers.get('Content-Type') || mime;
        return response.arrayBuffer();
      });
    } else {
      recordDiagnostic('download_bytes_unavailable', null);
      return;
    }
    bytesPromise.then(function (buffer) {
      var bytes = toBytes(buffer);
      if (!bytes.length) { recordDiagnostic('download_empty', null); return null; }
      return saveViaBridge(resourceOps, name, mime, bytes);
    }, function (error) {
      reportSaveFailure(error, 'download_read_failed');
    }).then(null, reportSaveFailure);
  }

  function isAnchorElement(el) {
    return !!(el && el.tagName === 'A');
  }

  function hasDownloadAttr(el) {
    return !!(isAnchorElement(el) && el.hasAttribute && el.hasAttribute('download'));
  }

  function isDownloadAnchor(el) {
    return !!(hasDownloadAttr(el) && el.href);
  }

  function findAnchorInPath(path, target) {
    for (var i = 0; i < path.length; i += 1) {
      if (isAnchorElement(path[i])) { return path[i]; }
    }
    if (target && typeof target.closest === 'function') {
      return target.closest('a[download]') || target.closest('a');
    }
    return null;
  }

  function finalizeDownloadClick(anchor, event, pageCancelled, suppressedByUs) {
    if (pageCancelled || !enabled || !isDownloadAnchor(anchor)) { return; }
    if (event && !suppressedByUs) { callPreventDefault(event); }
    takeoverDownload(anchor.download, anchor.href, urlToBlob[anchor.href]);
  }

  // Capture the Blob behind each object URL. This is transparent -- the real
  // createObjectURL/revokeObjectURL still run; we only remember the mapping so
  // the click handler can read bytes the page is about to revoke.
  var origCreate = root.URL && root.URL.createObjectURL;
  if (typeof origCreate === 'function') {
    root.URL.createObjectURL = function (obj) {
      var url = origCreate.call(root.URL, obj);
      try {
        if (obj && root.Blob && obj instanceof root.Blob) { urlToBlob[url] = obj; }
      } catch (error) { /* never let bookkeeping break the real call */ }
      return url;
    };
  }
  var origRevoke = root.URL && root.URL.revokeObjectURL;
  if (typeof origRevoke === 'function') {
    root.URL.revokeObjectURL = function (url) {
      try {
        if (activeClickDepth > 0) {
          if (Object.prototype.hasOwnProperty.call(urlToBlob, url)) {
            pendingRevokes.push({ url: url, blob: urlToBlob[url] });
          }
        } else {
          delete urlToBlob[url];
        }
      } catch (error) { /* ignore */ }
      return origRevoke.call(root.URL, url);
    };
  }

  var nativeClick = AnchorProto.click;
  AnchorProto.click = function () {
    if (!enabled || !isAnchorElement(this)) { return nativeClick.apply(this, arguments); }
    if (clickingElements && clickingElements.has(this)) { return; }
    var anchor = this;
    if (typeof anchor.dispatchEvent !== 'function') {
      if (isDownloadAnchor(anchor)) {
        takeoverDownload(anchor.download, anchor.href, urlToBlob[anchor.href]);
        return;
      }
      return nativeClick.apply(this, arguments);
    }
    if (clickingElements) { clickingElements.add(anchor); }
    try {
      dispatchManagedClick(anchor, {
        shouldSuppressNow: function () { return enabled && hasDownloadAttr(anchor); },
        onFinalize: function (event, pageCancelled, suppressedByUs) {
          finalizeDownloadClick(anchor, event, pageCancelled, suppressedByUs);
        },
        onDispatchEnd: flushPendingRevokes
      });
    } finally {
      if (clickingElements) { clickingElements.delete(anchor); }
    }
  };

  doc.addEventListener('click', function (event) {
    if (!enabled || !event || (handledClicks && handledClicks.has(event))) { return; }
    if (typeof event.button === 'number' && event.button !== 0) { return; }
    var path = eventPath(event);
    var anchor = findAnchorInPath(path, event.target);
    if (!anchor) { return; }
    if (handledClicks) { handledClicks.add(event); }
    if (event.defaultPrevented) { return; }
    trackClick(event, path, {
      fromDocCapture: true,
      shouldSuppressNow: function () { return enabled && hasDownloadAttr(anchor); },
      onFinalize: function (ev, pageCancelled, suppressedByUs) {
        finalizeDownloadClick(anchor, ev, pageCancelled, suppressedByUs);
      },
      onDispatchEnd: flushPendingRevokes
    });
  }, true);

  root.NexusDownloadTakeover = {
    version: VERSION,
    enable: function () { enabled = true; },
    disable: function () { enabled = false; }
  };
  root.NEXUS_DOWNLOAD_TAKEOVER_VERSION = VERSION;
}(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this)));
