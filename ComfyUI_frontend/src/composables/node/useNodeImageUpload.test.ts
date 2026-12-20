import { useToast } from '@/components/ui/toast/toastStore'
import { fromAny, fromPartial } from '@total-typescript/shoehorn'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useNodeImageUpload } from '@/composables/node/useNodeImageUpload'
import { t } from '@/i18n'
import { LGraph, LGraphNode } from '@/lib/litegraph/src/litegraph'
import type { ResultItem } from '@/platform/remote/comfyui/execution/types'
import { api } from '@/scripts/api'
import { useAssetsStore } from '@/stores/assetsStore'
import { useNodeImage } from '@/composables/node/useNodeImage'
import { useImageUploadWidget } from '@/renderer/extensions/vueNodes/widgets/composables/useImageUploadWidget'
import type { Mock } from 'vitest'

let mockInvalidateInputs: Mock<
  ReturnType<typeof useAssetsStore>['inputAssets']['invalidate']
>

let capturedDragOnDrop: (files: File[]) => Promise<string[]>

vi.mock<unknown>(import('@/composables/node/useNodeDragAndDrop'), () => ({
  useNodeDragAndDrop: (
    _node: LGraphNode,
    opts: { onDrop: typeof capturedDragOnDrop }
  ) => {
    capturedDragOnDrop = opts.onDrop
  }
}))

vi.mock(import('@/composables/node/useNodeFileInput'), () => ({
  useNodeFileInput: () => ({ openFileSelection: vi.fn() })
}))

vi.mock(import('@/composables/node/useNodePaste'), () => ({
  useNodePaste: vi.fn()
}))

vi.mock(import('@/i18n'))

vi.mock(import('@/scripts/api'))
vi.mock(import('@/composables/node/useNodeImage'), () => ({
  useNodeImage: vi.fn(() => ({ showPreview: vi.fn() })),
  useNodeVideo: vi.fn(() => ({ showPreview: vi.fn() }))
}))

function createNexusUploadNode() {
  vi.stubGlobal('acquireNexusWebUI', () => ({}))
  vi.stubGlobal('requestAnimationFrame', vi.fn())
  const graph = new LGraph()
  const node = new LGraphNode('LoadImage', 'LoadImage')
  graph.add(node)
  const widget = node.addWidget('combo', 'image', 'previous.png', () => {}, {
    values: ['previous.png']
  })
  const showPreview = vi.fn()
  vi.mocked(useNodeImage).mockReturnValue({ showPreview })
  useImageUploadWidget()(
    node,
    'upload',
    ['IMAGEUPLOAD', { imageInputName: 'image', image_upload: true }],
    fromPartial({})
  )
  return { node, widget, showPreview }
}

function createMockNode(): LGraphNode {
  return fromAny<LGraphNode, unknown>({
    isUploading: false,
    imgs: [new Image()],
    graph: { setDirtyCanvas: vi.fn() },
    size: [300, 400]
  })
}

function createFile(name = 'test.png', type = 'image/png'): File {
  return new File(['data'], name, { type })
}

function successResponse(name: string, subfolder?: string) {
  return Response.json({ name, subfolder })
}

function failResponse(status = 500) {
  return new Response(null, {
    status,
    statusText: 'Server Error'
  })
}

describe('useNodeImageUpload', () => {
  let node: LGraphNode
  let onUploadComplete: (paths: (string | ResultItem)[]) => void
  let onUploadStart: (files: File[]) => void
  let onUploadError: () => void

  beforeEach(() => {
    mockInvalidateInputs = vi
      .spyOn(useAssetsStore().inputAssets, 'invalidate')
      .mockResolvedValue(undefined)
    node = createMockNode()
    onUploadComplete = vi.fn()
    onUploadStart = vi.fn()
    onUploadError = vi.fn()

    useNodeImageUpload(node, {
      onUploadComplete,
      onUploadStart,
      onUploadError,
      folder: 'input'
    })
  })

  it('uploads image.png with the configured destination', async () => {
    const { handleUpload } = useNodeImageUpload(node, {
      folder: 'output',
      onUploadComplete
    })
    vi.mocked(api.fetchApi).mockResolvedValueOnce(successResponse('image.png'))
    const file = createFile('image.png')

    await handleUpload(file)

    const body = vi.mocked(api.fetchApi).mock.calls[0][1]?.body
    if (!(body instanceof FormData)) {
      throw new Error('Image upload must send multipart form data')
    }
    expect(Object.fromEntries(body.entries())).toEqual({
      image: file,
      type: 'output'
    })
  })

  it('uploads a new Nexus reference before changing the filename and preview', async () => {
    const { node, widget, showPreview } = createNexusUploadNode()
    let finishUpload!: (response: Response) => void
    const response = new Promise<Response>((resolve) => {
      finishUpload = resolve
    })
    vi.mocked(api.fetchApi).mockReturnValueOnce(response)

    const pending = capturedDragOnDrop([createFile('selected.jpg')])
    expect(widget.value).toBe('previous.png')
    finishUpload(successResponse('server-reference.jpg', 'input-files'))
    await pending

    expect(api.fetchApi).toHaveBeenCalledOnce()
    expect(widget.value).toBe('input-files/server-reference.jpg')
    expect(useNodeImage).toHaveBeenCalledWith(node)
    expect(showPreview).toHaveBeenCalledWith({ block: false, uploaded: true })
    expect(useToast().warning).not.toHaveBeenCalled()
  })

  it('preserves the previous Nexus reference and preview after an upload failure', async () => {
    const { node, widget } = createNexusUploadNode()
    const previousImages = [new Image()]
    node.imgs = previousImages
    vi.mocked(api.fetchApi).mockResolvedValueOnce(failResponse())

    await capturedDragOnDrop([createFile('selected.jpg')])

    expect(api.fetchApi).toHaveBeenCalledOnce()
    expect(widget.value).toBe('previous.png')
    expect(node.imgs).toBe(previousImages)
    expect(useToast().warning).toHaveBeenCalledWith('g.uploadFailed')
  })

  it('does not wait for a redundant asset refresh before committing a Nexus upload', async () => {
    const { widget } = createNexusUploadNode()
    let finishRefresh!: () => void
    const refresh = new Promise<void>((resolve) => {
      finishRefresh = resolve
    })
    mockInvalidateInputs.mockReturnValueOnce(refresh)
    vi.mocked(api.fetchApi).mockResolvedValueOnce(
      successResponse('uploaded.png')
    )

    const pending = capturedDragOnDrop([createFile()])
    try {
      await vi.advanceTimersByTimeAsync(1)
      expect(widget.value).toBe('uploaded.png')
      expect(mockInvalidateInputs).not.toHaveBeenCalled()
    } finally {
      finishRefresh()
      await pending
    }
  })

  it('does not replace a reference edited during a Nexus upload', async () => {
    const { widget } = createNexusUploadNode()
    let finishUpload!: (response: Response) => void
    const response = new Promise<Response>((resolve) => {
      finishUpload = resolve
    })
    vi.mocked(api.fetchApi).mockReturnValueOnce(response)

    const pending = capturedDragOnDrop([createFile('selected.jpg')])
    widget.value = 'newer-reference.png'
    finishUpload(successResponse('server-reference.jpg'))
    await pending

    expect(widget.value).toBe('newer-reference.png')
    expect(useToast().warning).toHaveBeenCalledWith(
      'nexus.outputSelectionChanged'
    )
  })

  it.for([
    { mediaType: 'image', filename: 'test.png', mimeType: 'image/png' },
    { mediaType: 'video', filename: 'clip.mp4', mimeType: 'video/mp4' }
  ])(
    'sets isUploading true during $mediaType upload and false after',
    async ({ filename, mimeType }) => {
      vi.mocked(api.fetchApi).mockResolvedValueOnce(successResponse(filename))

      const promise = capturedDragOnDrop([createFile(filename, mimeType)])
      expect(node.isUploading).toBe(true)

      await promise
      expect(node.isUploading).toBe(false)
    }
  )

  it('clears node.imgs on upload start', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(successResponse('test.png'))

    const promise = capturedDragOnDrop([createFile()])
    expect(node.imgs).toBeUndefined()

    await promise
  })

  it('stops remaining files when the target node is removed during an upload', async () => {
    vi.stubGlobal('acquireNexusWebUI', () => ({}))
    node.graph!.getNodeById = vi.fn(() => node)
    vi.mocked(api.fetchApi).mockImplementationOnce(async () => {
      node.graph = null
      return successResponse('first.png')
    })
    try {
      await capturedDragOnDrop([createFile('one.png'), createFile('two.png')])
      expect(api.fetchApi).toHaveBeenCalledOnce()
      expect(onUploadComplete).not.toHaveBeenCalled()
      expect(node.isUploading).toBe(false)
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('calls onUploadStart with files', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(successResponse('test.png'))
    const files = [createFile()]

    await capturedDragOnDrop(files)
    expect(onUploadStart).toHaveBeenCalledWith(files)
  })

  it('invalidates input assets and only then calls onUploadComplete on success', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(successResponse('test.png'))
    let invalidateResolve!: () => void
    mockInvalidateInputs.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          invalidateResolve = resolve
        })
    )

    const drop = capturedDragOnDrop([createFile()])
    await vi.waitFor(() =>
      expect(mockInvalidateInputs).toHaveBeenCalledTimes(1)
    )
    expect(onUploadComplete).not.toHaveBeenCalled()

    invalidateResolve()
    await drop
    expect(onUploadComplete).toHaveBeenCalledWith(['test.png'], true)
    expect(api.fetchApi).toHaveBeenCalledWith(
      '/upload/image',
      expect.objectContaining({ timeoutMs: 120_000 })
    )
  })

  it('includes subfolder in returned path', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(
      successResponse('test.png', 'pasted')
    )

    await capturedDragOnDrop([createFile()])
    expect(onUploadComplete).toHaveBeenCalledWith(['pasted/test.png'], true)
  })

  it('calls onUploadError when all uploads fail', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(failResponse())

    await capturedDragOnDrop([createFile()])
    expect(onUploadError).toHaveBeenCalled()
    expect(onUploadComplete).not.toHaveBeenCalled()
  })

  it('shows a file-too-large toast on a 413 with no known upload limit', async () => {
    vi.mocked(api.getServerFeature).mockReturnValue(undefined)
    vi.mocked(api.fetchApi).mockResolvedValueOnce(failResponse(413))

    await capturedDragOnDrop([createFile()])

    expect(t).toHaveBeenCalledWith('g.uploadFileTooLarge')
    expect(useToast().warning).toHaveBeenCalledWith('g.uploadFileTooLarge')
  })

  it('shows a file-too-large toast with the limit on a 413 when the server reports one', async () => {
    vi.mocked(api.getServerFeature).mockReturnValue(104_857_600)
    vi.mocked(api.fetchApi).mockResolvedValueOnce(failResponse(413))

    await capturedDragOnDrop([createFile()])

    expect(t).toHaveBeenCalledWith('g.uploadFileTooLargeWithLimit', {
      limit: 100
    })
  })

  it('shows a status-derived toast without a dangling separator for other failures', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(
      new Response(null, { status: 500, statusText: '' })
    )

    await capturedDragOnDrop([createFile()])

    expect(t).toHaveBeenCalledWith('g.uploadFailed', {
      reason: 'HTTP 500'
    })
  })

  it('shows a localized upload-failed toast when the upload throws', async () => {
    vi.mocked(api.fetchApi).mockRejectedValueOnce(new Error('Network error'))

    await capturedDragOnDrop([createFile()])

    expect(t).toHaveBeenCalledWith('g.uploadFailed', {
      reason: 'Network error'
    })
    expect(useToast().toasts).toEqual([
      expect.objectContaining({ kind: 'warning', title: 'g.uploadFailed' })
    ])
  })

  it('resets isUploading even when upload fails', async () => {
    vi.mocked(api.fetchApi).mockRejectedValueOnce(new Error('Network error'))

    await capturedDragOnDrop([createFile()])
    expect(node.isUploading).toBe(false)
  })

  it('rejects concurrent uploads with a toast', async () => {
    vi.mocked(api.fetchApi).mockImplementation(
      () =>
        new Promise((resolve) =>
          setTimeout(() => resolve(successResponse('a.png')), 50)
        )
    )

    const first = capturedDragOnDrop([createFile('a.png')])
    const second = await capturedDragOnDrop([createFile('b.png')])

    expect(second).toEqual([])
    expect(useToast().warning).toHaveBeenCalledWith('g.uploadAlreadyInProgress')

    await first
  })

  it('calls setDirtyCanvas on start and finish', async () => {
    vi.mocked(api.fetchApi).mockResolvedValueOnce(successResponse('test.png'))

    await capturedDragOnDrop([createFile()])
    expect(node.graph?.setDirtyCanvas).toHaveBeenCalledTimes(2)
  })
})
