import { ref, shallowRef } from 'vue'
import type { LGraphNode } from '@/lib/litegraph/src/LGraphNode'

export const outputConnected = ref(false)
export const outputRunning = ref(false)
export const outputRunRequest = ref(0)
export const outputIdentity = ref<string | null>(null)
export const outputAuthMode = ref<'account' | 'api' | null>(null)
export const outputActiveCount = ref(0)
export const outputCanCancel = ref(false)
export const outputTaskRequest = ref<string | null>(null)
export const outputPreviewRequest = ref(0)
export const outputCancelRequest = ref(0)
export const outputImportRequest = shallowRef<{ node: LGraphNode } | null>(null)
export const outputFollowRequest = shallowRef<{
  job: string
  workflow: string
  account: string
} | null>(null)

export const outputPlacementError = shallowRef<{ message: string } | null>(null)
