(async function confirmPage() {
    const bridge = window.acquireNexusWebUI();
    await bridge.ready();
    const token = await bridge.action.call("plugin.runtime.challenge", {});
    await bridge.action.call("plugin.runtime.confirm", { token });
})();
