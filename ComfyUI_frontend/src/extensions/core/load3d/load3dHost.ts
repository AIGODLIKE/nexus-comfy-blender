import type { Load3dHost } from '@comfyorg/viewport3d/load3d/interfaces'

import Load3dUtils from '@/extensions/core/load3d/Load3dUtils'
import { useSettingStore } from '@/platform/settings/settingStore'
import { api } from '@/scripts/api'
import type Load3d from '@comfyorg/viewport3d/load3d/Load3d'
import type { LGraphNode } from '@/lib/litegraph/src/LGraphNode'
import { isNexusHost } from '@/nexus/environment'
import { cloudMediaRoute, resolveCloudMedia } from '@/nexus/resourceTransport'
import { downloadBlob } from '@/base/common/downloadUtil'
import { t } from '@/i18n'
import { reportError } from '@/platform/telemetry/reportError'

const ROOT_FOLDERS = new Set(['temp', 'output'])

function resolveImageURL(uploadPath: string): string {
  const [subfolder, filename] = Load3dUtils.splitFilePath(uploadPath)
  const url = ROOT_FOLDERS.has(subfolder)
    ? Load3dUtils.getResourceURL('', filename, subfolder)
    : Load3dUtils.getResourceURL(subfolder, filename, 'input')
  return url.startsWith('/api') ? url : '/api' + url
}

export const load3dHost: Load3dHost = {
  async fetchApi(route, init) {
    if (!cloudMediaRoute(route, { preview: false }))
      return api.fetchApi(route, init)
    const resolved = await resolveCloudMedia(route, init.signal ?? undefined, {
      preview: false
    })
    if (!resolved.ok)
      return new Response(JSON.stringify({ error: resolved.message }), {
        status: resolved.status ?? 503
      })
    return fetch(resolved.url, init)
  },
  getPLYEngine: () => useSettingStore().get('Comfy.Load3D.PLYEngine'),
  resolveImageURL
}

export function adaptNexusLoad3d(
  instance: Load3d,
  node?: LGraphNode | null
): void {
  if (!isNexusHost()) return
  const load = instance.loadModel.bind(instance)
  instance.loadModel = (url, originalFileName, options) => {
    const parsed = new URL(url, document.baseURI)
    const stored = node?.properties.nexus_media_name
    const filename = parsed.searchParams.get('filename')
    const name =
      originalFileName ||
      (stored &&
      typeof stored === 'object' &&
      'ref' in stored &&
      stored.ref === filename &&
      'name' in stored &&
      typeof stored.name === 'string'
        ? stored.name
        : filename) ||
      undefined
    return load(url, name, options)
  }
}

export async function exportLoad3dModel(
  instance: Load3d,
  format: string
): Promise<boolean> {
  const url = isNexusHost() ? instance.modelManager.originalURL : null
  if (
    !isNexusHost() ||
    !instance.getCurrentModel() ||
    !url ||
    !cloudMediaRoute(url, { preview: false }) ||
    instance.getSourceFormat() !== format
  ) {
    try {
      await instance.exportModel(format)
      return true
    } catch (error) {
      reportError(error, {
        surface: 'assets',
        errorType: 'error_exporting_model'
      })
      return false
    }
  }
  instance.eventManager.emitEvent(
    'exportLoadingStart',
    t('load3d.exportingModel')
  )
  try {
    const response = await load3dHost.fetchApi(url, {})
    if (!response.ok) {
      reportError(new Error(`Model download failed (${response.status})`), {
        surface: 'assets',
        errorType: 'error_exporting_model'
      })
      return false
    }
    downloadBlob(
      `${instance.modelManager.originalFileName || 'model'}.${format}`,
      await response.blob()
    )
    return true
  } catch (error) {
    reportError(error, {
      surface: 'assets',
      errorType: 'error_exporting_model'
    })
    return false
  } finally {
    instance.eventManager.emitEvent('exportLoadingEnd', null)
  }
}
