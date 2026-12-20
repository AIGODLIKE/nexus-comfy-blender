/*
 * Nexus Resource DOM.
 *
 * Optional zero-code + adapter layer for nexus-resource-io.js. Copy this file
 * into the page resource root and load it with a same-origin relative <script>
 * tag BEFORE nexus-resource-kit.js (same loading rule as nexus-resource-io.js
 * -- see that file's header). It never
 * touches window.acquireNexusWebUI() itself: nexus-resource-kit.js remains
 * the single auto-attach entry point and, once it builds a resourceIO
 * instance, calls NexusResourceDOM.installInto(resourceIO, ctx) to extend it
 * with registerAdapter/enableDOM and wire up the zero-code data-nexus-*
 * convention. If this file is not loaded, resourceIO.registerAdapter and
 * .enableDOM stay as "unsupported_feature" stubs -- nexus-resource-io.js
 * remains fully usable on its own for programmatic (non-DOM) callers.
 *
 * Two independent mechanisms live here:
 * - Adapter dispatch (import direction): drop/paste/pick results are
 *   hit-tested by nexus-resource-io.js against [data-nexus-import]; when a
 *   target element is found, this module runs it through the registered
 *   adapters (highest priority first) to actually place the content. Two
 *   adapters are always built in: a <canvas> pixel adapter and a generic DOM
 *   adapter driven by the data-nexus-import-* attributes.
 * - Click delegation (pick/save direction): one delegated `click` listener
 *   (installed once per page -- see installClickDelegationOnce) reads
 *   data-nexus-pick / data-nexus-save trigger elements and calls the
 *   matching resourceIO method.
 *
 * Only explicit data-nexus-* markup is ever touched; ordinary page
 * structure is left alone. Imported SVGs are always inserted as <img
 * src="data:image/svg+xml;base64,...">, never via innerHTML, so an SVG
 * cannot execute embedded script the way HTML injection would.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory(root);
  } else {
    root.NexusResourceDOM = factory(root);
  }
}(typeof globalThis !== 'undefined' ? globalThis : (typeof self !== 'undefined' ? self : this), function (root) {
  'use strict';

  var VERSION = '0.1.1';
  var SVG_READ_CONCURRENCY = 3;

  function recordDomDiagnostic(kind, error) {
    if (!root || typeof root !== 'object') { return; }
    var store = root.__nexusHostMessageDiagnostics;
    if (!store || typeof store !== 'object') {
      store = { decodeErrors: 0, handlerErrors: 0, queueDrops: 0, droppedMessages: 0, messages: [] };
      root.__nexusHostMessageDiagnostics = store;
    }
    if (!Array.isArray(store.messages)) { store.messages = []; }
    store.messages.push({
      source: 'receiver',
      direction: 'page_resource_io',
      kind: kind,
      atUnixMs: Date.now ? Date.now() : new Date().getTime(),
      errorCode: (error && error.code) || 'unknown'
    });
    if (store.messages.length > 64) { store.messages.splice(0, store.messages.length - 64); }
  }

  function readTrimmedAttr(el, name) {
    var raw = el && typeof el.getAttribute === 'function' ? el.getAttribute(name) : null;
    return typeof raw === 'string' ? raw.trim() : '';
  }

  function readKeywordAttr(el, name) {
    return readTrimmedAttr(el, name).toLowerCase();
  }

  function isCanvasElement(el) {
    return !!(el && String(el.tagName || '').toUpperCase() === 'CANVAS');
  }

  function resolveImportSettings(el, override) {
    override = override || {};
    var mode = override.mode || readKeywordAttr(el, 'data-nexus-import') || override.fallbackMode || 'files';
    var applyMode = override.applyMode || readKeywordAttr(el, 'data-nexus-import-mode') || 'append';
    var maxRaw = override.max || readTrimmedAttr(el, 'data-nexus-import-max');
    var max = parseInt(maxRaw || '', 10);
    return {
      mode: mode,
      applyMode: applyMode,
      eventOnly: mode === 'event' || applyMode === 'event',
      limit: isFinite(max) && max > 0 ? max : Infinity,
      fit: override.fit || readTrimmedAttr(el, 'data-nexus-import-fit') || ''
    };
  }

  function localPointOn(element, point) {
    var rect = element.getBoundingClientRect();
    var scaleX = (element.width && rect.width) ? element.width / rect.width : 1;
    var scaleY = (element.height && rect.height) ? element.height / rect.height : 1;
    return { x: (point.x - rect.left) * scaleX, y: (point.y - rect.top) * scaleY };
  }

  function canvasPoint(canvas, local) {
    var width = Number(canvas.width) || 0;
    var height = Number(canvas.height) || 0;
    var inside = local && isFinite(local.x) && isFinite(local.y)
      && local.x >= 0 && local.y >= 0
      && (width <= 0 || local.x <= width)
      && (height <= 0 || local.y <= height);
    return inside ? local : { x: width / 2, y: height / 2 };
  }

  function buildAdapterContext(element, event, webui) {
    return {
      element: element,
      importEvent: event,
      point: event.point,
      placement: event.placement,
      webui: webui,
      localPoint: function (target) { return localPointOn(target || element, event.placement.fallbackPoint); }
    };
  }

  // ---- built-in canvas adapter (import direction only) ----
  function canvasAdapterImport(ctx, override) {
    var canvas = ctx.element;
    if (resolveImportSettings(canvas, override).eventOnly) { return null; }
    var context2d = canvas.getContext && canvas.getContext('2d');
    if (!context2d || !ctx.importEvent.images.length) { return null; }
    var local = canvasPoint(canvas, ctx.localPoint(canvas));
    ctx.importEvent.images.forEach(function (entry) {
      var image = entry.image;
      var w = image.naturalWidth || image.width || 0;
      var h = image.naturalHeight || image.height || 0;
      context2d.drawImage(image, local.x - w / 2, local.y - h / 2);
    });
    return null;
  }

  // ---- built-in DOM-default adapter (import direction only) ----
  function formatBytes(value) {
    var n = Number(value) || 0;
    if (n < 1024) { return n + ' B'; }
    if (n < 1048576) { return (n / 1024).toFixed(1) + ' KB'; }
    return (n / 1048576).toFixed(1) + ' MB';
  }

  function applyImportMode(target, applyMode, nodes) {
    if (applyMode === 'replace') {
      while (target.firstChild) { target.removeChild(target.firstChild); }
    }
    nodes.forEach(function (node) { target.appendChild(node); });
  }

  function svgDataUrl(buffer) {
    var bytes = new Uint8Array(buffer);
    var binary = '';
    for (var i = 0; i < bytes.length; i += 1) { binary += String.fromCharCode(bytes[i]); }
    var encode = (root && root.btoa) || (typeof btoa === 'function' ? btoa : null);
    return encode ? 'data:image/svg+xml;base64,' + encode(binary) : '';
  }

  function svgBinaryImages(entries, ioCtx) {
    var webui = ioCtx.webui;
    if (!entries.length || !webui.resource || typeof webui.resource.arrayBuffer !== 'function' || !root.Image) {
      return Promise.resolve([]);
    }
    return ioCtx.throttledMap(entries, SVG_READ_CONCURRENCY, function (entry) {
      return webui.resource.arrayBuffer(entry.ref).then(function (buffer) {
        var url = svgDataUrl(buffer);
        if (!url) { return null; }
        var image = new root.Image();
        image.src = url;
        return image;
      }, function () { return null; });
    }).then(function (images) { return images.filter(function (image) { return image; }); });
  }

  function renderImages(target, applyMode, limit, fit, event, ioCtx) {
    var svgEntries = event.binaries.filter(function (entry) { return entry.item && entry.item.mime === 'image/svg+xml'; });
    return svgBinaryImages(svgEntries, ioCtx).then(function (svgImages) {
      var all = event.images.map(function (entry) { return entry.image; }).concat(svgImages);
      var picked = all.slice(0, limit);
      picked.forEach(function (image) {
        if (fit) { image.style.objectFit = fit; }
        if (!image.style.maxWidth) { image.style.maxWidth = '100%'; }
      });
      applyImportMode(target, applyMode, picked);
    });
  }

  function renderTexts(target, applyMode, limit, event) {
    var doc = root.document;
    var nodes = event.texts.slice(0, limit).map(function (entry) {
      var pre = doc.createElement('pre');
      pre.className = 'nexus-import-text';
      pre.textContent = entry.text;
      return pre;
    });
    applyImportMode(target, applyMode, nodes);
    return null;
  }

  function renderFiles(target, applyMode, limit, event) {
    var doc = root.document;
    var nodes = event.files.slice(0, limit).map(function (item) {
      var row = doc.createElement('div');
      row.className = 'nexus-import-file';
      var name = doc.createElement('span');
      name.className = 'nexus-import-file-name';
      name.textContent = item.name || '';
      var size = doc.createElement('span');
      size.className = 'nexus-import-file-size';
      size.textContent = formatBytes(item.byteLength);
      row.appendChild(name);
      row.appendChild(size);
      return row;
    });
    applyImportMode(target, applyMode, nodes);
    return null;
  }

  // override lets pick/save click triggers reuse this renderer against an
  // explicit data-nexus-target without first stamping data-nexus-import-*
  // attributes onto a target the page author may not have marked at all.
  function domDefaultImport(ctx, ioCtx, override) {
    var el = ctx.element;
    var settings = resolveImportSettings(el, override);
    if (settings.eventOnly) { return null; }
    if (settings.mode === 'images') { return renderImages(el, settings.applyMode, settings.limit, settings.fit, ctx.importEvent, ioCtx); }
    if (settings.mode === 'text') { return renderTexts(el, settings.applyMode, settings.limit, ctx.importEvent); }
    return renderFiles(el, settings.applyMode, settings.limit, ctx.importEvent);
  }

  // ---- pick/save click delegation ----
  function sourceText(el) { return el.value !== undefined ? String(el.value) : String(el.textContent || ''); }

  function usesChinese() {
    var doc = root && root.document;
    var lang = (doc && doc.documentElement && doc.documentElement.lang)
      || (root && root.navigator && root.navigator.language) || '';
    return /^zh/i.test(lang);
  }

  var SAVE_FAILURE_MESSAGES = {
    name_conflict: [
      '已存在同名文件。请选择其他文件名后重试。',
      'A file with this name already exists. Choose another name and try again.'
    ],
    write_failed: [
      '无法在所选位置保存文件。如果目标是移动盘，请先保存到电脑，再复制到移动盘。',
      'Could not write to the selected location. For a removable drive, save on your computer first, then copy to the drive.'
    ],
    type_not_allowed: [
      '当前窗口不允许保存这种文件类型。',
      'This file type is not allowed for saving in this window.'
    ],
    file_too_large: [
      '文件内容超过允许的保存大小限制。',
      'File exceeds the allowed save size limit.'
    ],
    batch_too_large: [
      '文件内容超过允许的保存大小限制。',
      'File exceeds the allowed save size limit.'
    ],
    resource_not_available: [
      '无法读取保存来源，请检查图片或画布内容后重试。',
      'Could not read the save source. Check the image or canvas and try again.'
    ],
    invalid_params: [
      '保存来源配置无效，文件未保存。',
      'Invalid save source configuration. File was not saved.'
    ],
    timeout: [
      '保存超时，无法确认文件是否已保存，请先检查目标位置。',
      'Save timed out; the outcome is unknown. Check the destination before retrying.'
    ]
  };
  var DEFAULT_SAVE_FAILURE_MESSAGE = [
    '文件未保存，请检查保存位置后重试。',
    'File was not saved. Check the destination and try again.'
  ];

  function saveFailureMessage(error) {
    var code = error && error.code ? String(error.code) : '';
    var pair = Object.prototype.hasOwnProperty.call(SAVE_FAILURE_MESSAGES, code)
      ? SAVE_FAILURE_MESSAGES[code]
      : DEFAULT_SAVE_FAILURE_MESSAGE;
    return pair[usesChinese() ? 0 : 1];
  }

  function removeNode(node) {
    if (!node) { return; }
    if (typeof node.remove === 'function') { node.remove(); }
    else if (node.parentNode && typeof node.parentNode.removeChild === 'function') { node.parentNode.removeChild(node); }
  }

  function createSaveNotifier() {
    var activeNotice = null;
    var activeTimer = null;
    var closed = false;
    function clearNotice() {
      if (activeTimer !== null && root && typeof root.clearTimeout === 'function') { root.clearTimeout(activeTimer); }
      activeTimer = null;
      removeNode(activeNotice);
      activeNotice = null;
    }
    function reportFailure(error) {
      if (error && error.code === 'cancelled') { return; }
      recordDomDiagnostic('resource_io_dom_save_failed', error);
      var doc = root && root.document;
      if (closed || !doc || !doc.body || typeof doc.createElement !== 'function') { return; }
      clearNotice();
      var notice = doc.createElement('div');
      notice.setAttribute('role', 'alert');
      notice.setAttribute('data-nexus-save-error', (error && error.code) ? String(error.code) : 'unknown');
      notice.textContent = saveFailureMessage(error);
      if (notice.style) {
        notice.style.cssText = 'position:fixed;bottom:1rem;left:1rem;z-index:2147483647;padding:.6rem 1rem;background:#322;color:white';
      }
      doc.body.appendChild(notice);
      activeNotice = notice;
      if (typeof root.setTimeout === 'function') {
        activeTimer = root.setTimeout(function () {
          if (activeNotice === notice) { clearNotice(); }
        }, 8000);
      }
    }
    function dispose() {
      closed = true;
      clearNotice();
    }
    return { reportFailure: reportFailure, clearNotice: clearNotice, dispose: dispose };
  }

  function saveImageSource(resourceIO, el, name, ioCtx) {
    if (isCanvasElement(el)) { return resourceIO.saveCanvas(el, { name: name }); }
    if (String(el.tagName || '').toUpperCase() !== 'IMG') {
      return Promise.reject(ioCtx.ioError('invalid_params', 'data-nexus-save="image" requires a canvas or img source.'));
    }
    if (el.complete === false || !(Number(el.naturalWidth) > 0 && Number(el.naturalHeight) > 0)) {
      return Promise.reject(ioCtx.ioError('resource_not_available', 'Image source is not loaded or is broken.'));
    }
    var doc = root && root.document;
    var canvas = doc && typeof doc.createElement === 'function' ? doc.createElement('canvas') : null;
    var context2d = canvas && typeof canvas.getContext === 'function' ? canvas.getContext('2d') : null;
    if (!canvas || !context2d) {
      return Promise.reject(ioCtx.ioError('resource_not_available', 'Canvas context is unavailable for image export.'));
    }
    canvas.width = Number(el.naturalWidth);
    canvas.height = Number(el.naturalHeight);
    try {
      context2d.drawImage(el, 0, 0, canvas.width, canvas.height);
    } catch (error) {
      return Promise.reject(ioCtx.ioError('resource_not_available', (error && error.message) || 'Image source could not be exported.'));
    }
    return resourceIO.saveCanvas(canvas, { name: name });
  }

  function handlePickTrigger(resourceIO, el, ioCtx) {
    return Promise.resolve().then(function () {
      var kind = readKeywordAttr(el, 'data-nexus-pick');
      var accept = readTrimmedAttr(el, 'data-nexus-accept') || null;
      var override = {
        mode: readKeywordAttr(el, 'data-nexus-import'),
        fallbackMode: kind === 'directory' ? 'files' : (kind || 'images'),
        applyMode: readKeywordAttr(el, 'data-nexus-import-mode'),
        fit: readTrimmedAttr(el, 'data-nexus-import-fit'),
        max: readTrimmedAttr(el, 'data-nexus-import-max')
      };
      var targetSelector = readTrimmedAttr(el, 'data-nexus-target');
      var pickOptions = { accept: accept };
      var pickPromise = targetSelector
        ? ioCtx.pickForTarget(kind, pickOptions, true)
        : kind === 'directory' ? resourceIO.importDirectory(pickOptions)
          : kind === 'files' ? resourceIO.pickFiles(pickOptions) : resourceIO.pickImages(pickOptions);
      return pickPromise.then(function (event) {
        if (!event || !targetSelector || !root.document) { return event; }
        var targetEl = root.document.querySelector(targetSelector);
        if (!targetEl) { return event; }
        var ctx = buildAdapterContext(targetEl, event, ioCtx.webui);
        var work = isCanvasElement(targetEl)
          ? canvasAdapterImport(ctx, override)
          : domDefaultImport(ctx, ioCtx, override);
        return Promise.resolve(work).then(function () { return event; });
      });
    });
  }

  function handleSaveTrigger(resourceIO, el, ioCtx) {
    return Promise.resolve().then(function () {
      var kind = readKeywordAttr(el, 'data-nexus-save');
      var sourceSelector = readTrimmedAttr(el, 'data-nexus-source');
      var name = readTrimmedAttr(el, 'data-nexus-name') || null;
      if (!sourceSelector || !root.document) {
        throw ioCtx.ioError('invalid_params', 'data-nexus-save requires data-nexus-source.');
      }
      var sourceEl;
      try { sourceEl = root.document.querySelector(sourceSelector); } catch (error) {
        throw ioCtx.ioError('invalid_params', 'data-nexus-source selector is invalid.');
      }
      if (!sourceEl) {
        throw ioCtx.ioError('invalid_params', 'data-nexus-source did not match any element.');
      }
      if (kind === 'image') { return saveImageSource(resourceIO, sourceEl, name, ioCtx); }
      if (kind === 'json') {
        var value;
        try { value = JSON.parse(sourceText(sourceEl)); } catch (error) {
          throw ioCtx.ioError('invalid_params', 'data-nexus-source text is not valid JSON.');
        }
        return resourceIO.saveJSON(value, { name: name });
      }
      return resourceIO.saveText(sourceText(sourceEl), { name: name });
    }).then(function (result) {
      if (result && result.cancelled === true) { return result; }
      if (result && result.ok === false) {
        throw ioCtx.ioError(result.code || 'write_failed', result.message || 'Save operation failed.');
      }
      return result;
    });
  }

  function bindClickDelegation(resourceIO, ioCtx, scopeRoot, saveNotifier) {
    var target = scopeRoot || (root && root.document);
    if (!target || typeof target.addEventListener !== 'function') { return function () {}; }
    function handleClick(event) {
      var origin = event && event.target;
      if (!origin || typeof origin.closest !== 'function') { return; }
      var pickEl = origin.closest('[data-nexus-pick]');
      if (pickEl) {
        handlePickTrigger(resourceIO, pickEl, ioCtx).then(null, function (error) { recordDomDiagnostic('resource_io_dom_pick_failed', error); });
        return;
      }
      var saveEl = origin.closest('[data-nexus-save]');
      if (saveEl) {
        handleSaveTrigger(resourceIO, saveEl, ioCtx).then(function (result) {
          if (result && result.ok) { saveNotifier.clearNotice(); }
        }, saveNotifier.reportFailure);
      }
    }
    target.addEventListener('click', handleClick, true);
    return function () { target.removeEventListener('click', handleClick, true); };
  }

  // Guards against binding the delegated click listener twice on the same
  // page (spec requirement); enableDOM() tears its own binding down first,
  // which clears this flag, so it can always rebind on request.
  function installClickDelegationOnce(resourceIO, ioCtx, scopeRoot, saveNotifier) {
    if (root && root.__nexusResourceDOMClickBound) { return function () {}; }
    var teardown = bindClickDelegation(resourceIO, ioCtx, scopeRoot, saveNotifier);
    if (root) { root.__nexusResourceDOMClickBound = true; }
    return function () {
      teardown();
      if (root) { root.__nexusResourceDOMClickBound = false; }
    };
  }

  // ---- adapter registry ----
  function installInto(resourceIO, ioCtx) {
    var adapters = new Set();
    var userAdapterPriority = 50;
    var disposed = false;

    function reportDisposeError(error) {
      recordDomDiagnostic('resource_io_adapter_dispose_failed', error);
    }

    function disposeAdapter(adapter) {
      if (typeof adapter.dispose !== 'function') { return; }
      try { Promise.resolve(adapter.dispose()).catch(reportDisposeError); }
      catch (error) { reportDisposeError(error); }
    }

    function unregisterAdapter(adapter) {
      if (adapters.delete(adapter)) { disposeAdapter(adapter); }
    }

    function insertAdapter(adapter) {
      var ordered = Array.from(adapters);
      var previous = ordered.find(function (entry) { return entry.id === adapter.id; });
      ordered.push(adapter);
      // A fresh ordered set keeps new registrations out of an import already in progress.
      adapters = new Set(ordered.sort(function (a, b) { return (b.priority || 0) - (a.priority || 0); }));
      if (previous) { unregisterAdapter(previous); }
    }

    function registerAdapter(adapter) {
      if (!adapter || typeof adapter.id !== 'string' || !adapter.id
        || typeof adapter.canHandle !== 'function' || typeof adapter.import !== 'function') {
        return Promise.reject(ioCtx.ioError('invalid_params', 'registerAdapter requires {id, canHandle(ctx), import(ctx)}.'));
      }
      var normalized = {
        id: adapter.id,
        priority: typeof adapter.priority === 'number' ? adapter.priority : userAdapterPriority,
        canHandle: adapter.canHandle,
        import: adapter.import,
        export: adapter.export,
        dispose: adapter.dispose
      };
      if (disposed) {
        return Promise.reject(ioCtx.ioError('cancelled', 'Cannot register an adapter on a disposed resource IO instance.'));
      }
      insertAdapter(normalized);
      return Promise.resolve({
        unregister: function () { unregisterAdapter(normalized); }
      });
    }

    insertAdapter({
      id: 'nexus.canvas',
      priority: 10,
      canHandle: function (ctx) { return isCanvasElement(ctx.element); },
      import: function (ctx) { return canvasAdapterImport(ctx); }
    });
    insertAdapter({
      id: 'nexus.dom-default',
      priority: 0,
      canHandle: function (ctx) { return !!(ctx.element && ctx.element.hasAttribute && ctx.element.hasAttribute('data-nexus-import')); },
      import: function (ctx) { return domDefaultImport(ctx, ioCtx); }
    });

    function dispatch(dispatchCtx) {
      var ctx = buildAdapterContext(dispatchCtx.element, dispatchCtx.event, dispatchCtx.webui);
      for (var adapter of adapters) {
        if (!adapters.has(adapter)) { continue; }
        var handles = false;
        try { handles = !!adapter.canHandle(ctx); } catch (error) { handles = false; }
        if (handles && adapters.has(adapter)) { return Promise.resolve(adapter.import(ctx)); }
      }
      return Promise.resolve();
    }

    var saveNotifier = createSaveNotifier();
    var teardownClick = installClickDelegationOnce(resourceIO, ioCtx, null, saveNotifier);

    function enableDOM(domOptions) {
      if (disposed) { return Promise.resolve(false); }
      domOptions = domOptions || {};
      teardownClick();
      if (domOptions.enabled === false) { teardownClick = function () {}; return Promise.resolve(false); }
      teardownClick = installClickDelegationOnce(resourceIO, ioCtx, domOptions.root, saveNotifier);
      return Promise.resolve(true);
    }

    function disposeDom() {
      if (disposed) { return; }
      disposed = true;
      var retired = adapters;
      adapters = new Set();
      teardownClick();
      saveNotifier.dispose();
      retired.forEach(disposeAdapter);
    }

    return { dispatch: dispatch, disposeDom: disposeDom, registerAdapter: registerAdapter, enableDOM: enableDOM };
  }

  if (root && typeof root === 'object') {
    root.NEXUS_RESOURCE_DOM_VERSION = VERSION;
  }

  return {
    NEXUS_RESOURCE_DOM_VERSION: VERSION,
    version: VERSION,
    installInto: installInto
  };
}));
