import { ref, watch } from 'vue'
import { z } from 'zod'

import { api } from '@/scripts/api'
import { reportError } from '@/platform/telemetry/reportError'
import { remoteConfig } from '@/platform/remoteConfig/remoteConfig'

import { clearCloudMedia, cloudResourceRequest } from './resourceTransport'
import { agentFeatures } from './agentTransport'
import {
  cloudCapabilities,
  refreshCloudSession,
  resourceSessionKey
} from './cloudSession'

export async function refreshCloudFeatures({
  signal,
  refresh = false
}: { signal?: AbortSignal; refresh?: boolean } = {}): Promise<void> {
  const session = resourceSessionKey()
  try {
    await refreshCloudSession()
    const response = await cloudResourceRequest('/api/features', signal, {
      refresh
    })
    if (!response.ok) return
    const flags = z.record(z.string(), z.unknown()).parse(await response.json())
    signal?.throwIfAborted()
    if (session !== resourceSessionKey()) return
    const quota = z
      .object({
        allowance: z.number().int().nonnegative(),
        remaining: z.number().int().nonnegative(),
        used: z.number().int().nonnegative()
      })
      .safeParse(flags.free_tier_balance)
    remoteConfig.value = {
      ...remoteConfig.value,
      free_tier_balance: quota.success ? quota.data : undefined
    }
    const { free_tier_balance: _balance, ...features } = flags
    api.serverFeatureFlags.value = agentFeatures({
      ...api.serverFeatureFlags.value,
      ...features,
      asset_deletion_enabled: cloudCapabilities.value?.assetWrite === true,
      model_upload_button_enabled: false
    })
    api.serverFeatureFlagsSettled.value = true
  } catch (error) {
    if (!(error instanceof DOMException && error.name === 'AbortError'))
      reportError(error, {
        surface: 'assets',
        errorType: 'error_loading_resource'
      })
  }
}

export const cloudBalance = ref<{
  amount_micros?: number
  effective_balance_micros?: number
} | null>(null)

export async function refreshNexusBalance(): Promise<void> {
  const session = resourceSessionKey()
  try {
    const response = await cloudResourceRequest(
      '/api/billing/balance',
      undefined,
      { refresh: true }
    )
    if (!response.ok) {
      if (session === resourceSessionKey()) cloudBalance.value = null
      return
    }
    const parsed = z
      .object({
        amount_micros: z.number().finite().optional(),
        effective_balance_micros: z.number().finite().optional()
      })
      .safeParse(await response.json())
    if (session === resourceSessionKey())
      cloudBalance.value = parsed.success ? parsed.data : null
  } catch {
    if (session === resourceSessionKey()) cloudBalance.value = null
  }
}

export function initializeCloudResources(): () => void {
  const stop = watch(
    resourceSessionKey,
    (_key, _old, onCleanup) => {
      const controller = new AbortController()
      onCleanup(() => controller.abort())
      clearCloudMedia()
      cloudBalance.value = null
      remoteConfig.value = {
        ...remoteConfig.value,
        free_tier_balance: undefined
      }
      api.serverFeatureFlags.value = agentFeatures({
        ...api.serverFeatureFlags.value,
        assets: false,
        agent: undefined
      })
      void refreshCloudFeatures({ signal: controller.signal })
    },
    { immediate: true }
  )
  const refresh = () => void refreshCloudFeatures({ refresh: true })
  const stopCredential = watch(
    () => cloudCapabilities.value?.revision,
    (revision, previous) => {
      if (revision && previous && revision !== previous)
        void api.reconnectSocket()
    }
  )
  window.addEventListener('focus', refresh)
  api.addEventListener('feature_flags', refresh)
  return () => {
    stop()
    stopCredential()
    window.removeEventListener('focus', refresh)
    api.removeEventListener('feature_flags', refresh)
  }
}
