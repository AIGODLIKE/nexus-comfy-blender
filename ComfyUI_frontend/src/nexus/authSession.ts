import { ref } from 'vue'
import { z } from 'zod'

import { t } from '@/i18n'
import type {
  DesktopHostAuthBridge,
  DesktopHostAuthState
} from '@/platform/auth/desktopHost/desktopHostAuthBridge'
import { startDesktopHostSession } from '@/platform/auth/desktopHost/desktopHostSession'

import { runBridgeOperation } from './bridge'

const stateSchema = z.discriminatedUnion('status', [
  z.object({ status: z.literal('signed_out') }),
  z.object({
    status: z.literal('signed_in'),
    userId: z.string().min(1),
    email: z.string().optional(),
    workspaceId: z.string().optional()
  })
])
const replySchema = z.object({
  state: stateSchema,
  pending: z.boolean(),
  message: z.string(),
  stage: z.string(),
  canRun: z.boolean().optional(),
  revision: z.number().int().nonnegative().optional(),
  token: z.string().nullable().optional()
})

export const nexusAuthEnabled = ref(false)
export const nexusAuthMessage = ref('')
export const nexusCanRun = ref(false)
export const nexusAuthPending = ref(false)
const listeners = new Set<(state: DesktopHostAuthState) => void>()
let currentState: DesktopHostAuthState = { status: 'signed_out' }
let signInAttempt = 0
let lastRevision = -1

export function applyNexusAuthStatus(value: unknown) {
  const parsed = replySchema.safeParse(value)
  if (!parsed.success) return
  const reply = parsed.data
  if (reply.revision !== undefined) {
    if (reply.revision < lastRevision) return
    lastRevision = reply.revision
  }
  nexusCanRun.value =
    reply.state.status === 'signed_in' && reply.canRun === true
  nexusAuthMessage.value = reply.message
  nexusAuthPending.value = reply.pending
  if (JSON.stringify(reply.state) !== JSON.stringify(currentState)) {
    currentState = reply.state
    listeners.forEach((listener) => listener(reply.state))
  }
  return reply
}

async function control(command: string, payload: Record<string, unknown> = {}) {
  const attempt = signInAttempt
  try {
    const value = await runBridgeOperation(() => {
      if (
        (command === 'start' || command === 'restore') &&
        attempt !== signInAttempt
      ) {
        return Promise.resolve(undefined)
      }
      return window.acquireNexusWebUI().action.call('plugin.nexus_comfy.auth', {
        command,
        ...payload
      })
    })
    if (attempt !== signInAttempt) return
    const failure = z.object({ error: z.string() }).safeParse(value)
    if (failure.success) {
      nexusAuthMessage.value = failure.data.error
      return
    }
    const parsed = replySchema.safeParse(value)
    if (!parsed.success) {
      nexusAuthMessage.value = t('nexus.authReplyInvalid')
      return
    }
    return applyNexusAuthStatus(parsed.data)
  } catch (error) {
    if (attempt === signInAttempt) {
      nexusAuthMessage.value =
        error instanceof Error ? error.message : String(error)
    }
  }
}

async function finish(
  command: string,
  payload: Record<string, unknown> = {},
  isCurrent = () => true
) {
  let reply = await control(command, payload)
  while (reply?.pending) {
    await new Promise((resolve) => setTimeout(resolve, 500))
    if (!isCurrent()) return
    reply = await control(command === 'token' ? 'token' : 'status', payload)
  }
  return reply
}

const authBridge: DesktopHostAuthBridge = {
  async getState() {
    const attempt = signInAttempt
    const reply = await finish('restore', {}, () => attempt === signInAttempt)
    return reply?.state ?? currentState
  },
  onChanged(listener) {
    listeners.add(listener)
    return () => listeners.delete(listener)
  },
  async requestSignIn() {
    const attempt = ++signInAttempt
    const reply = await finish('start', {}, () => attempt === signInAttempt)
    if (attempt !== signInAttempt) return { status: 'signed_out' }
    return reply?.state ?? currentState
  },
  async signOut() {
    signInAttempt++
    return (await control('logout'))?.state ?? currentState
  },
  getWorkspaceToken: async (workspace) =>
    (await finish('token', { workspace }))?.token ?? null
}

export async function initializeNexusAuth(): Promise<void> {
  lastRevision = -1
  nexusAuthEnabled.value = true
  await startDesktopHostSession(authBridge)
}

export async function restoreNexusAuth(): Promise<void> {
  const attempt = ++signInAttempt
  await finish('restore', {}, () => attempt === signInAttempt)
}

export async function cancelNexusSignIn(): Promise<void> {
  signInAttempt++
  await control('cancel')
}
