import { ref } from 'vue'
import { get } from './api'
import type { Engine, EnginesView } from './types'

/** Shared engine registry (page «Движки», scheme editor selects). */
const view = ref<EnginesView | null>(null)
const error = ref<string | null>(null)
let inflight: Promise<void> | null = null

export function loadEngines(force = false): Promise<void> {
  if (inflight && !force) return inflight
  inflight = get<EnginesView>('/api/engines').then(v => { view.value = v; error.value = null }).catch(e => { error.value = String(e?.message || e) })
    .finally(() => { inflight = null })
  return inflight
}

export function useEngines() {
  if (!view.value && !inflight) void loadEngines()
  const engine = (cli: string | undefined): Engine | undefined => view.value?.engines.find(e => e.id === (cli || 'cursor'))
  const defaultFor = (cli: string | undefined, role: string): string | null => {
    const e = engine(cli)
    return e?.defaults?.[role] || e?.defaults?.['*'] || e?.models?.[0]?.id || null
  }
  const tierOf = (role: string): string => view.value?.role_tiers?.[role] || (role === 'qa' || role === 'reviewer' ? 'smart' : 'fast')
  const tier = (name: string) => view.value?.tiers?.[name]
  /** stage (cli, model) -> what will actually run; "@smart"/"@fast" take CLI and model from the tier. */
  const resolve = (cli: string | undefined, model: string | null | undefined, role: string): { cli: string; model: string | null; tier: string | null } => {
    if (model && model.startsWith('@')) { const t = tier(model.slice(1)); return { cli: t?.cli || cli || 'cursor', model: t?.model || null, tier: model.slice(1) } }
    const c = cli || 'cursor'
    if (model) return { cli: c, model, tier: null }
    const t = tier(tierOf(role))
    return t && t.cli === c ? { cli: c, model: t.model, tier: tierOf(role) } : { cli: c, model: defaultFor(c, role), tier: null }
  }
  return { view, error, engine, defaultFor, tierOf, tier, resolve, reload: () => loadEngines(true) }
}

export const TIER_LABEL: Record<string, string> = { smart: 'умная', fast: 'быстрая' }
export const USAGE_LABEL: Record<string, string> = { exact: 'токены точно', approx: 'токены ≈', unknown: 'токены неизвестны' }
export const ROLE_LABEL: Record<string, string> = { '*': 'все роли', scout: 'разведка', qa: 'QA', designer: 'дизайнер', coder: 'кодер', reviewer: 'ревьюер', accepter: 'приёмщик' }
