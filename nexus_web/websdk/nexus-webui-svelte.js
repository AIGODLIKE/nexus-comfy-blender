/*
 * Nexus UI Web Svelte adapter.
 *
 * Thin comfort layer over the injected page SDK (window.acquireNexusWebUI()).
 * Copy this file into your plugin web root and load it with a same-origin
 * <script> tag; it registers the global `NexusWebUISvelte`. In module builds
 * it is also require()-able (UMD). No Svelte import is needed: the returned
 * object already satisfies the Svelte store contract (subscribe(run) calls
 * run immediately with the current value and returns an unsubscriber), so
 * `$store` auto-subscription works directly.
 *
 *   const { stateStore } = NexusWebUISvelte.createWebUIStores();
 *   const objects = stateStore("blender.objects", { fields: ["id", "type"] });
 *   // in a component:  {#if $objects.loading} … {:else} {$objects.items.length} {/if}
 *   // call objects.dispose() in onDestroy when the window section goes away.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.NexusWebUISvelte = factory();
  }
}(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  function createWebUIStores(webui) {
    function resolveBridge() {
      if (webui) { return webui; }
      if (typeof window !== 'undefined' && typeof window.acquireNexusWebUI === 'function') {
        return window.acquireNexusWebUI();
      }
      throw new Error('Nexus WebUI bridge is unavailable.');
    }

    function stateStore(key, query, options) {
      var store = resolveBridge().state.store(key, query, options);
      return {
        subscribe: function (run) {
          // Drop the SDK meta argument: Svelte's run callback expects the
          // store value alone.
          return store.subscribe(function (snapshot) { run(snapshot); });
        },
        getSnapshot: store.getSnapshot,
        dispose: store.dispose
      };
    }

    return { stateStore: stateStore };
  }

  return { createWebUIStores: createWebUIStores };
}));
