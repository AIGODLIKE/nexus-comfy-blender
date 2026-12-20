import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { MAX_DRAFTS } from '@/platform/workflow/persistence/base/draftTypes'
import { useWorkflowTabState } from '@/platform/workflow/persistence/composables/useWorkflowTabState'
import { api } from '@/scripts/api'
import {
  configureWorkflowStorage,
  registerWorkflowPersistenceFlush
} from '@/platform/workflow/persistence/base/storageIO'
import { useWorkflowDraftStoreV2 } from '@/platform/workflow/persistence/stores/workflowDraftStoreV2'

import { storageRequest } from './bridge'
import { installEditorTransport } from './editorTransport'
import {
  initializeStorage,
  flushStorage,
  persistenceState,
  PersistentDraftStorage
} from './persistentStorage'

vi.mock(import('@/scripts/api'))
vi.mock(import('@/scripts/app'))
vi.mock(import('./bridge'), { spy: true })

beforeEach(() => localStorage.clear())
afterEach(() => {
  configureWorkflowStorage()
  localStorage.clear()
  delete window.flushNexusStorage
  sessionStorage.clear()
  api.initialClientId = null
  api.clientId = undefined
})

it('keeps original browser records when migration fails', async () => {
  const original = '{"workflows/a.json":{"content":"old design","modified":1}}'
  localStorage.setItem('NexusComfy.Files.v1', original)
  vi.mocked(storageRequest).mockResolvedValue(
    new Response('disk full', { status: 500 })
  )
  expect(await initializeStorage()).toEqual({ ok: false, message: 'disk full' })
  expect(localStorage.getItem('NexusComfy.Files.v1')).toBe(original)
})

it('preserves malformed legacy content instead of migrating an empty store', async () => {
  localStorage.setItem('NexusComfy.Files.v1', 'corrupt content')
  expect(await initializeStorage()).toMatchObject({ ok: false })
  expect(localStorage.getItem('NexusComfy.Files.v1')).toBe('corrupt content')
  expect(storageRequest).not.toHaveBeenCalled()
})

it('removes only verified legacy records after migration succeeds', async () => {
  localStorage.setItem('NexusComfy.Files.v1', '{}')
  localStorage.setItem('NexusComfy.Settings.v1', '{"Comfy.Locale":"zh"}')
  localStorage.setItem('Comfy.Workflow.Draft.v2:personal:a', '{"data":"draft"}')
  localStorage.setItem('unrelated', 'keep')
  vi.mocked(storageRequest).mockResolvedValue(
    new Response(
      JSON.stringify({
        recovered: [],
        drafts: { 'Comfy.Workflow.Draft.v2:personal:a': '{"data":"draft"}' }
      })
    )
  )
  expect(await initializeStorage()).toEqual({ ok: true, recovered: [] })
  expect(Object.keys(localStorage)).toEqual(['unrelated'])
})

it('keeps a failed draft write pending and retries without losing its content', async () => {
  const drafts = new PersistentDraftStorage({})
  vi.mocked(storageRequest).mockResolvedValueOnce(
    new Response('disk full', { status: 500 })
  )
  drafts.setItem('Comfy.Workflow.Draft.v2:personal:a', '{"data":"unsaved"}')
  expect(await drafts.flush()).toBe(false)
  expect(persistenceState.value).toEqual({
    status: 'error',
    message: 'disk full'
  })
  expect(drafts.getItem('Comfy.Workflow.Draft.v2:personal:a')).toBe(
    '{"data":"unsaved"}'
  )
  vi.mocked(storageRequest).mockResolvedValueOnce(new Response('null'))
  expect(await drafts.flush()).toBe(true)
  expect(storageRequest).toHaveBeenLastCalledWith(
    '/drafts',
    'POST',
    JSON.stringify({
      'Comfy.Workflow.Draft.v2:personal:a': '{"data":"unsaved"}'
    })
  )
  expect(persistenceState.value).toEqual({ status: 'saved' })
})

it('persists the newest draft when another edit arrives during a write', async () => {
  let complete: (response: Response) => void = () => undefined
  vi.mocked(storageRequest)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        complete = resolve
      })
    )
    .mockResolvedValueOnce(new Response('null'))
  const drafts = new PersistentDraftStorage({})
  drafts.setItem('Comfy.Workflow.Draft.v2:personal:a', 'first')
  const writing = drafts.flush()
  drafts.setItem('Comfy.Workflow.Draft.v2:personal:a', 'latest')
  complete(new Response('null'))
  expect(await writing).toBe(true)
  expect(storageRequest).toHaveBeenLastCalledWith(
    '/drafts',
    'POST',
    '{"Comfy.Workflow.Draft.v2:personal:a":"latest"}'
  )
  expect(drafts.getItem('Comfy.Workflow.Draft.v2:personal:a')).toBe('latest')
})

it('keeps older disk drafts beyond the browser draft limit', async () => {
  vi.mocked(storageRequest).mockResolvedValue(new Response('null'))
  const drafts = new PersistentDraftStorage({})
  configureWorkflowStorage(drafts)
  const store = useWorkflowDraftStoreV2()
  const saved = Array.from({ length: MAX_DRAFTS + 1 }, (_, index) =>
    store.saveDraft(`workflows/${index}.json`, '{"nodes":[]}', {
      name: String(index),
      isTemporary: true
    })
  )
  expect(saved.every(Boolean)).toBe(true)
  expect(store.getDraft('workflows/0.json')?.data).toBe('{"nodes":[]}')
  expect(await drafts.flush()).toBe(true)
})

it('refuses closing when the editor cannot capture its latest draft', async () => {
  const unregister = registerWorkflowPersistenceFlush(() => {
    throw new Error('cannot serialize graph')
  })
  try {
    expect(await flushStorage()).toBe(false)
    expect(persistenceState.value.status).toBe('error')
  } finally {
    unregister()
  }
})

it('persists opened workflows without a cloud session and restores them after reopening', async () => {
  api.initialClientId = null
  api.clientId = undefined
  vi.mocked(storageRequest).mockResolvedValue(new Response('null'))
  const drafts = new PersistentDraftStorage({})
  configureWorkflowStorage(drafts)
  installEditorTransport()
  const tabs = useWorkflowTabState()
  tabs.setActivePath('workflows/design.json')
  tabs.setOpenPaths(['workflows/design.json'], 0)
  expect(await drafts.flush()).toBe(true)
  expect(storageRequest).toHaveBeenCalledWith(
    '/drafts',
    'POST',
    expect.stringContaining('Comfy.Workflow.LastOpenPaths:')
  )
  sessionStorage.clear()
  api.initialClientId = null
  installEditorTransport()
  expect(tabs.getActivePath()).toBe('workflows/design.json')
  expect(tabs.getOpenPaths()).toEqual({
    paths: ['workflows/design.json'],
    activeIndex: 0
  })
})
