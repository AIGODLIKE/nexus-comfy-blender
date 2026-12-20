    function resolveBridge() {
      if (webui) { return webui; }
      if (typeof window !== 'undefined' && typeof window.acquireNexusWebUI === 'function') {
        return window.acquireNexusWebUI();
      }
      throw new Error('Nexus WebUI bridge is unavailable.');
    }
