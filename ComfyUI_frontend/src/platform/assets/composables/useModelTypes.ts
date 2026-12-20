import { createSharedComposable } from '@vueuse/core'
import { ref, shallowRef, watch } from 'vue'

import { api } from '@/scripts/api'
import { t } from '@/i18n'
import { reportError } from '@/platform/telemetry/reportError'
import { isNexusHost } from '@/nexus/environment'
import { resourceSessionKey } from '@/nexus/cloudSession'

/**
 * Format folder name to display name
 * Converts "upscale_models" -> "Upscale Model"
 * Converts "loras" -> "LoRA"
 */
function formatDisplayName(folderName: string): string {
  // Special cases for acronyms and proper nouns
  const specialCases: Record<string, string> = {
    loras: 'LoRA',
    ipadapter: 'IP-Adapter',
    sams: 'SAM',
    clip_vision: 'CLIP Vision',
    animatediff_motion_lora: 'AnimateDiff Motion LoRA',
    animatediff_models: 'AnimateDiff Model',
    vae: 'VAE',
    sam2: 'SAM 2',
    controlnet: 'ControlNet',
    gligen: 'GLIGEN'
  }

  if (specialCases[folderName]) {
    return specialCases[folderName]
  }

  return folderName
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

interface ModelTypeOption {
  name: string // Display name
  value: string // Actual tag value
}

const DISALLOWED_MODEL_TYPES = ['nlf'] as const

/**
 * Composable for fetching and managing model types from the API
 * Uses shared state to ensure data is only fetched once
 */
export const useModelTypes = createSharedComposable(() => {
  const modelTypes = ref<ModelTypeOption[]>([])
  const isLoading = ref(false)
  const error = shallowRef<unknown>()
  let loaded = false
  let requested = false
  let generation = 0

  if (isNexusHost())
    watch(
      resourceSessionKey,
      () => {
        generation++
        loaded = false
        isLoading.value = false
        modelTypes.value = []
        error.value = undefined
        if (requested) void fetchModelTypes()
      },
      { flush: 'sync' }
    )

  async function fetchModelTypes() {
    requested = true
    if (loaded || isLoading.value) return
    const current = generation
    isLoading.value = true
    error.value = undefined
    try {
      const response = await api.getModelFolders()
      if (current !== generation) return
      if (response === undefined) {
        error.value = t('sideToolbar.modelLibraryLoadFailed')
        return
      }
      modelTypes.value = response
        .filter(
          (folder) =>
            !DISALLOWED_MODEL_TYPES.includes(
              folder.name as (typeof DISALLOWED_MODEL_TYPES)[number]
            )
        )
        .map((folder) => ({
          name: formatDisplayName(folder.name),
          value: folder.name
        }))
        .sort((a, b) => a.name.localeCompare(b.name))
      loaded = true
    } catch (cause) {
      if (current !== generation) return
      error.value = cause
      reportError(cause, {
        surface: 'assets',
        errorType: 'error_loading_model_folders'
      })
    } finally {
      if (current === generation) isLoading.value = false
    }
  }

  return {
    modelTypes,
    isLoading,
    error,
    fetchModelTypes
  }
})
