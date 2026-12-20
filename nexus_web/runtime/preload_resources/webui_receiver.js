(function(parameters){
  'use strict';
  var queue = [], bytes = 0, processing = 0, timer = 0;
  var dispatchers = Object.create(null);
  var diagnostics = {decodeErrors:0,handlerErrors:0,queueDrops:0,droppedMessages:0,messages:[]};
  var disposed = false, flushScheduled = false;
  var maxQueue = 128, maxBytes = 512 * 1024;
  function now() { return performance.now(); }
  function diag(entry) {
    entry.source = 'receiver'; entry.atUnixMs = Date.now();
    diagnostics.messages.push(entry);
    if (diagnostics.messages.length > 64) { diagnostics.messages.shift(); }
  }
  function decode(raw) {
    var binary = atob(raw);
    var data = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i += 1) { data[i] = binary.charCodeAt(i); }
    return JSON.parse(new TextDecoder('utf-8', {fatal:true}).decode(data));
  }
  function fail(kind, complete) {
    if (disposed) { return false; }
    diag({direction:'host_to_page',kind:kind,errorCode:'invalid_message'});
    try { if (complete) { complete(false); } }
    finally {
      try { parameters.communicationFailed(); }
      finally { dispose(); }
    }
    return false;
  }
  function expired() {
    if (queue.length && now() - queue[0].at >= 1000) {
      fail('receiver.expired', queue[0].complete); return true;
    }
    return disposed;
  }
  function armDeadline() {
    if (timer) { window.clearTimeout(timer); timer = 0; }
    if (!disposed && queue.length) {
      timer = window.setTimeout(function() {
        timer = 0;
        if (!expired()) { armDeadline(); }
      }, Math.max(1, 1000 - (now() - queue[0].at)));
    }
  }
  function dispatch(envelope) {
    var handlers = (dispatchers[envelope.channel] || []).slice();
    if (!handlers.length) { return false; }
    for (var index = 0; !disposed && index < handlers.length; index += 1) {
      try { handlers[index](envelope); }
      catch (error) {
        diagnostics.handlerErrors += 1;
        diag({direction:'host_to_page',channel:envelope.channel,
              kind:envelope.kind || '',errorCode:'handler_exception'});
      }
    }
    return !disposed;
  }
  function dispatchEntry(entry) {
    queue.shift(); processing += 1;
    try { if (dispatch(entry.envelope)) { entry.complete(true); } }
    finally { processing -= 1; if (!disposed) { bytes -= entry.bytes; } }
  }
  function dispatchable(entry, spent) {
    return (dispatchers[entry.envelope.channel] || []).length && spent + entry.bytes <= 64 * 1024;
  }
  function flush() {
    flushScheduled = false;
    if (expired()) { return; }
    var count = 0, spent = 0;
    while (!disposed && queue.length && count < 16) {
      var entry = queue[0];
      if (!dispatchable(entry, spent)) { break; }
      if (now() - entry.at >= 1000) { fail('receiver.expired', entry.complete); return; }
      dispatchEntry(entry);
      spent += entry.bytes; count += 1;
    }
    armDeadline();
    if (!disposed && queue.length && (dispatchers[queue[0].envelope.channel] || []).length) { scheduleFlush(); }
  }
  function scheduleFlush() {
    if (disposed || flushScheduled) { return; }
    flushScheduled = true;
    Promise.resolve().then(flush).catch(function() { fail('receiver.failed'); });
  }
  function validInput(raw, complete) {
    return typeof complete === 'function' && !expired() && typeof raw === 'string' && raw.length > 0 &&
      raw.length <= 43692 && queue.length + processing < maxQueue && bytes + raw.length <= maxBytes;
  }
  function validEnvelope(envelope) {
    return envelope && !Array.isArray(envelope) && typeof envelope.channel === 'string' && envelope.channel;
  }
  function receive(raw, complete) {
    if (disposed) { return false; }
    if (!validInput(raw, complete)) { return fail('receiver.full', complete); }
    var envelope;
    try { envelope = decode(raw); }
    catch (error) { diagnostics.decodeErrors += 1; return fail('decode_failed', complete); }
    if (!validEnvelope(envelope)) {
      return fail('receiver.invalid', complete);
    }
    queue.push({envelope:envelope,complete:complete,bytes:raw.length,at:now()});
    bytes += raw.length;
    armDeadline(); scheduleFlush(); return true;
  }
  function register(channel, handler) {
    if (disposed || typeof handler !== 'function' || expired()) { return; }
    (dispatchers[channel] = dispatchers[channel] || []).push(handler);
    scheduleFlush();
  }
  function dispose() {
    if (disposed) { return; }
    disposed = true; queue = []; bytes = 0; flushScheduled = false;
    if (timer) { window.clearTimeout(timer); timer = 0; }
    Object.keys(dispatchers).forEach(function(channel) { delete dispatchers[channel]; });
    var failure;
    try { window.removeEventListener('pagehide', dispose); }
    catch (error) { failure = {error:error}; }
    Object.keys(exports).forEach(function(name) {
      try { if (window[name] === exports[name]) { delete window[name]; } }
      catch (error) { failure = failure || {error:error}; }
    });
    if (failure) { throw failure.error; }
  }
  var exports = {
    __nexusHostMessageDispatchers: dispatchers,
    __nexusHostMessageDiagnostics: diagnostics,
    registerHostMessageHandler: register,
    __nexusHostMessageDispose: dispose
  };
  try {
    parameters.registerReceiver(1, receive);
    Object.keys(exports).forEach(function(name) { window[name] = exports[name]; });
    window.addEventListener('pagehide', dispose, {once:true});
    return dispose;
  } catch (error) {
    try { dispose(); } finally { throw error; }
  }
});
