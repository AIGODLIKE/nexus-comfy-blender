import { z } from 'zod'

import type { ResultItem } from '@/platform/remote/comfyui/execution/types'
import { zResultItem } from '@/platform/remote/comfyui/execution/types'
import { api } from '@/scripts/api'
import { app } from '@/scripts/app'

const NO_IMAGES: readonly string[] = []

const zSavedImages = z.array(zResultItem)

export function savedImageUrls(
  saved: unknown,
  resolve?: (item: ResultItem) => string | undefined
): readonly string[] {
  const parsed = zSavedImages.safeParse(saved)
  if (!parsed.success) return NO_IMAGES

  const rand = app.getRandParam()
  const previewParam = app.getPreviewFormatParam()

  return parsed.data.map((item) => {
    const resolved = resolve?.(item)
    if (resolved !== undefined) return resolved
    const params = new URLSearchParams(item)
    return api.apiURL(`/view?${params}${previewParam}${rand}`)
  })
}
