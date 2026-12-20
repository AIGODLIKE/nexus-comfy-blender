;(function () {
  'use strict'

  const closeButton = document.getElementById('close')
  closeButton.addEventListener('click', async () => {
    if (closeButton.disabled) return
    closeButton.disabled = true
    try {
      if (window.canCloseNexusInputs && !(await window.canCloseNexusInputs()))
        return
      document.body.inert = true
      if (window.flushNexusStorage && !(await window.flushNexusStorage())) {
        closeButton.title = '草稿保存失败，请先重试保存或导出文件。'
        return
      }
      const result = await window
        .acquireNexusWebUI()
        .action.call('plugin.nexus_comfy.storage_control', { command: 'closing' })
      if (result.error) {
        closeButton.title = result.error
        return
      }
      await window.acquireNexusWebUI().window.close()
    } catch (error) {
      closeButton.title = '关闭失败：' + (error.message || String(error))
    } finally {
      document.body.inert = false
      closeButton.disabled = false
    }
  })
})()
