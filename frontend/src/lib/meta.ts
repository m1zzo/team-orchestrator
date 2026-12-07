import { ref } from 'vue'
import { get } from './api'

const help = ref<Record<string, string>>({})
let loaded = false
export function useDecisionHelp() {
  if (!loaded) {
    loaded = true
    get<{ decision_help: Record<string, string> }>('/orch/meta').then(m => { help.value = m.decision_help }).catch(() => { loaded = false })
  }
  return help
}
