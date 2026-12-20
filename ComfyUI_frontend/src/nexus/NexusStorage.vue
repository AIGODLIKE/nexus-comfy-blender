<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { z } from 'zod'

import Button from '@/components/ui/button/Button.vue'
import Input from '@/components/ui/input/Input.vue'
import { useToast } from '@/components/ui/toast/toastStore'
import { useWorkflowTemplatesStore } from '@/platform/workflow/templates/repositories/workflowTemplatesStore'

import { runBridgeOperation } from './bridge'
import { fetchTemplate } from './templateTransport'

const statusSchema = z.object({
  mode: z.enum(['project', 'custom']),
  directory: z.string(),
  resolvedDirectory: z.string(),
  cache: z.object({
    bytes: z.number(),
    limit: z.number(),
    deferred: z.number(),
    errors: z.array(z.string()),
    migrating: z.boolean()
  })
})

const { t, locale } = useI18n()
const toast = useToast()
const templates = useWorkflowTemplatesStore()
const busy = ref(false)
const status = ref<z.infer<typeof statusSchema>>()
const mode = ref<'project' | 'custom'>('project')
const directory = ref('')

async function control(
  command: string,
  extra: Record<string, string> = {}
): Promise<boolean> {
  try {
    const result: unknown = await runBridgeOperation(() =>
      window
        .acquireNexusWebUI()
        .action.call('plugin.nexus_comfy.storage_control', { command, ...extra })
    )
    const failure = z.object({ error: z.string() }).safeParse(result)
    if (failure.success) {
      toast.error(failure.data.error)
      return false
    }
    status.value = statusSchema.parse(result)
    return true
  } catch (error) {
    toast.error(t('nexus.storageError'), {
      description: error instanceof Error ? error.message : String(error)
    })
    return false
  }
}

async function showSettings() {
  busy.value = true
  if ((await control('status')) && status.value) {
    mode.value = status.value.mode
    directory.value = status.value.directory
  }
  busy.value = false
}

async function saveLocation() {
  busy.value = true
  if (
    await control('configure', {
      mode: mode.value,
      directory: directory.value
    })
  )
    toast.success(t('nexus.locationSaved'))
  busy.value = false
}

async function clearCache() {
  busy.value = true
  if (await control('clear')) toast.success(t('nexus.cacheCleared'))
  busy.value = false
}

async function refreshTemplates() {
  busy.value = true
  try {
    if (!(await control('refresh'))) return
    const names = new Set(['index.json', 'index_logo.json'])
    if (locale.value !== 'en') names.add(`index.${locale.value}.json`)
    for (const name of names) {
      const result = await fetchTemplate(`/templates/${name}`, undefined, {
        force: true
      })
      if (!result.ok) {
        toast.error(await result.text())
        return
      }
    }
    templates.isLoaded = false
    await templates.loadWorkflowTemplates()
    if (!templates.isLoaded) {
      toast.error(t('nexus.downloadError'))
      return
    }
    if (!(await control('status'))) return
    toast.success(t('nexus.templatesRefreshed'))
  } catch (error) {
    toast.error(t('nexus.downloadError'), {
      description: error instanceof Error ? error.message : String(error)
    })
  } finally {
    busy.value = false
  }
}
onMounted(showSettings)
</script>

<template>
  <section class="space-y-4" :aria-label="t('nexus.storage')">
    <h3 class="text-base font-medium">{{ t('nexus.storage') }}</h3>
    <p class="text-sm text-muted-foreground">
      {{ t('nexus.storageDescription') }}
    </p>
    <template v-if="status">
      <label for="nexus-storage-mode" class="block">
        {{ t('nexus.materialLocation') }}
      </label>
      <select
        id="nexus-storage-mode"
        v-model="mode"
        :disabled="busy"
        class="w-full rounded-lg bg-secondary p-2 text-foreground"
      >
        <option value="project">{{ t('nexus.followProject') }}</option>
        <option value="custom">{{ t('nexus.customDirectory') }}</option>
      </select>
      <Input
        v-if="mode === 'custom'"
        v-model="directory"
        :aria-label="t('nexus.customDirectory')"
        :placeholder="t('nexus.directoryPlaceholder')"
        :disabled="busy"
      />
      <i18n-t
        keypath="nexus.currentLocation"
        tag="p"
        class="text-sm break-all text-muted-foreground"
      >
        <template #path>{{ status.resolvedDirectory }}</template>
      </i18n-t>
      <p class="text-sm text-muted-foreground">
        {{ t('nexus.locationHint') }}
      </p>
      <div class="flex gap-2">
        <Button :disabled="busy" @click="saveLocation">
          {{ t('nexus.saveLocation') }}
        </Button>
        <Button :disabled="busy" @click="control('open')">
          {{ t('nexus.openMaterials') }}
        </Button>
      </div>
      <hr class="border-border" />
      <p>
        {{
          t('nexus.cacheUsage', {
            used: (status.cache.bytes / 1048576).toFixed(1),
            limit: status.cache.limit / 1048576
          })
        }}
      </p>
      <p v-if="status.cache.migrating" role="status">
        {{ t('nexus.migratingCache') }}
      </p>
      <p v-if="status.cache.deferred" role="status">
        {{ t('nexus.deferredCleanup') }}
      </p>
      <p class="text-sm text-muted-foreground">
        {{ t('nexus.cacheHint') }}
      </p>
      <p
        v-for="error in status.cache.errors"
        :key="error"
        class="text-sm text-destructive"
        role="alert"
      >
        {{ error }}
      </p>
      <div class="flex gap-2">
        <Button :disabled="busy" @click="refreshTemplates">
          {{ t('nexus.refreshTemplates') }}
        </Button>
        <Button :disabled="busy" @click="clearCache">
          {{ t('nexus.clearCache') }}
        </Button>
      </div>
    </template>
  </section>
</template>
