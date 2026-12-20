<template>
  <div
    v-if="subgraphStore.globalBlueprintState === 'failed'"
    class="flex items-center justify-between gap-2 px-4 py-2 text-sm text-muted-foreground"
    role="status"
  >
    <span>{{ $t('nexus.blueprintsLoadFailed') }}</span>
    <Button
      size="sm"
      variant="secondary"
      @click="subgraphStore.refreshGlobalBlueprints()"
    >
      {{ $t('g.retry') }}
    </Button>
  </div>
</template>

<script setup lang="ts">
import Button from '@/components/ui/button/Button.vue'
import { useSubgraphStore } from '@/stores/subgraphStore'

const subgraphStore = useSubgraphStore()
</script>
