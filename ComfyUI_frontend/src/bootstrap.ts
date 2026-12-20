import { outputPlacementError } from './nexus/outputSession'
import { installEditorTransport } from './nexus/editorTransport'
import { initializeStorage } from './nexus/persistentStorage'
import { showNexusStartupError } from './nexus/startupError'

async function startEditor(): Promise<void> {
  const bridge = window.acquireNexusWebUI()
  await bridge.ready()
  const initialized = await initializeStorage()
  if (!initialized.ok) {
    showNexusStartupError(
      initialized.message,
      '本机保存未能初始化，原记录未清除。请检查磁盘和目录权限后重新打开'
    )
    return
  }

  installEditorTransport()
  await bridge.event.on('plugin.nexus_comfy.close_requested', () => {
    document.getElementById('close')?.click()
  })
  await bridge.event.on('plugin.nexus_comfy.placement_error', (payload) => {
    if (
      payload &&
      typeof payload === 'object' &&
      'message' in payload &&
      typeof payload.message === 'string'
    )
      outputPlacementError.value = { message: payload.message }
  })
  const ready = await bridge.action.call('plugin.nexus_comfy.storage_control', {
    command: 'ready'
  })
  if (
    ready &&
    typeof ready === 'object' &&
    'error' in ready &&
    typeof ready.error === 'string'
  ) {
    showNexusStartupError(ready.error, '插件初始化失败')
    return
  }
  if (initialized.recovered.length) {
    const mode = document.getElementById('nexus-mode')
    if (mode)
      mode.textContent = `迁移保留了 ${initialized.recovered.length} 份同名内容，请在工作流或用户数据目录查看恢复文件。`
  }
  await import('./main')
}

try {
  await startEditor()
} catch (error) {
  showNexusStartupError(error, '插件初始化失败')
}

export {}
