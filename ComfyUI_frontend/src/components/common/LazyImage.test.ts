import { cleanup, fireEvent, render, screen } from '@testing-library/vue'
import { afterEach, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { useIntersectionObserver } from '@/composables/useIntersectionObserver'
import { fetchTemplate } from '@/nexus/templateTransport'
import { disposeMediaCache } from '@/services/mediaCacheService'

import LazyImage from './LazyImage.vue'

vi.mock(import('@/composables/useIntersectionObserver'))
vi.mock(import('@/nexus/templateTransport'))

const src = 'https://cloud.comfy.org/templates/preview-1.webp'

function intersect(visible: boolean) {
  const calls = vi.mocked(useIntersectionObserver).mock.calls
  const callback = calls[calls.length - 1][1]
  const target = document.createElement('div')
  const rect = target.getBoundingClientRect()
  callback(
    [
      {
        target,
        time: 0,
        rootBounds: rect,
        boundingClientRect: rect,
        intersectionRect: rect,
        intersectionRatio: visible ? 1 : 0,
        isIntersecting: visible
      }
    ],
    new IntersectionObserver(() => {})
  )
}

afterEach(() => {
  cleanup()
  disposeMediaCache()
})

it('shows the cached preview again after scrolling away and back', async () => {
  vi.mocked(fetchTemplate).mockResolvedValue(new Response('preview bytes'))
  vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:cached-preview')
  render(LazyImage, { props: { src, alt: 'Preview' } })

  intersect(true)
  await vi.advanceTimersByTimeAsync(0)
  expect(screen.getByRole('img', { name: 'Preview' })).toHaveAttribute(
    'src',
    'blob:cached-preview'
  )
  intersect(false)
  await nextTick()
  expect(screen.queryByRole('img', { name: 'Preview' })).not.toBeInTheDocument()
  intersect(true)
  await vi.advanceTimersByTimeAsync(0)
  expect(screen.getByRole('img', { name: 'Preview' })).toHaveAttribute(
    'src',
    'blob:cached-preview'
  )
  expect(fetchTemplate).toHaveBeenCalledTimes(1)
})

it('does not let an older download replace the current preview', async () => {
  let finish!: (response: Response) => void
  vi.mocked(fetchTemplate)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve
      })
    )
    .mockResolvedValueOnce(new Response('current preview'))
  vi.spyOn(URL, 'createObjectURL')
    .mockReturnValueOnce('blob:current-preview')
    .mockReturnValueOnce('blob:old-preview')
  const { rerender } = render(LazyImage, { props: { src, alt: 'Preview' } })

  intersect(true)
  await nextTick()
  await rerender({ src: 'https://cloud.comfy.org/templates/current-1.webp' })
  await vi.advanceTimersByTimeAsync(0)
  expect(screen.getByRole('img', { name: 'Preview' })).toHaveAttribute(
    'src',
    'blob:current-preview'
  )
  finish(new Response('old preview'))
  await vi.advanceTimersByTimeAsync(0)
  expect(screen.getByRole('img', { name: 'Preview' })).toHaveAttribute(
    'src',
    'blob:current-preview'
  )
})

it('retries an image display failure and ignores events from the retired image', async () => {
  vi.mocked(fetchTemplate)
    .mockResolvedValueOnce(new Response('first image'))
    .mockResolvedValueOnce(new Response('replacement image'))
  vi.spyOn(URL, 'createObjectURL')
    .mockReturnValueOnce('blob:first')
    .mockReturnValueOnce('blob:replacement')
  const revoke = vi.spyOn(URL, 'revokeObjectURL')
  render(LazyImage, { props: { src, alt: 'Preview' } })
  intersect(true)
  await vi.advanceTimersByTimeAsync(0)
  const oldImage = screen.getByRole('img', { name: 'Preview' })

  await fireEvent.error(oldImage)
  await vi.advanceTimersByTimeAsync(300)
  const currentImage = screen.getByRole('img', { name: 'Preview' })
  expect(currentImage).toHaveAttribute('src', 'blob:replacement')
  await fireEvent.error(oldImage)
  await fireEvent.load(currentImage)
  await vi.advanceTimersByTimeAsync(1000)
  expect(screen.getAllByRole('img', { name: 'Preview' })).toEqual([
    currentImage
  ])
  expect(fetchTemplate).toHaveBeenCalledTimes(2)
  expect(revoke).toHaveBeenCalledWith('blob:first')
})

it('does not retry after the preview was unmounted', async () => {
  vi.mocked(fetchTemplate).mockResolvedValue(new Response('', { status: 503 }))
  const { unmount } = render(LazyImage, { props: { src, alt: 'Preview' } })
  intersect(true)
  await vi.advanceTimersByTimeAsync(0)

  unmount()
  await vi.advanceTimersByTimeAsync(1000)
  expect(fetchTemplate).toHaveBeenCalledTimes(1)
})

it('ignores events from an earlier visit to the same cached image', async () => {
  vi.mocked(fetchTemplate)
    .mockResolvedValueOnce(new Response('first image'))
    .mockResolvedValueOnce(new Response('second image'))
  vi.spyOn(URL, 'createObjectURL')
    .mockReturnValueOnce('blob:first')
    .mockReturnValueOnce('blob:second')
  const { rerender } = render(LazyImage, { props: { src, alt: 'Preview' } })
  intersect(true)
  await vi.advanceTimersByTimeAsync(0)
  const oldImage = screen.getByRole('img', { name: 'Preview' })
  await fireEvent.load(oldImage)
  await rerender({ src: 'https://cloud.comfy.org/templates/second-1.webp' })
  await vi.advanceTimersByTimeAsync(0)
  await fireEvent.load(screen.getByRole('img', { name: 'Preview' }))
  await rerender({ src })
  await vi.advanceTimersByTimeAsync(0)
  const currentImage = screen.getByRole('img', { name: 'Preview' })

  await fireEvent.error(oldImage)
  await vi.advanceTimersByTimeAsync(1000)
  expect(screen.getAllByRole('img', { name: 'Preview' })).toEqual([
    currentImage
  ])
  expect(currentImage).toHaveAttribute('src', 'blob:first')
  expect(fetchTemplate).toHaveBeenCalledTimes(2)
})

it.for([true, false])(
  'retries a failed preview once and then stops (recovered: %s)',
  async (recovered) => {
    vi.mocked(fetchTemplate)
      .mockResolvedValueOnce(new Response('', { status: 503 }))
      .mockResolvedValue(
        new Response('preview', { status: recovered ? 200 : 503 })
      )
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:retried-preview')
    render(LazyImage, { props: { src, alt: 'Preview' } })

    intersect(true)
    await vi.advanceTimersByTimeAsync(0)
    expect(fetchTemplate).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(300)
    await vi.advanceTimersByTimeAsync(0)
    expect(screen.getByRole('img', { name: 'Preview' })).toHaveAttribute(
      'src',
      recovered ? 'blob:retried-preview' : '/assets/images/default-template.png'
    )
    await vi.advanceTimersByTimeAsync(10_000)
    expect(fetchTemplate).toHaveBeenCalledTimes(2)
  }
)
