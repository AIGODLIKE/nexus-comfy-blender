<script setup lang="ts">
import { computed, ref } from 'vue'
import { storeToRefs } from 'pinia'
import { useI18n } from 'vue-i18n'

import Button from '@/components/ui/button/Button.vue'
import Input from '@/components/ui/input/Input.vue'
import { outputConnected } from './outputSession'
import { useNexusOutputStore } from './nexusOutputStore'

const { taskId } = defineProps<{ taskId: string }>()
const { t } = useI18n()
const output = useNexusOutputStore()
const { busy, status } = storeToRefs(output)
const task = computed(() =>
  status.value?.tasks.find((item) => item.id === taskId)
)
const recoveredJob = ref('')

async function act(command: string, id: string) {
  if (await output.taskAction(command, id, recoveredJob.value))
    recoveredJob.value = ''
}
</script>

<template>
  <article v-if="task" class="space-y-3">
    <p>
      <span v-if="task.local_import">{{ t('nexus.localImport') }} · </span>
      {{
        t(
          task.status === 'complete' && task.outputs.length === 0
            ? 'nexus.task_generated'
            : `nexus.task_${task.status}`
        )
      }}
      <span v-if="task.status === 'generating' && task.progress"
        >{{ Math.round(task.progress.value * 100) }}%</span
      >
    </p>
    <p v-if="task.job" class="text-sm break-all">
      {{ t('nexus.taskNumber', { id: task.job }) }}
    </p>
    <p v-if="task.message" role="status">{{ task.message }}</p>
    <p class="text-sm break-all text-muted-foreground">
      {{ task.directory }}
    </p>
    <ul v-if="task.files.length">
      <li v-for="(file, index) in task.files" :key="index">
        {{ file.name }}
        <img
          v-if="file.url && file.mime?.startsWith('image/')"
          :src="file.url"
          :alt="file.name"
          class="my-2 max-h-80 max-w-full rounded-lg object-contain"
        />
        <video
          v-else-if="file.url && file.mime?.startsWith('video/')"
          :src="file.url"
          controls
          class="my-2 max-h-80 max-w-full"
        />
        <audio
          v-else-if="file.url && file.mime?.startsWith('audio/')"
          :src="file.url"
          controls
        />
      </li>
    </ul>
    <template
      v-if="
        task.status === 'uncertain' ||
        (task.status === 'submitting' && !task.active)
      "
    >
      <p>{{ t('nexus.uncertainHint') }}</p>
      <Button
        :disabled="busy || task.active"
        @click="act('confirm_absent', task.id)"
        >{{ t('nexus.confirmNoJob') }}</Button
      >
      <label for="nexus-recover-job">{{ t('nexus.recoverJob') }}</label>
      <Input id="nexus-recover-job" v-model="recoveredJob" />
    </template>
    <Button
      v-if="
        [
          'generating',
          'submitting',
          'uncertain',
          'receive_error',
          'downloading',
          'ready',
          'complete',
          'import_error'
        ].includes(task.status) && !task.local_import
      "
      :disabled="busy || !outputConnected || task.active"
      @click="act('resume', task.id)"
      >{{ t('nexus.receiveOnly') }}</Button
    >
    <template v-if="task.status === 'download_confirmation'">
      <p>
        {{
          t('nexus.confirmLargeDownload', {
            size: ((task.download_bytes ?? 0) / 1073741824).toFixed(2)
          })
        }}
      </p>
      <Button
        :disabled="busy || !outputConnected"
        @click="act('confirm_download', task.id)"
        >{{ t('nexus.confirmDownload') }}</Button
      >
    </template>
    <div
      v-if="['ready', 'import_error'].includes(task.status)"
      class="flex flex-wrap gap-2"
    >
      <Button :disabled="busy" @click="act('import', task.id)">{{
        t('nexus.retryImport')
      }}</Button>
      <Button :disabled="busy" @click="act('retarget', task.id)">{{
        t('nexus.importCurrent')
      }}</Button>
    </div>
  </article>
</template>
