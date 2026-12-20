import { describe, expect, it, onTestFinished, vi } from 'vitest'

import { useToast } from '@/components/ui/toast/toastStore'
import { useNodeImage, useNodeVideo } from '@/composables/node/useNodeImage'
import { useTelemetry } from '@/platform/telemetry'
import { useCanvasInteractions } from '@/renderer/core/canvas/useCanvasInteractions'
import { useNodeOutputStore } from '@/stores/nodeOutputStore'
import { createMockMediaNode } from '@/renderer/extensions/vueNodes/widgets/composables/domWidgetTestUtils'
import { cloudMediaRoute, resolveCloudMedia } from '@/nexus/resourceTransport'

vi.mock(import('@/renderer/core/canvas/useCanvasInteractions'))
vi.mock(import('@/platform/telemetry'))
vi.mock(import('@/nexus/resourceTransport'))
vi.mock(import('@/platform/telemetry/imageFailureDiagnostics'), () => ({
  describeImageLoadFailure: vi.fn(async () => ({
    source: 'node_image_preview' as const,
    probe_outcome: 'probed' as const,
    status: 404
  }))
}))
vi.mock(import('@/utils/imageUtil'), () => ({
  fitDimensionsToNodeWidth: () => ({ minHeight: 256, minWidth: 256 })
}))

describe('useNodeVideo', () => {
  async function setup() {
    vi.clearAllMocks()

    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([
      'http://video/1.mp4'
    ])
    const node = createMockMediaNode({
      size: [400, 400],
      graph: { setDirtyCanvas: vi.fn() }
    })

    const createdVideos: HTMLVideoElement[] = []
    const realCreateElement = document.createElement.bind(document)
    vi.spyOn(document, 'createElement').mockImplementation(
      (tag: string, opts?: ElementCreationOptions) => {
        const el = realCreateElement(tag, opts)
        if (tag === 'video') createdVideos.push(el as HTMLVideoElement)
        return el
      }
    )

    const { showPreview } = useNodeVideo(node)
    showPreview()

    // happy-dom does not auto-fire onloadeddata for src assignment, so we
    // manually trigger it, then drain the resulting promise chain.
    const video = createdVideos[0]
    video.onloadeddata?.(new Event('loadeddata'))
    await vi.runAllTimersAsync()

    onTestFinished(() => {
      node.widgets[0]?.onRemove?.()
    })

    return { node, video }
  }

  it('creates a video-preview widget and forwards canvas events while alive', async () => {
    const { node, video } = await setup()

    expect(node.widgets[0]?.name).toBe('video-preview')

    video.dispatchEvent(new WheelEvent('wheel', { bubbles: true }))
    video.dispatchEvent(new PointerEvent('pointermove', { bubbles: true }))
    video.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))

    expect(useCanvasInteractions().handleWheel).toHaveBeenCalledTimes(1)
    expect(useCanvasInteractions().handlePointerMove).toHaveBeenCalledTimes(1)
    expect(useCanvasInteractions().handlePointerDown).toHaveBeenCalledTimes(1)
  })

  it('detaches every listener when the widget is removed', async () => {
    const { node, video } = await setup()

    node.widgets[0]?.onRemove?.()

    video.dispatchEvent(new WheelEvent('wheel', { bubbles: true }))
    video.dispatchEvent(new PointerEvent('pointermove', { bubbles: true }))
    video.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }))

    expect(useCanvasInteractions().handleWheel).not.toHaveBeenCalled()
    expect(useCanvasInteractions().handlePointerMove).not.toHaveBeenCalled()
    expect(useCanvasInteractions().handlePointerDown).not.toHaveBeenCalled()
  })
})

describe('canvas node media failure telemetry', () => {
  function stubImages() {
    const created: HTMLImageElement[] = []
    vi.stubGlobal(
      'Image',
      class {
        dataset: Record<string, string> = {}
        onload: (() => void) | null = null
        onerror: (() => void) | null = null
        private srcValue = ''
        get src() {
          return this.srcValue
        }
        // Setting `src` is what starts a load in the real DOM, so recording the
        // instance here is what lets a case fire onload/onerror per attempt.
        set src(value: string) {
          this.srcValue = value
          created.push(this as unknown as HTMLImageElement)
        }
      }
    )
    return created
  }

  // Advances just enough to drain microtasks. `runAllTimersAsync` would fire
  // the 8192ms media timeout and turn an error into a spurious stall.
  const flush = () => vi.advanceTimersByTimeAsync(1)

  it('uses the cloud HDR preview asset while retaining the original file URL', async () => {
    const source =
      '/api/view?filename=light.exr&type=input&preview_id=hdr-preview'
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([source])
    vi.mocked(cloudMediaRoute).mockReturnValue(
      '/api/assets/hdr-preview/content'
    )
    vi.mocked(resolveCloudMedia).mockResolvedValue({
      ok: true,
      url: 'nexus-resource://hdr-preview'
    })
    const created = stubImages()
    const node = createMockMediaNode({ graph: { setDirtyCanvas: vi.fn() } })
    useNodeImage(node).showPreview()
    await flush()
    created[0].onload?.(new Event('load'))
    await flush()
    const requested = vi.mocked(resolveCloudMedia).mock.calls[0][0]
    expect(new URL(requested, location.origin).pathname).toBe(
      '/api/assets/hdr-preview/content'
    )
    expect(node.imgs?.[0].dataset.fileUrl).toBe(source)
    expect(node.imgs?.[0].src).toBe('nexus-resource://hdr-preview')
  })

  it('shows a cloud image even when its download exceeds the media decode timeout', async () => {
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([
      '/api/view?filename=slow-cloud.png'
    ])
    vi.mocked(cloudMediaRoute).mockReturnValue(
      '/api/view?filename=slow-cloud.png'
    )
    let finishDownload!: (
      result: Awaited<ReturnType<typeof resolveCloudMedia>>
    ) => void
    const download = new Promise<Awaited<ReturnType<typeof resolveCloudMedia>>>(
      (resolve) => {
        finishDownload = resolve
      }
    )
    vi.mocked(resolveCloudMedia).mockReturnValue(download)
    const created = stubImages()
    const node = createMockMediaNode({ graph: { setDirtyCanvas: vi.fn() } })

    useNodeImage(node).showPreview()
    await vi.advanceTimersByTimeAsync(20_000)
    finishDownload({ ok: true, url: 'blob:downloaded-image' })
    await flush()
    created[0].onload?.(new Event('load'))
    await flush()

    expect(node.imgs).toEqual([created[0]])
    expect(resolveCloudMedia).toHaveBeenCalledOnce()
    expect(useTelemetry()?.trackImageLoadFailed).not.toHaveBeenCalled()
  })

  it('does not replace the current preview with an older image that finishes later', async () => {
    const urls = vi.mocked(useNodeOutputStore().getNodeImageUrls)
    urls.mockReturnValue(['old.png'])
    const created = stubImages()
    const node = createMockMediaNode({ graph: { setDirtyCanvas: vi.fn() } })
    useNodeImage(node).showPreview()
    urls.mockReturnValue(['new.png'])
    useNodeImage(node).showPreview()
    await flush()

    created[1].onload?.(new Event('load'))
    await flush()
    created[0].onload?.(new Event('load'))
    await flush()

    expect(node.imgs).toEqual([created[1]])
  })

  it('retries only the preview after an uploaded input has been saved', async () => {
    const source = '/api/view?filename=uploaded.png&type=input'
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([source])
    vi.mocked(cloudMediaRoute).mockReturnValue(source)
    vi.mocked(resolveCloudMedia)
      .mockResolvedValueOnce({ ok: false, message: 'Timed out', status: 504 })
      .mockResolvedValueOnce({ ok: true, url: 'blob:uploaded-image' })
    const created = stubImages()
    const node = createMockMediaNode({ graph: { setDirtyCanvas: vi.fn() } })

    useNodeImage(node).showPreview({ uploaded: true })
    await flush()
    const toast = useToast().toasts.at(-1)
    expect(toast).toMatchObject({
      title:
        'File uploaded, but its preview could not be loaded. The file is still selected.',
      action: { label: 'Retry preview' }
    })
    expect(node.imgs).toBeUndefined()
    toast?.action?.onClick()
    await flush()
    expect(resolveCloudMedia).toHaveBeenLastCalledWith(source, undefined, {
      refresh: true
    })
    created[0].onload?.(new Event('load'))
    await flush()
    expect(node.imgs).toEqual([created[0]])
    expect(useToast().toasts).toHaveLength(0)
  })

  it('loads the latest requested preview after a blocking load finishes', async () => {
    const urls = vi.mocked(useNodeOutputStore().getNodeImageUrls)
    urls.mockReturnValue(['old.png'])
    const created = stubImages()
    const node = createMockMediaNode({ graph: { setDirtyCanvas: vi.fn() } })
    useNodeImage(node).showPreview({ block: true })
    urls.mockReturnValue(['new.png'])
    useNodeImage(node).showPreview({ block: true })
    created[0].onload?.(new Event('load'))
    await flush()
    expect(node.imgs).not.toEqual([created[0]])
    expect(created).toHaveLength(2)
    created[1].onload?.(new Event('load'))
    await flush()
    expect(node.imgs).toEqual([created[1]])
    expect(node.isLoading).toBe(false)
  })

  it('reports one failure per url after retries are spent, not one per attempt', async () => {
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([
      '/api/view?filename=gone.png&type=output'
    ])
    const created = stubImages()
    const node = createMockMediaNode({
      size: [400, 400],
      graph: { setDirtyCanvas: vi.fn() }
    })

    const { showPreview } = useNodeImage(node)
    showPreview()

    await flush()
    created[0].onerror?.(new Event('error'))
    await flush()
    created[1].onerror?.(new Event('error'))
    await flush()

    expect(created.length).toBe(2) // initial attempt + one retry
    expect(useTelemetry()?.trackImageLoadFailed).toHaveBeenCalledTimes(1)
    expect(useTelemetry()?.trackImageLoadFailed).toHaveBeenCalledWith(
      expect.objectContaining({
        source: 'canvas_node_image',
        attempts: 2,
        timed_out: false
      })
    )
  })

  it('distinguishes a stalled load from a rejected one', async () => {
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([
      '/api/view?filename=slow.png&type=output'
    ])
    stubImages()
    const node = createMockMediaNode({
      size: [400, 400],
      graph: { setDirtyCanvas: vi.fn() }
    })

    const { showPreview } = useNodeImage(node)
    showPreview()
    // Never fire onerror — let the media timeout win both attempts.
    await vi.runAllTimersAsync()

    expect(useTelemetry()?.trackImageLoadFailed).toHaveBeenCalledWith(
      expect.objectContaining({ source: 'canvas_node_image', timed_out: true })
    )
  })

  it('stays silent when the image loads', async () => {
    vi.mocked(useNodeOutputStore().getNodeImageUrls).mockReturnValue([
      '/api/view?filename=ok.png&type=output'
    ])
    const created = stubImages()
    const node = createMockMediaNode({
      size: [400, 400],
      graph: { setDirtyCanvas: vi.fn() }
    })

    const { showPreview } = useNodeImage(node)
    showPreview()
    await flush()
    created[0].onload?.(new Event('load'))
    await flush()

    expect(useTelemetry()?.trackImageLoadFailed).not.toHaveBeenCalled()
  })
})
