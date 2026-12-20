import { shallowRef } from 'vue'
import { z } from 'zod'

import {
  configureWorkflowStorage,
  flushPendingWorkflowPersistence
} from '@/platform/workflow/persistence/base/storageIO'

import { storageRequest } from './bridge'

const filesKey = 'NexusComfy.Files.v1'
const settingsKey = 'NexusComfy.Settings.v1'
const draftPrefixes = [
  'Comfy.Workflow.DraftIndex.v2:',
  'Comfy.Workflow.Draft.v2:',
  'Comfy.Workflow.LastActivePath:',
  'Comfy.Workflow.LastOpenPaths:'
]

type SaveState =
  | { status: 'saved' | 'saving' }
  | { status: 'error'; message: string }

export const persistenceState = shallowRef<SaveState>({ status: 'saved' })

export class PersistentDraftStorage implements Storage {
  private readonly values: Map<string, string>
  private readonly pending = new Map<string, string | null>()
  private writing: Promise<boolean> | null = null

  constructor(initial: Record<string, string>) {
    this.values = new Map(Object.entries(initial))
  }

  get length(): number {
    return this.values.size
  }

  key(index: number): string | null {
    return Array.from(this.values.keys())[index] ?? null
  }

  getItem(key: string): string | null {
    return this.values.get(key) ?? null
  }

  setItem(key: string, value: string): void {
    this.values.set(key, value)
    this.pending.set(key, value)
    this.schedule()
  }

  removeItem(key: string): void {
    if (!this.values.delete(key)) return
    this.pending.set(key, null)
    this.schedule()
  }

  clear(): void {
    for (const key of this.values.keys()) this.removeItem(key)
  }

  private schedule(): void {
    persistenceState.value = { status: 'saving' }
    queueMicrotask(() => void this.flush())
  }

  flush(): Promise<boolean> {
    if (this.writing) return this.writing
    this.writing = this.writePending().finally(() => {
      this.writing = null
    })
    return this.writing
  }

  private async writePending(): Promise<boolean> {
    while (this.pending.size) {
      const changes = Object.fromEntries(this.pending)
      const response = await storageRequest(
        '/drafts',
        'POST',
        JSON.stringify(changes)
      )
      if (!response.ok) {
        persistenceState.value = {
          status: 'error',
          message: await response.text()
        }
        return false
      }
      for (const [key, value] of Object.entries(changes)) {
        if (this.pending.get(key) === value) this.pending.delete(key)
      }
    }
    persistenceState.value = { status: 'saved' }
    return true
  }
}

let drafts: PersistentDraftStorage | undefined

export async function flushStorage(): Promise<boolean> {
  if (!flushPendingWorkflowPersistence()) {
    persistenceState.value = { status: 'error', message: '' }
    return false
  }
  return drafts ? drafts.flush() : true
}

export async function initializeStorage(): Promise<
  { ok: true; recovered: string[] } | { ok: false; message: string }
> {
  try {
    const originalFiles = localStorage.getItem(filesKey)
    const originalSettings = localStorage.getItem(settingsKey)
    const legacyDrafts = Object.fromEntries(
      Object.keys(localStorage)
        .filter((key) => draftPrefixes.some((prefix) => key.startsWith(prefix)))
        .map((key) => [key, localStorage.getItem(key)])
    )
    const files = z
      .record(
        z.string(),
        z.object({ content: z.string(), modified: z.number() })
      )
      .parse(JSON.parse(originalFiles ?? '{}'))
    const settings = z
      .record(z.string(), z.unknown())
      .parse(JSON.parse(originalSettings ?? '{}'))
    const response = await storageRequest(
      '/migrate',
      'POST',
      JSON.stringify({ files, settings, drafts: legacyDrafts })
    )
    if (!response.ok) return { ok: false, message: await response.text() }
    const result = z
      .object({
        drafts: z.record(z.string(), z.string()),
        recovered: z.array(z.string())
      })
      .parse(await response.json())
    if (localStorage.getItem(filesKey) === originalFiles)
      localStorage.removeItem(filesKey)
    if (localStorage.getItem(settingsKey) === originalSettings)
      localStorage.removeItem(settingsKey)
    for (const [key, value] of Object.entries(legacyDrafts)) {
      if (localStorage.getItem(key) === value) localStorage.removeItem(key)
    }
    drafts = new PersistentDraftStorage(result.drafts)
    configureWorkflowStorage(drafts)
    window.flushNexusStorage = flushStorage
    return { ok: true, recovered: result.recovered }
  } catch (error) {
    return {
      ok: false,
      message: error instanceof Error ? error.message : String(error)
    }
  }
}
