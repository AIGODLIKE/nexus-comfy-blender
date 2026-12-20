<template>
  <button
    type="button"
    :disabled="
      outputRunning ||
      (!outputConnected && !desktopHostUser) ||
      (outputConnected && quotaEnabled && !freeTierExecutionPermitted)
    "
    class="h-8 rounded-lg bg-blue-600 px-4 text-white disabled:bg-secondary disabled:text-muted-foreground"
    :title="
      outputConnected && quotaEnabled && !freeTierExecutionPermitted
        ? t(
            hasInvalidNodes
              ? 'actionbar.freeTierPartner'
              : 'nexus.freeRunsExhausted'
          )
        : t(
            outputConnected
              ? 'nexus.run'
              : desktopHostUser
                ? nexusCanRun
                  ? 'nexus.connectCloud'
                  : 'nexus.authorizeRun'
                : 'nexus.notConnected'
          )
    "
    @click="run"
  >
    {{
      t(
        outputConnected
          ? 'nexus.run'
          : desktopHostUser
            ? nexusCanRun
              ? 'nexus.connectCloud'
              : 'nexus.authorizeRun'
            : 'nexus.editOnly'
      )
    }}
  </button>
</template>

<script setup lang="ts">
import { useI18n } from 'vue-i18n'
import { useSettingsDialog } from '@/platform/settings/composables/useSettingsDialog'
import { nexusCanRun } from '@/nexus/authSession'
import { runNexusWorkflow } from '@/nexus/execution'
import { useFreeTierQuota } from '@/platform/billing/subscription/composables/useFreeTierQuota'
import {
  desktopHostUser,
  requestDesktopHostSignIn
} from '@/platform/auth/desktopHost/desktopHostSession'
import { outputConnected, outputRunning } from '@/nexus/outputSession'

const { t } = useI18n()
const settings = useSettingsDialog()
const { quotaEnabled, freeTierExecutionPermitted, hasInvalidNodes } =
  useFreeTierQuota()
async function run() {
  if (outputConnected.value) await runNexusWorkflow()
  else if (nexusCanRun.value) settings.show('nexus')
  else await requestDesktopHostSignIn()
}
</script>
