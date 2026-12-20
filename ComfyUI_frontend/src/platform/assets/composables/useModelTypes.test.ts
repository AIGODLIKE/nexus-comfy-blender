import { effectScope } from 'vue'
import { expect, it, onTestFinished, vi } from 'vitest'

import { api } from '@/scripts/api'
import {
  outputConnected,
  outputIdentity,
  outputAuthMode
} from '@/nexus/outputSession'

import { useModelTypes } from './useModelTypes'

vi.mock(import('@/scripts/api'))

it('discards a late model directory response when the selected API credential changes', async () => {
  vi.stubGlobal('acquireNexusWebUI', vi.fn())
  const previous = [
    outputConnected.value,
    outputIdentity.value,
    outputAuthMode.value
  ] as const
  outputConnected.value = true
  outputAuthMode.value = 'api'
  outputIdentity.value = 'api:first'
  const scope = effectScope()
  onTestFinished(() => {
    scope.stop()
    ;[outputConnected.value, outputIdentity.value, outputAuthMode.value] =
      previous
  })
  let finish!: (value: Awaited<ReturnType<typeof api.getModelFolders>>) => void
  vi.mocked(api.getModelFolders).mockReturnValueOnce(
    new Promise((resolve) => {
      finish = resolve
    })
  )
  const types = scope.run(() => useModelTypes())!
  const old = types.fetchModelTypes()
  vi.mocked(api.getModelFolders).mockResolvedValueOnce([
    { name: 'loras', folders: [] }
  ])
  outputIdentity.value = 'api:second'
  await vi.waitFor(() =>
    expect(types.modelTypes.value).toEqual([{ name: 'LoRA', value: 'loras' }])
  )
  finish([{ name: 'checkpoints', folders: [] }])
  await old
  expect(types.modelTypes.value).toEqual([{ name: 'LoRA', value: 'loras' }])
  expect(types.error.value).toBeUndefined()
})

it('keeps a failed model directory read retryable instead of treating it as an empty library', async () => {
  const scope = effectScope()
  onTestFinished(() => scope.stop())
  const types = scope.run(() => useModelTypes())!
  vi.mocked(api.getModelFolders)
    .mockResolvedValueOnce(undefined)
    .mockResolvedValueOnce([
      { name: 'checkpoints', folders: [], extensions: ['.safetensors'] }
    ])
  await types.fetchModelTypes()
  expect(types.error.value).toBeTruthy()
  expect(types.isLoading.value).toBe(false)
  await types.fetchModelTypes()
  expect(types.error.value).toBeUndefined()
  expect(types.modelTypes.value).toEqual([
    { name: 'Checkpoints', value: 'checkpoints' }
  ])
})
