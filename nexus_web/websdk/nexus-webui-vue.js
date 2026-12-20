/*
 * Nexus UI Web Vue adapter.
 *
 * Thin comfort layer over the injected page SDK (window.acquireNexusWebUI()).
 * Copy this file into your plugin web root and load it with a same-origin
 * <script> tag; it registers the global `NexusWebUIVue`. In module builds it
 * is also require()-able (UMD). Vue itself is NOT bundled here: pass your
 * Vue 3 namespace into the factory.
 *
 *   const { useWebUIState } = NexusWebUIVue.createWebUIComposables(Vue);
 *   setup() {
 *     const objects = useWebUIState("blender.objects", { fields: ["id", "type"] });
 *     return { objects: objects.snapshot };
 *   }
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.NexusWebUIVue = factory();
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function createWebUIComposables(vue, webui) {
    if (!vue || typeof vue.shallowRef !== 'function') {
      throw new Error('createWebUIComposables requires Vue 3 (shallowRef).');
    }

    function resolveBridge() {
      if (webui) { return webui; }
      if (typeof window !== 'undefined' && typeof window.acquireNexusWebUI === 'function') {
        return window.acquireNexusWebUI();
      }
      throw new Error('Nexus WebUI bridge is unavailable.');
    }

    function useWebUIState(key, query, options) {
      var store = resolveBridge().state.store(key, query, options);
      // shallowRef matches the store contract: snapshots are replaced whole
      // with reference-stable objects, so deep reactivity would be waste.
      var snapshot = vue.shallowRef(store.getSnapshot());
      var stop = store.subscribe(function (next) { snapshot.value = next; });
      var disposed = false;
      function dispose() {
        if (disposed) { return; }
        disposed = true;
        stop();
        store.dispose();
      }
      // Auto-release with the current effect scope (component unmount). When
      // called outside a scope the caller owns dispose() explicitly.
      var inScope = typeof vue.getCurrentScope !== 'function' || Boolean(vue.getCurrentScope());
      if (inScope && typeof vue.onScopeDispose === 'function') {
        vue.onScopeDispose(dispose);
      }
      return { snapshot: snapshot, store: store, dispose: dispose };
    }

    return { useWebUIState: useWebUIState };
  }

  return { createWebUIComposables: createWebUIComposables };
}));
