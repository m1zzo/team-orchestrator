import { defineStore } from 'pinia'
import { ref } from 'vue'
import { get } from '@/lib/api'
import type { Escalation, OrchEvent, OrchStatus } from '@/lib/types'

type Listener = (evs: OrchEvent[]) => void

/** orchd live state: SSE /orch/events (does not mark the lead as connected), fallback to polling every 10 s. */
export const useOrch = defineStore('orch', () => {
  const status = ref<OrchStatus | null>(null)
  const open = ref<Escalation[]>([])
  const live = ref<'sse' | 'poll' | 'off'>('off')
  const error = ref<string | null>(null)
  const lastEvent = ref<OrchEvent | null>(null)
  const listeners = new Set<Listener>()
  let es: EventSource | null = null
  let pollTimer: number | null = null
  let refreshTimer: number | null = null
  let started = false

  async function refresh() {
    try {
      const [s, e] = await Promise.all([
        get<OrchStatus>('/orch/status'),
        get<{ escalations: Escalation[] }>('/orch/escalations?brief=true'),
      ])
      status.value = s
      open.value = e.escalations.filter(x => x.status === 'open')
      error.value = null
    } catch (e) {
      error.value = String(e)
    }
  }

  function scheduleRefresh() {
    if (refreshTimer) return
    refreshTimer = window.setTimeout(() => { refreshTimer = null; void refresh() }, 400)
  }

  function startPolling() {
    live.value = 'poll'
    if (pollTimer) return
    pollTimer = window.setInterval(() => { void refresh(); listeners.forEach(l => l([])) }, 10000)
  }

  function connect() {
    if (!('EventSource' in window)) return startPolling()
    es = new EventSource('/orch/events')
    let failures = 0
    es.onopen = () => {
      failures = 0
      live.value = 'sse'
      if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
    }
    es.onmessage = m => {
      try {
        const d = JSON.parse(m.data) as { events: OrchEvent[]; gap: boolean }
        if (d.events?.length) lastEvent.value = d.events[d.events.length - 1]
        listeners.forEach(l => l(d.events || []))
        scheduleRefresh()
      } catch { /* ignore */ }
    }
    es.onerror = () => {
      failures++
      if (failures >= 3) {
        es?.close(); es = null
        startPolling()
        window.setTimeout(() => { if (!es) connect() }, 60000)
      }
    }
  }

  function start() {
    if (started) return
    started = true
    void refresh()
    connect()
  }

  function onEvents(l: Listener) {
    listeners.add(l)
    return () => listeners.delete(l)
  }

  return { status, open, live, error, lastEvent, refresh, start, onEvents }
})
