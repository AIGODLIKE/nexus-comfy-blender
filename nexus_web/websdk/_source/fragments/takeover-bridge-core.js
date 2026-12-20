  function nowUnixMs() {
    return (root.Date && root.Date.now) ? root.Date.now() : new Date().getTime();
  }
__NEXUS_DIAGNOSTIC_COMMENT__
  function recordDiagnostic(kind, error) {
    var store = root.__nexusHostMessageDiagnostics;
    if (!store || typeof store !== 'object') {
      store = { decodeErrors: 0, handlerErrors: 0, queueDrops: 0, droppedMessages: 0, messages: [] };
      root.__nexusHostMessageDiagnostics = store;
    }
    if (!Array.isArray(store.messages)) { store.messages = []; }
    store.messages.push({
      source: 'receiver',
      direction: '__NEXUS_TAKEOVER_DIRECTION__',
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
    if (__NEXUS_REQUIRED_RESOURCE_OPERATIONS__) { return null; }
    return ops;
  }
