<template>
  <Button
    :tooltip="tooltip"
    :aria-disabled="command.disabled?.() || undefined"
    :class="{ 'cursor-not-allowed opacity-40': command.disabled?.() }"
    variant="muted-textonly"
    :aria-label="label"
    @click="() => commandStore.execute(command.id)"
  >
    <i
      :class="
        typeof command.icon === 'function' ? command.icon() : command.icon
      "
    />
  </Button>
</template>

<script setup lang="ts">
import { computed } from 'vue'

import Button from '@/components/ui/button/Button.vue'
import { st } from '@/i18n'
import type { ComfyCommand } from '@/stores/commandStore'
import { useCommandStore } from '@/stores/commandStore'
import { normalizeI18nKey } from '@/utils/formatUtil'

const { command } = defineProps<{
  command: ComfyCommand
}>()

const commandStore = useCommandStore()

const label = computed(() =>
  st(
    `commands.${normalizeI18nKey(command.id)}.label`,
    typeof command.label === 'function'
      ? command.label()
      : (command.label ?? '')
  )
)
const tooltip = computed(
  () =>
    (typeof command.tooltip === 'function'
      ? command.tooltip()
      : command.tooltip) ?? label.value
)
</script>
