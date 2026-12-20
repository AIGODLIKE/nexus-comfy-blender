<script setup lang="ts">
import { storeToRefs } from 'pinia'
import { useI18n } from 'vue-i18n'

import Button from '@/components/ui/button/Button.vue'
import { outputTaskRequest } from './outputSession'
import { useNexusOutputStore } from './nexusOutputStore'
import NexusConnection from './NexusConnection.vue'
import NexusStorage from './NexusStorage.vue'

const { t } = useI18n()
const { attentionTasks } = storeToRefs(useNexusOutputStore())
</script>

<template>
  <div class="space-y-6">
    <NexusConnection />
    <hr class="border-border" />
    <NexusStorage />
    <section
      v-if="attentionTasks.length"
      class="space-y-3"
      :aria-label="t('nexus.attentionResults')"
    >
      <hr class="border-border" />
      <h3 class="text-base font-medium">{{ t('nexus.attentionResults') }}</h3>
      <Button
        v-for="task in attentionTasks"
        :key="task.id"
        class="w-full justify-start"
        variant="secondary"
        @click="outputTaskRequest = task.id"
      >
        {{ t(`nexus.task_${task.status}`) }} ·
        {{ task.job ?? task.workflow ?? t('nexus.taskDetails') }}
      </Button>
    </section>
  </div>
</template>
