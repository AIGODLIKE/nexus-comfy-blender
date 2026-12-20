export function isNexusHost(): boolean {
  return typeof window.acquireNexusWebUI === 'function'
}
