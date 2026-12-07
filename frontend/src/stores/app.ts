import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'
import { get } from '@/lib/api'
import type { Whoami } from '@/lib/types'

export const useApp = defineStore('app', () => {
  const who = ref<Whoami | null>(null)
  const whoError = ref<string | null>(null)
  const dark = ref(localStorage.getItem('theme') !== 'light')
  const composerFast = ref(localStorage.getItem('composerFast') === '1')
  const width = ref(window.innerWidth)
  const isMobile = computed(() => width.value < 768)
  const readonly = computed(() => who.value?.readonly ?? true)

  window.addEventListener('resize', () => { width.value = window.innerWidth })
  watch(dark, v => {
    localStorage.setItem('theme', v ? 'dark' : 'light')
    document.documentElement.dataset.theme = v ? 'dark' : 'light'
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', v ? '#101014' : '#f6f7fb')
  }, { immediate: true })
  watch(composerFast, v => localStorage.setItem('composerFast', v ? '1' : '0'))

  async function loadWho() {
    try {
      who.value = await get<Whoami>('/api/whoami')
      whoError.value = null
    } catch (e) {
      whoError.value = String(e)
    }
  }
  return { who, whoError, dark, composerFast, width, isMobile, readonly, loadWho }
})
