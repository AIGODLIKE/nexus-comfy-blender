<template>
  <div
    ref="containerRef"
    class="relative flex size-full items-center justify-center overflow-hidden"
    :class="containerClass"
  >
    <Skeleton v-if="!isImageLoaded" class="absolute inset-0 size-full" />
    <img
      v-if="cachedSrc"
      :key="cachedSrc"
      ref="imageRef"
      :src="cachedSrc"
      :alt="alt"
      draggable="false"
      :class="imageClass"
      :style="imageStyle"
      @load="onImageLoad"
      @error="onImageError"
    />
    <div
      v-if="hasError"
      class="absolute inset-0 flex items-center justify-center"
    >
      <img
        src="/assets/images/default-template.png"
        :alt="alt"
        draggable="false"
        :class="imageClass"
        :style="imageStyle"
      />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue'
import type { StyleValue } from 'vue'

import Skeleton from '@/components/ui/skeleton/Skeleton.vue'
import { useIntersectionObserver } from '@/composables/useIntersectionObserver'
import { useMediaCache } from '@/services/mediaCacheService'

type ClassValue = string | Record<string, boolean> | ClassValue[]

const {
  src,
  alt = '',
  containerClass = '',
  imageClass = '',
  imageStyle,
  rootMargin = '300px'
} = defineProps<{
  src: string
  alt?: string
  containerClass?: ClassValue
  imageClass?: ClassValue
  imageStyle?: StyleValue
  rootMargin?: string
}>()

const containerRef = ref<HTMLElement | null>(null)
const isIntersecting = ref(false)
const isImageLoaded = ref(false)
const hasError = ref(false)
const cachedSrc = ref<string | undefined>(undefined)
const imageRef = ref<HTMLImageElement | null>(null)

const { getCachedMedia, acquireUrl, releaseUrl, invalidateUrl } =
  useMediaCache()
let imageResult: ((loaded: boolean) => void) | undefined

useIntersectionObserver(
  containerRef,
  (entries) => {
    const entry = entries[0]
    isIntersecting.value = entry?.isIntersecting ?? false
  },
  {
    rootMargin,
    threshold: 0.1
  }
)

watch(
  [isIntersecting, () => src],
  async ([visible, source], _, onCleanup) => {
    let active = true
    let acquired: string | undefined
    let completeImage: ((loaded: boolean) => void) | undefined
    onCleanup(() => {
      active = false
      completeImage?.(false)
      imageResult = undefined
      if (acquired) releaseUrl(acquired)
    })

    isImageLoaded.value = false
    cachedSrc.value = undefined
    hasError.value = false
    if (!visible || !source) return

    for (let attempt = 0; attempt < 2; attempt++) {
      if (!active) return
      const media = await getCachedMedia(source)
      if (!active) return
      if (!media.error) {
        const url = acquireUrl(source)
        if (url) {
          acquired = url
          const loaded = await new Promise<boolean>((resolve) => {
            completeImage = resolve
            imageResult = resolve
            cachedSrc.value = url
          })
          if (!active) return
          imageResult = undefined
          if (loaded) return
          invalidateUrl(source, url)
          releaseUrl(url)
          acquired = undefined
          cachedSrc.value = undefined
        }
      }
      if (attempt === 0)
        await new Promise((resolve) => setTimeout(resolve, 300))
    }
    if (active) hasError.value = true
  },
  { immediate: true }
)

const onImageLoad = (event: Event) => {
  if (event.target !== imageRef.value) return
  isImageLoaded.value = true
  hasError.value = false
  imageResult?.(true)
}

const onImageError = (event: Event) => {
  if (event.target !== imageRef.value) return
  isImageLoaded.value = false
  imageResult?.(false)
}
</script>
