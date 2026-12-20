import { render, screen, waitFor } from '@testing-library/vue'
import userEvent from '@testing-library/user-event'
import { beforeEach, expect, it, onTestFinished, vi } from 'vitest'

import { i18n, setActiveLocale } from '@/i18n'
import { api } from '@/scripts/api'
import { useQueueStore } from '@/stores/queueStore'
import JobDetailsPopover from '@/components/queue/job/JobDetailsPopover.vue'
import {
  outputAuthMode,
  outputConnected,
  outputIdentity,
  outputRunning,
  outputTaskRequest
} from './outputSession'
import * as bridge from './bridge'
import NexusSettings from './NexusSettings.vue'
import NexusTaskDetails from './NexusTaskDetails.vue'
import { useNexusOutputStore } from './nexusOutputStore'

vi.mock(import('@/scripts/app'))
vi.mock(import('./resourceSession'))

const connected = {
  connection: 'connected',
  account: 'account-1',
  authMode: 'account',
  definitions: {},
  message: '',
  tasks: []
}

beforeEach(async () => {
  vi.spyOn(useQueueStore(), 'update').mockResolvedValue()
  const locale = i18n.global.locale.value
  await setActiveLocale('zh')
  onTestFinished(() => {
    i18n.global.locale.value = locale
  })
  outputAuthMode.value = null
  outputIdentity.value = null
  outputConnected.value = false
  outputRunning.value = false
  outputTaskRequest.value = null
  vi.spyOn(bridge, 'resourceRequest').mockResolvedValue(connected)
})

it('connects a session-only API key from settings and loads the saved storage location', async () => {
  const call = vi.fn(async () => ({
    mode: 'custom',
    directory: '/materials',
    resolvedDirectory: '/materials',
    cache: {
      bytes: 0,
      limit: 104857600,
      deferred: 0,
      errors: [],
      migrating: false
    }
  }))
  vi.stubGlobal('acquireNexusWebUI', () => ({ action: { call } }))
  render(NexusSettings, { global: { plugins: [i18n] } })
  const user = userEvent.setup()
  await waitFor(() =>
    expect(screen.getByLabelText('自定义文件夹')).toHaveValue('/materials')
  )
  const key = screen.getByLabelText('Comfy Cloud API 密钥')
  await user.type(key, 'example-session-key')
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    authMode: 'api'
  })
  await user.click(screen.getByRole('button', { name: '连接云端' }))
  await waitFor(() => expect(outputAuthMode.value).toBe('api'))
  expect(call).toHaveBeenCalledWith('plugin.nexus_comfy.output_connect', {
    key: 'example-session-key'
  })
  expect(key).toHaveValue('')
  expect(screen.queryByRole('button', { name: '运行' })).not.toBeInTheDocument()
})

it('disconnects the native key explicitly without selecting the signed-in account', async () => {
  const call = vi.fn(async () => ({ started: true }))
  vi.stubGlobal('acquireNexusWebUI', () => ({ action: { call } }))
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    authMode: 'api'
  })
  render(NexusSettings, {
    global: { plugins: [i18n], stubs: { NexusStorage: true } }
  })
  const disconnect = await screen.findByRole('button', {
    name: '断开 API 密钥'
  })
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    authMode: 'api',
    account: null,
    connection: 'disconnected'
  })
  await userEvent.setup().click(disconnect)
  await waitFor(() => expect(outputConnected.value).toBe(false))
  expect(call).toHaveBeenCalledWith('plugin.nexus_comfy.output_connect', {
    disconnect: true
  })
  expect(outputAuthMode.value).toBe('api')
  expect(call).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output_connect',
    expect.objectContaining({ account: true })
  )
})

it('recovers an uncertain task by its official job number without generating again', async () => {
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: 'uncertain-task',
        job: null,
        status: 'uncertain',
        active: false,
        message: '',
        directory: '/materials',
        files: [],
        outputs: []
      }
    ]
  })
  render(NexusTaskDetails, {
    props: { taskId: 'uncertain-task' },
    global: { plugins: [i18n] }
  })
  const user = userEvent.setup()
  await user.type(await screen.findByLabelText('官网任务编号'), 'existing-job')
  await user.click(
    screen.getByRole('button', { name: '继续接收（不重新生成）' })
  )
  await waitFor(() =>
    expect(bridge.resourceRequest).toHaveBeenCalledWith(
      'plugin.nexus_comfy.output',
      {
        command: 'resume',
        placementWorkflow: null,
        id: 'uncertain-task',
        job: 'existing-job'
      }
    )
  )
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('opens the saved Blender result belonging to the task shown in the original task details', async () => {
  vi.stubGlobal('acquireNexusWebUI', () => ({}))
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: 'other-result',
        job: 'other-job',
        status: 'ready',
        active: false,
        message: '',
        directory: '/materials',
        files: [],
        outputs: []
      },
      {
        id: 'matching-result',
        job: 'shown-job',
        status: 'ready',
        active: false,
        message: '',
        directory: '/materials',
        files: [],
        outputs: []
      }
    ]
  })
  render(JobDetailsPopover, {
    props: { jobId: 'shown-job' },
    global: { plugins: [i18n] }
  })
  await userEvent
    .setup()
    .click(await screen.findByRole('button', { name: 'Blender 接收与导入' }))
  expect(outputTaskRequest.value).toBe('matching-result')
})

it('refreshes the original task list when a cloud job starts and finishes', async () => {
  vi.mocked(useQueueStore().update).mockRestore()
  vi.spyOn(api, 'getQueue').mockResolvedValue({
    Running: [
      { id: 'running-job', status: 'in_progress', create_time: 1, priority: 0 }
    ],
    Pending: []
  })
  vi.spyOn(api, 'getHistory').mockResolvedValue([])
  const task = {
    id: 'local-task',
    job: 'running-job',
    status: 'generating',
    active: true,
    message: '',
    directory: '/materials',
    files: [],
    outputs: []
  }
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [task]
  })
  const output = useNexusOutputStore()
  await waitFor(() => expect(useQueueStore().activeJobsCount).toBe(1))
  vi.mocked(api.getQueue).mockResolvedValue({ Running: [], Pending: [] })
  vi.mocked(api.getHistory).mockResolvedValue([
    { id: 'running-job', status: 'completed', create_time: 1, priority: 0 }
  ])
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [{ ...task, status: 'complete', active: false }]
  })
  await output.refresh()
  await waitFor(() => expect(useQueueStore().activeJobsCount).toBe(0))
  expect(useQueueStore().historyTasks.map((item) => item.jobId)).toEqual([
    'running-job'
  ])
})

it.for([
  { status: 'generating', local_import: false, outputs: [] },
  { status: 'downloading', local_import: false, outputs: [] },
  {
    status: 'ready',
    local_import: true,
    outputs: [{ node: 'output', media: 'image', usage: 'reference' }]
  }
])(
  'keeps an unfinished $status task reachable after reopening the plugin',
  async ({ status, local_import, outputs }) => {
    vi.mocked(bridge.resourceRequest).mockResolvedValue({
      ...connected,
      tasks: [
        {
          id: 'interrupted',
          job: 'existing-job',
          status,
          active: false,
          message: '',
          directory: '/materials',
          files: [],
          outputs,
          local_import
        }
      ]
    })
    render(NexusSettings, {
      global: { plugins: [i18n], stubs: { NexusStorage: true } }
    })
    expect(
      await screen.findByRole('region', { name: '需处理的结果' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /existing-job/ })).toBeEnabled()
  }
)

it('can receive a completed result again without submitting a new generation', async () => {
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: 'completed',
        job: 'existing-job',
        status: 'complete',
        active: false,
        message: '',
        directory: '/materials',
        files: [],
        outputs: []
      }
    ]
  })
  render(NexusTaskDetails, {
    props: { taskId: 'completed' },
    global: { plugins: [i18n] }
  })
  await userEvent
    .setup()
    .click(
      await screen.findByRole('button', { name: '继续接收（不重新生成）' })
    )
  expect(bridge.resourceRequest).toHaveBeenCalledWith('plugin.nexus_comfy.output', {
    command: 'resume',
    placementWorkflow: null,
    id: 'completed',
    job: ''
  })
  expect(bridge.resourceRequest).not.toHaveBeenCalledWith(
    'plugin.nexus_comfy.output',
    expect.objectContaining({ command: 'start' })
  )
})

it('refreshes pending results when opening settings again', async () => {
  const output = useNexusOutputStore()
  await waitFor(() => expect(output.status?.connection).toBe('connected'))
  vi.mocked(bridge.resourceRequest).mockResolvedValue({
    ...connected,
    tasks: [
      {
        id: 'new-failure',
        job: 'existing-job',
        status: 'import_error',
        active: false,
        message: '',
        directory: '/materials',
        files: [],
        outputs: [],
        local_import: true
      }
    ]
  })
  render(NexusSettings, {
    global: { plugins: [i18n], stubs: { NexusStorage: true } }
  })
  expect(
    await screen.findByRole('region', { name: '需处理的结果' })
  ).toBeInTheDocument()
})
