import { z } from 'zod'

import { t } from '@/i18n'
import { assetService } from '@/platform/assets/services/assetService'
import {
  getSelectedModelsMetadata,
  isNodeAndAncestorsActive
} from '@/platform/workflow/core/utils/modelRequirements'
import { flattenWorkflowNodes } from '@/platform/workflow/core/utils/workflowFlattening'
import type { FlattenableWorkflowGraph } from '@/platform/workflow/core/utils/workflowFlattening'
import { isAssetInstalled } from '@/platform/workflowErrors/missingModel/missingModelScan'
import type { ComfyWorkflowJSON } from '@/platform/workflow/validation/schemas/workflowSchema'
import { zComfyNode } from '@/platform/workflow/validation/schemas/workflowSchema'
import { api } from '@/scripts/api'
import { parseAnnotatedPath } from '@/utils/createAnnotatedPath'

import { cloudResourceRequest, resolveCloudMedia } from './resourceTransport'

const inputValues = z.union([
  z.array(z.unknown()),
  z.record(z.string(), z.unknown())
])

const maxModelLookups = 4

export async function prepareCloudTemplate(
  workflow: FlattenableWorkflowGraph & Pick<ComfyWorkflowJSON, 'models'>,
  signal: AbortSignal,
  { restoreNamed = false }: { restoreNamed?: boolean } = {}
): Promise<
  { ok: true } | { ok: false; message: string; replaceable?: boolean }
> {
  try {
    const flattened = flattenWorkflowNodes(workflow)
    const byId = new Map(flattened.map((node) => [String(node.id), node]))
    const nodes = flattened
      .filter((node) => isNodeAndAncestorsActive(node, byId))
      .map((node) => {
        const named = restoreNamed
          ? z
              .object({
                widgets_values_named: z
                  .record(z.string(), z.unknown())
                  .optional()
              })
              .parse(node).widgets_values_named
          : undefined
        return { ...node, widgets_values: named ?? node.widgets_values }
      })
    const required = [
      ...(getSelectedModelsMetadata({
        type: '',
        properties: { models: workflow.models },
        widgets_values: nodes.flatMap((node) =>
          Object.values(node.widgets_values ?? {})
        )
      }) ?? []),
      ...nodes.flatMap((node) => getSelectedModelsMetadata(node) ?? [])
    ]
    if (
      !required.length &&
      !nodes.some((node) =>
        ['LoadImage', 'LoadImageMask', 'LoadVideo', 'LoadAudio'].includes(
          node.type
        )
      )
    )
      return { ok: true }
    const features = await cloudResourceRequest('/api/features', signal)
    if (!features.ok) {
      const error: unknown = await features.json()
      return {
        ok: false,
        message:
          typeof error === 'object' &&
          error !== null &&
          'error' in error &&
          typeof error.error === 'string'
            ? error.error
            : t('nexus.resourceUnavailable')
      }
    }
    const value: unknown = await features.json()
    signal.throwIfAborted()
    if (
      typeof value !== 'object' ||
      value === null ||
      !('assets' in value) ||
      value.assets !== true
    )
      return { ok: false, message: t('nexus.resourceUnavailable') }
    api.serverFeatureFlags.value = {
      ...api.serverFeatureFlags.value,
      assets: true
    }
    if (required.length) {
      const candidates = required.map((model) => ({
        name: model.name,
        hash: model.hash,
        hashType: model.hash_type
      }))
      const lookups = new Map(
        candidates.map(({ name, hash, hashType }) => {
          if (hash && hashType) {
            const value = `${hashType}:${hash}`
            return [`hash:${value}`, { hash: value }] as const
          }
          const filename = name.split(/[\\/]/).at(-1) ?? name
          return [`name:${filename}`, { nameContains: filename }] as const
        })
      )
      let absent = candidates
      if (lookups.size <= maxModelLookups) {
        const matches = await Promise.all(
          [...lookups.values()].map(async (filters) => {
            try {
              const page = await assetService.getAssetsPageByTag(
                'models',
                true,
                {
                  ...filters,
                  limit: 20,
                  signal
                }
              )
              return page.assets
            } catch {
              signal.throwIfAborted()
              return []
            }
          })
        )
        const assets = matches.flat()
        absent = absent.filter((model) => !isAssetInstalled(model, assets))
      }
      if (absent.length) {
        const assets = await assetService.getAllAssetsByTag('models', true, {
          signal
        })
        absent = absent.filter((model) => !isAssetInstalled(model, assets))
      }
      signal.throwIfAborted()
      if (absent.length)
        return {
          ok: false,
          message: t('nexus.templateModelsUnavailable', {
            models: [...new Set(absent.map((model) => model.name))].join('、')
          })
        }
    }
    const inputs = nodes.flatMap((node) => {
      const widget = (
        {
          LoadImage: 'image',
          LoadImageMask: 'image',
          LoadVideo: 'file',
          LoadAudio: 'audio'
        } as Record<string, string>
      )[node.type]
      if (
        !widget ||
        zComfyNode.shape.inputs
          .parse('inputs' in node ? node.inputs : undefined)
          ?.some((input) => input.name === widget && input.link != null)
      )
        return []
      const values = inputValues.parse(node.widgets_values ?? [])
      const file = Array.isArray(values) ? values[0] : values[widget]
      if (typeof file !== 'string' || !file) return ['missing-input:']
      const { filepath, rootFolder } = parseAnnotatedPath(file, 'input')
      const split = filepath.lastIndexOf('/')
      const params = new URLSearchParams({
        filename: filepath.slice(split + 1),
        type: rootFolder,
        subfolder: split >= 0 ? filepath.slice(0, split) : ''
      })
      return [api.apiURL('/view?' + params)]
    })
    if (inputs.includes('missing-input:'))
      return {
        ok: false,
        replaceable: true,
        message: t('nexus.missingInputsConfirm')
      }
    const previews = await Promise.all(
      [...new Set(inputs)].map((url) => resolveCloudMedia(url, signal))
    )
    const failed = previews.find((preview) => !preview.ok)
    if (failed)
      return {
        ...failed,
        replaceable: failed.status === 404 || failed.status === 410
      }
    signal.throwIfAborted()
    return { ok: true }
  } catch (error) {
    signal.throwIfAborted()
    return {
      ok: false,
      message: error instanceof Error ? error.message : String(error)
    }
  }
}
