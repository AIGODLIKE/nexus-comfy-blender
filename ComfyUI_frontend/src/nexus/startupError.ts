import { getErrorMessage } from '@/utils/errorUtil'

export function showNexusStartupError(
  error: unknown,
  prefix = '节点编辑器启动失败'
): void {
  const loader = document.querySelector('#nexus-window > #splash-loader')
  if (!loader) return
  loader.id = 'nexus-startup-error'
  loader.textContent = `${prefix}：${getErrorMessage(error) || String(error)}`
}
