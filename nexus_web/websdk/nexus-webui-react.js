/*
 * Nexus UI Web React adapter.
 *
 * Thin comfort layer over the injected page SDK (window.acquireNexusWebUI()).
 * Copy this file into your plugin web root and load it with a same-origin
 * <script> tag; it registers the global `NexusWebUIReact`. In module builds it
 * is also require()-able (UMD). React itself is NOT bundled here: pass your
 * React 18+ namespace into the factory so this file stays framework-version
 * agnostic and works without a bundler.
 *
 *   const { useWebUIState } = NexusWebUIReact.createWebUIHooks(React);
 *   function Panel() {
 *     const objects = useWebUIState("blender.objects", { fields: ["id", "type"] });
 *     return objects.loading ? <p>加载中…</p> : <p>{objects.items.length}</p>;
 *   }
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.NexusWebUIReact = factory();
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  var placeholderCache = Object.create(null);

  // Pre-store placeholder returned while React renders before the subscribe
  // effect has created a matching store (including the first render after
  // switching key, query, or options). Cached per key+shape so repeated
  // getSnapshot calls in one render pass return the same reference
  // (useSyncExternalStore treats a fresh object as a state change and would
  // re-render forever).
  function placeholderSnapshot(key, shape) {
    var normalizedKey = String(key || '');
    var cacheKey = normalizedKey + '\u0000' + shape;
    if (!placeholderCache[cacheKey]) {
      var base = { key: normalizedKey, loading: true, error: null, snapshotRevision: 0 };
      if (shape === 'item') {
        base.item = null;
      } else {
        base.items = Object.freeze([]);
        base.ids = Object.freeze([]);
        base.entities = Object.freeze(Object.create(null));
        base.truncated = false;
        base.nextCursor = null;
      }
      placeholderCache[cacheKey] = Object.freeze(base);
    }
    return placeholderCache[cacheKey];
  }

  function serializeStoreKey(key, shape, query, options) {
    return JSON.stringify([
      String(key || ''),
      shape,
      query === undefined ? null : query,
      options === undefined ? null : options
    ]);
  }

  function createWebUIHooks(React, webui) {
    if (!React || typeof React.useSyncExternalStore !== 'function') {
      throw new Error('createWebUIHooks requires React 18+ (useSyncExternalStore).');
    }

    function resolveBridge() {
      if (webui) { return webui; }
      if (typeof window !== 'undefined' && typeof window.acquireNexusWebUI === 'function') {
        return window.acquireNexusWebUI();
      }
      throw new Error('Nexus WebUI bridge is unavailable.');
    }

    function useWebUIState(key, query, options) {
      var shape = options && options.shape === 'item' ? 'item' : 'list';
      // Serialized identity: a new key/query/options combination re-subscribes,
      // an equivalent literal does not. Tutorial-level policy; hoist the query
      // object out of the component if you need to skip the stringify cost.
      var storeKey = serializeStoreKey(key, shape, query, options);
      var active = React.useRef(null);

      // The store is created inside subscribe (not render) so StrictMode's
      // mount/unmount/mount cycle and interrupted renders never leak stores.
      var subscribe = React.useCallback(function (onStoreChange) {
        var store = resolveBridge().state.store(key, query, options);
        var entry = { store: store, storeKey: storeKey };
        var stop;
        try {
          active.current = entry;
          stop = store.subscribe(function () { onStoreChange(); });
        } catch (error) {
          if (active.current === entry) { active.current = null; }
          store.dispose();
          throw error;
        }
        return function () {
          try {
            stop();
          } finally {
            store.dispose();
            if (active.current === entry) { active.current = null; }
          }
        };
      }, [storeKey]); // eslint-disable-line react-hooks/exhaustive-deps

      var getSnapshot = React.useCallback(function () {
        var entry = active.current;
        if (entry && entry.storeKey === storeKey) {
          return entry.store.getSnapshot();
        }
        return placeholderSnapshot(key, shape);
      }, [storeKey]); // eslint-disable-line react-hooks/exhaustive-deps

      return React.useSyncExternalStore(subscribe, getSnapshot);
    }

    return { useWebUIState: useWebUIState };
  }

  return { createWebUIHooks: createWebUIHooks };
}));
