import { useWorkflowStore } from '@/platform/workflow/management/stores/workflowStore'
import { fromPartial } from '@total-typescript/shoehorn'
import { computed, effectScope, ref } from 'vue'
import { pendingInputReads } from '@/nexus/cloudSession'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { FormDropdownItem } from '@/renderer/extensions/vueNodes/widgets/components/form/dropdown/types'
import { useWidgetSelectActions } from '@/renderer/extensions/vueNodes/widgets/composables/useWidgetSelectActions'
import { api } from '@/scripts/api'
import { useToast } from '@/components/ui/toast/toastStore'
import type { SimplifiedWidget } from '@/types/simplifiedWidget'
import enMessages from '@/locales/en/main.json'
import { useAssetsStore } from '@/stores/assetsStore'

const mockCaptureCanvasState = vi.hoisted(() => vi.fn())

vi.mock(import('@/scripts/api'))

function createItems(...names: string[]): FormDropdownItem[] {
  return names.map((name, i) => ({
    id: `input-${i}`,
    name,
    label: name,
    preview_url: ''
  }))
}

beforeEach(() => {
  useWorkflowStore().activeWorkflow = fromPartial({
    changeTracker: { captureCanvasState: mockCaptureCanvasState }
  })
})

describe('useWidgetSelectActions', () => {
  describe('updateSelectedItems', () => {
    it('sets modelValue to the selected item name', () => {
      const modelValue = ref<string | undefined>('img_001.png')
      const items = createItems('img_001.png', 'photo_abc.jpg')
      const { updateSelectedItems } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => items),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            value: 'img_001.png'
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      updateSelectedItems(new Set(['input-1']))

      expect(modelValue.value).toBe('photo_abc.jpg')
      expect(mockCaptureCanvasState).toHaveBeenCalledOnce()
    })

    it('clears modelValue when empty set', () => {
      const modelValue = ref<string | undefined>('img_001.png')
      const items = createItems('img_001.png')
      const { updateSelectedItems } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => items),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            value: 'img_001.png'
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      updateSelectedItems(new Set())

      expect(modelValue.value).toBeUndefined()
      expect(mockCaptureCanvasState).toHaveBeenCalledOnce()
    })
  })

  describe('handleFilesUpdate', () => {
    it('commits a Nexus upload without waiting for a second asset-list refresh', async () => {
      vi.stubGlobal('acquireNexusWebUI', () => ({}))
      const modelValue = ref<string | undefined>('previous.png')
      let finishRefresh!: () => void
      const refresh = new Promise<void>((resolve) => {
        finishRefresh = resolve
      })
      const invalidate = vi
        .spyOn(useAssetsStore().inputAssets, 'invalidate')
        .mockReturnValueOnce(refresh)
      const widget = fromPartial<SimplifiedWidget<string | undefined>>({
        name: 'image',
        type: 'combo',
        options: { values: ['previous.png'] }
      })
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => []),
        widget,
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })
      vi.mocked(api.fetchApi).mockResolvedValueOnce(
        Response.json({ name: 'uploaded.png' })
      )

      const pending = handleFilesUpdate([new File(['image'], 'selected.png')])
      try {
        await vi.advanceTimersByTimeAsync(1)
        expect(modelValue.value).toBe('uploaded.png')
        expect(invalidate).not.toHaveBeenCalled()
      } finally {
        finishRefresh()
        await pending
      }
    })
    it('keeps an upload pending until completion and rejects replies after its view is disposed', async () => {
      vi.stubGlobal('acquireNexusWebUI', () => ({}))
      const modelValue = ref<string | undefined>('original.png')
      const widget = fromPartial<SimplifiedWidget<string | undefined>>({
        name: 'image',
        type: 'combo',
        options: { values: ['original.png'] }
      })
      const scope = effectScope()
      const actions = scope.run(() =>
        useWidgetSelectActions({
          modelValue,
          dropdownItems: computed(() => []),
          widget,
          uploadFolder: () => 'input',
          uploadSubfolder: () => undefined
        })
      )!
      let finishUpload!: (response: Response) => void
      const promise = new Promise<Response>((resolve) => {
        finishUpload = resolve
      })
      vi.mocked(api.fetchApi).mockReturnValueOnce(promise)
      const previous = pendingInputReads.value
      const pending = actions.handleFilesUpdate([
        new File(['data'], 'photo.png')
      ])
      try {
        expect(pendingInputReads.value).toBe(previous + 1)
        scope.stop()
        finishUpload(Response.json({ name: 'late-upload.png' }))
        await pending
        expect(modelValue.value).toBe('original.png')
        expect(mockCaptureCanvasState).not.toHaveBeenCalled()
        expect(pendingInputReads.value).toBe(previous)
      } finally {
        scope.stop()
        finishUpload(Response.json({ name: 'late-upload.png' }))
        await pending
        vi.unstubAllGlobals()
      }
    })

    it('stops the remaining batch after the user selects another input', async () => {
      vi.stubGlobal('acquireNexusWebUI', () => ({}))
      const modelValue = ref<string | undefined>('original.png')
      const widget = fromPartial<SimplifiedWidget<string | undefined>>({
        name: 'image',
        type: 'combo',
        options: { values: ['original.png', 'selected.png'] }
      })
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => []),
        widget,
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })
      vi.mocked(api.fetchApi).mockImplementationOnce(async () => {
        modelValue.value = 'selected.png'
        return Response.json({ name: 'first-upload.png' })
      })
      try {
        await handleFilesUpdate([
          new File(['one'], 'one.png'),
          new File(['two'], 'two.png')
        ])
        expect(api.fetchApi).toHaveBeenCalledOnce()
        expect(modelValue.value).toBe('selected.png')
        expect(mockCaptureCanvasState).not.toHaveBeenCalled()
      } finally {
        vi.unstubAllGlobals()
      }
    })

    it('rejects extensionless videos before upload', async () => {
      const modelValue = ref<string | undefined>('existing.mp4')
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            options: { values: ['existing.mp4'] }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([
        new File(['video'], 'extensionless', { type: 'video/mp4' })
      ])

      expect(api.fetchApi).not.toHaveBeenCalled()
      expect(modelValue.value).toBe('existing.mp4')
      expect(useToast().warning).toHaveBeenCalledWith(
        enMessages.g.videoFilenameExtensionRequired
      )
    })

    it('uploads file and updates modelValue', async () => {
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 201,
          ok: true,
          json: () => Promise.resolve({ name: 'uploaded.png', subfolder: '' })
        })
      )

      const modelValue = ref<string | undefined>('img_001.png')
      const items = createItems('img_001.png')
      const widgetValues = ['img_001.png']
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => items),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            value: 'img_001.png',
            options: { values: widgetValues }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      const file = new File(['test'], 'uploaded.png', {
        type: 'image/png'
      })
      await handleFilesUpdate([file])

      expect(modelValue.value).toBe('uploaded.png')
      expect(mockCaptureCanvasState).toHaveBeenCalledOnce()
    })

    it('adds uploaded path to widget values array', async () => {
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 200,
          ok: true,
          json: () => Promise.resolve({ name: 'new.png', subfolder: '' })
        })
      )

      const modelValue = ref<string | undefined>()
      const widgetValues = ['existing.png']
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            options: { values: widgetValues }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([new File(['test'], 'new.png')])

      expect(widgetValues).toContain('new.png')
      expect(widgetValues).toHaveLength(2)
    })

    it('calls widget callback after upload', async () => {
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 200,
          ok: true,
          json: () => Promise.resolve({ name: 'uploaded.png', subfolder: '' })
        })
      )

      const mockCallback = vi.fn()
      const modelValue = ref<string | undefined>()
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            callback: mockCallback,
            options: { values: [] }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([new File(['test'], 'uploaded.png')])

      expect(mockCallback).toHaveBeenCalledWith('uploaded.png')
    })

    it('shows alert toast on upload failure', async () => {
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 500,
          statusText: 'Internal Server Error'
        })
      )

      const modelValue = ref<string | undefined>('original.png')
      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue,
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            options: { values: [] }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([new File(['test'], 'fail.png')])

      expect(modelValue.value).toBe('original.png')

      expect(useToast().warning).toHaveBeenCalledWith(
        'Upload failed: Internal Server Error'
      )
      expect(useToast().warning).toHaveBeenCalledOnce()
    })

    it('shows a status-derived toast without a dangling separator when statusText is empty', async () => {
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 502,
          statusText: ''
        })
      )

      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue: ref<string | undefined>(),
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            options: { values: [] }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([new File(['test'], 'fail.png')])

      expect(useToast().warning).toHaveBeenCalledWith('Upload failed: HTTP 502')
    })

    it('shows a file-too-large toast on a 413 with no known upload limit', async () => {
      vi.mocked(api.getServerFeature).mockReturnValue(undefined)
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 413,
          statusText: 'Payload Too Large'
        })
      )

      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue: ref<string | undefined>(),
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            options: { values: [] }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([new File(['test'], 'huge.png')])

      expect(useToast().warning).toHaveBeenCalledWith(
        'File is too large to upload.'
      )
    })

    it('shows a file-too-large toast with the limit on a 413 when the server reports one', async () => {
      vi.mocked(api.getServerFeature).mockReturnValue(104_857_600)
      vi.mocked(api.fetchApi).mockResolvedValue(
        fromPartial<Response>({
          status: 413,
          statusText: 'Payload Too Large'
        })
      )

      const { handleFilesUpdate } = useWidgetSelectActions({
        modelValue: ref<string | undefined>(),
        dropdownItems: computed(() => []),
        widget: () =>
          fromPartial<SimplifiedWidget<string | undefined>>({
            name: 'test',
            type: 'combo',
            options: { values: [] }
          }),
        uploadFolder: () => 'input',
        uploadSubfolder: () => undefined
      })

      await handleFilesUpdate([new File(['test'], 'huge.png')])

      expect(useToast().warning).toHaveBeenCalledWith(
        'File is too large to upload (limit: 100 MB).'
      )
    })
  })
})
