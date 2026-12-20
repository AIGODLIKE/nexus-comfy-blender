import { expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import * as nexusEnvironment from '@/nexus/environment'
import { useSettingStore } from '@/platform/settings/settingStore'

import { useRightSidePanelStore } from './rightSidePanelStore'

vi.mock(import('@/scripts/api'))
vi.mock(import('@/platform/telemetry'))

it('starts Nexus closed despite saved visibility and allows manual toggles', () => {
  vi.spyOn(nexusEnvironment, 'isNexusHost').mockReturnValue(true)
  const settings = useSettingStore()
  settings.settingValues['Comfy.UseNewMenu'] = 'Top'
  settings.settingValues['Comfy.RightSidePanel.IsOpen'] = true
  const panel = useRightSidePanelStore()

  expect(panel.isOpen).toBe(false)
  panel.togglePanel()
  expect(panel.isOpen).toBe(true)
  panel.togglePanel()
  expect(panel.isOpen).toBe(false)
  expect(settings.get('Comfy.RightSidePanel.IsOpen')).toBe(true)
})

it('preserves saved visibility outside Nexus', () => {
  vi.spyOn(nexusEnvironment, 'isNexusHost').mockReturnValue(false)
  const settings = useSettingStore()
  settings.settingValues['Comfy.UseNewMenu'] = 'Top'
  settings.settingValues['Comfy.RightSidePanel.IsOpen'] = true
  const panel = useRightSidePanelStore()

  expect(panel.isOpen).toBe(true)
  panel.closePanel()
  expect(panel.isOpen).toBe(false)
  expect(settings.get('Comfy.RightSidePanel.IsOpen')).toBe(false)
})

it('keeps Nexus closed after leaving the legacy menu', async () => {
  vi.spyOn(nexusEnvironment, 'isNexusHost').mockReturnValue(true)
  const settings = useSettingStore()
  settings.settingValues['Comfy.UseNewMenu'] = 'Top'
  const panel = useRightSidePanelStore()
  panel.openPanel()

  settings.settingValues['Comfy.UseNewMenu'] = 'Disabled'
  await nextTick()
  expect(panel.isOpen).toBe(false)
  settings.settingValues['Comfy.UseNewMenu'] = 'Top'
  await nextTick()
  expect(panel.isOpen).toBe(false)
})
