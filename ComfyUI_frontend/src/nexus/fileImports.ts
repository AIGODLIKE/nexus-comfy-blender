import { t } from '@/i18n'
import { app } from '@/scripts/app'
import { LGraphNode } from '@/lib/litegraph/src/litegraph'
import { useToast } from '@/components/ui/toast/toastStore'
import { reportError } from '@/platform/telemetry/reportError'

import type { NexusImportEvent } from './bridge'
import { runBridgeOperation } from './bridge'
import {
  resourceSessionKey,
  nexusInputStamp,
  pendingInputReads
} from './cloudSession'

export async function installNexusFileImports(): Promise<() => void> {
  const bridge = window.acquireNexusWebUI()
  let active = true
  const releaseUnread = (
    event: NexusImportEvent,
    ids = event.binaries.map((entry) => entry.item.itemId)
  ) => {
    if (!event.importId || !ids.length) return
    const importId = event.importId
    void runBridgeOperation(() =>
      bridge.resource.reportImport([
        {
          importId,
          traceId: event.traceId,
          receipt: 'released',
          itemIds: ids,
          ok: true
        }
      ])
    ).catch((error) =>
      reportError(error, {
        surface: 'assets',
        errorType: 'error_loading_resource'
      })
    )
  }
  const handle = await bridge.resourceIO.onImport((event) => {
    if (!['drop', 'paste', 'paste_files', 'paste_image'].includes(event.source))
      return
    const focus = document.activeElement
    if (
      event.source !== 'drop' &&
      focus instanceof HTMLElement &&
      (focus.isContentEditable || ['INPUT', 'TEXTAREA'].includes(focus.tagName))
    ) {
      releaseUnread(event)
      return
    }
    const graph = app.canvas.graph
    const point = event.placement.clientPoint
    let node: LGraphNode | undefined
    if (event.source === 'drop' && point) {
      const canvas = app.canvas.canvas
      const rect = canvas.getBoundingClientRect()
      if (
        point.x >= rect.left &&
        point.x <= rect.right &&
        point.y >= rect.top &&
        point.y <= rect.bottom
      ) {
        const [x, y] = app.canvas.convertEventToCanvasOffset(
          new MouseEvent('mousemove', { clientX: point.x, clientY: point.y })
        )
        node = graph?.getNodeOnPos(x, y) ?? undefined
      }
    } else if (event.source !== 'drop') {
      const selected = [...app.canvas.selectedItems].filter(
        (item) => item instanceof LGraphNode
      )
      if (selected.length === 1) node = selected[0]
    }
    if (!node?.pasteFiles) {
      releaseUnread(event)
      useToast().warning(t('nexus.inputTargetMissing'))
      return
    }
    const target = node
    const stamp = nexusInputStamp(node)
    pendingInputReads.value++
    const session = resourceSessionKey()
    const signature = JSON.stringify(
      target.widgets?.map((widget) => widget.value)
    )
    void (async () => {
      const files: File[] = []
      try {
        for (const item of event.files) {
          if (event.rejected.some((rejected) => rejected.name === item.name))
            continue
          if (item.byteLength > 64 * 1024 * 1024 || item.byteLength <= 0) {
            useToast().warning(t('nexus.uploadSizeLimit'))
            continue
          }
          const bytes = await bridge.resource.arrayBuffer(item.resourceRef)
          const bitmapExtension = (
            {
              'image/png': '.png',
              'image/jpeg': '.jpg',
              'image/webp': '.webp'
            } as Record<string, string>
          )[item.mime]
          const name =
            event.source === 'paste_image' &&
            !/\.[a-z0-9]+$/i.test(item.name) &&
            bitmapExtension
              ? `${item.name || 'clipboard'}${bitmapExtension}`
              : item.name
          files.push(new File([bytes], name, { type: item.mime }))
        }
        if (
          !active ||
          stamp !== nexusInputStamp(target) ||
          session !== resourceSessionKey() ||
          target.graph !== graph ||
          graph?.getNodeById(target.id) !== target ||
          signature !==
            JSON.stringify(target.widgets?.map((widget) => widget.value))
        )
          return
        if (files.length) target.pasteFiles?.(files)
      } catch (error) {
        useToast().error(
          t('g.uploadFailed', {
            reason: error instanceof Error ? error.message : String(error)
          })
        )
      } finally {
        releaseUnread(event)
        pendingInputReads.value--
      }
    })()
  })
  return () => {
    active = false
    void handle.release()
  }
}
