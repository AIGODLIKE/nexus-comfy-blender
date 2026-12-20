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
