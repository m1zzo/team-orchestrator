/** Scheme JSON -> graph model (nodes/edges + dagre layout), shared by the editor panel, library previews and the run page. */
import dagre from '@dagrejs/dagre'
import type { Engine, RunDetail, Scheme } from './types'

export type StageKey = 'start' | 'scout' | 'plan' | 'qa' | 'designer' | 'coder' | 'bestof' | 'gate' | 'review' | 'accepter' | 'leadacc' | 'done' | 'lead'
export type Dir = 'LR' | 'TB'
export type Side = 'left' | 'right' | 'top' | 'bottom'
export interface HandlePos { in: Side; out: Side; loop: Side; esc: Side }
export interface GNode {
  id: StageKey; title: string; sub: string; badges: { text: string; type: 'default' | 'info' | 'warning' | 'error' | 'success' }[]
  off: boolean; optional?: boolean; error?: string; lock?: boolean; kind: 'terminal' | 'stage' | 'lead'
  // live state on the run page
  live?: { active: number; done: number; failed: number; waiting: number; current: boolean }
  x: number; y: number; w: number; h: number; hp: HandlePos
}
export interface GEdge { id: string; source: StageKey; target: StageKey; kind: 'main' | 'retry' | 'bestof' | 'esc' | 'optional'; label?: string; off?: boolean; sh?: string; th?: string }
export interface Graph { nodes: GNode[]; edges: GEdge[]; width: number; height: number; dir: Dir }

export interface GraphCtx {
  engine?: (cli: string | undefined) => Engine | undefined
  defaultFor?: (cli: string | undefined, role: string) => string | null
  resolve?: (cli: string | undefined, model: string | null | undefined, role: string) => { cli: string; model: string | null; tier: string | null }
  ubSrc?: string  // run page: where the run's ub-mode came from (short), shown on the UB badges
}

const W = 176, H = 74

/** ub-mode is opt-in: s.ub = "on" when enabled (by the scheme, or on the run page by run/repo/lead); stage "ub": "off" = role mask. */
export const ubOf = (s: Scheme, st?: { ub?: 'on' | 'off' | null } | null): boolean => (s.ub === 'on' && st?.ub !== 'off')
let ubSrcLabel = ''
const ubBadge = (on: boolean, _s?: Scheme, st?: { ub?: 'on' | 'off' | null } | null): GNode['badges'][number] | null => {
  if (on) return { text: `UB${ubSrcLabel ? ' · ' + ubSrcLabel : ''}`, type: 'success' }
  return st?.ub === 'off' ? { text: 'без UB', type: 'default' } : null  // opt-in off: only show stages masked out
}
const nb = <T>(x: T | null): T[] => (x ? [x] : [])
const fmtPrice = (n: number | null | undefined) => (n == null ? '?' : String(n).replace('.', ','))

function engineInfo(ctx: GraphCtx, cli: string | undefined, model: string | null | undefined, role: string, write: boolean) {
  const r = ctx.resolve?.(cli, model, role)
  const c = r?.cli || cli || 'cursor'
  const m = r ? r.model : (model || ctx.defaultFor?.(c, role) || null)
  const tierTag = r?.tier ? (r.tier === 'smart' ? 'умная' : 'быстрая') : ''
  const badges: GNode['badges'] = []
  let error: string | undefined
  const e = ctx.engine?.(c)
  if (ctx.engine) {
    if (!e || !e.found) error = `CLI ${c} не найден`
    else if (write && !e.can_write) error = `${c} не умеет править файлы`
    else if (m && !e.models.find(x => x.id === m)) error = `модели ${m} нет у ${c}`
  }
  const em = e?.models.find(x => x.id === m)
  let price = ''
  if (em?.local) price = 'локально'
  else if (em?.price) price = `$${fmtPrice(em.price.input)}/$${fmtPrice(em.price.output)} за 1М`
  else if (e && m) price = 'нет цены'
  badges.push({ text: `${tierTag ? tierTag + ' · ' : ''}${c}:${m || 'по умолч.'}`, type: error ? 'error' : 'info' })
  if (price) badges.push({ text: price, type: price === 'нет цены' ? 'warning' : 'default' })
  return { badges, error, label: `${c}:${m || '—'}` }
}

export function buildGraph(s: Scheme, ctx: GraphCtx = {}, dir: Dir = 'LR'): Graph {
  ubSrcLabel = ctx.ubSrc || ''
  const nodes: Raw[] = []
  const edges: GEdge[] = []
  const add = (n: Raw) => nodes.push(n)

  add({ id: 'start', kind: 'terminal', title: 'start_run', sub: 'lead читает ADR и цель', badges: [], off: false })
  const sc = engineInfo(ctx, s.scout.cli, s.scout.model, 'scout', false)
  add({ id: 'scout', kind: 'stage', title: 'Разведка', optional: true,
    sub: `scout() от lead · ≤${s.scout.max} обл.`, badges: [...sc.badges.slice(0, 1),
      { text: s.scout.mode === 'off' ? 'подсказки нет' : s.scout.mode === 'on' ? 'подсказка: всегда' : 'подсказка: по правилу', type: 'default' }],
    off: false, error: sc.error })
  add({ id: 'plan', kind: 'stage', title: 'PLAN от lead', sub: 'submit_plan', badges: [], off: false })
  const qaOff = s.qa === 'off'
  const qe = engineInfo(ctx, s.qa_engine?.cli, s.qa_engine?.model, 'qa', true)
  add({ id: 'qa', kind: 'stage', title: 'QA / red-тесты', sub: qaOff ? 'выключено' : s.qa === 'plan' ? 'как в PLAN' : 'всегда',
    badges: qaOff ? [] : qe.badges.slice(0, 1), off: qaOff, error: qaOff ? undefined : qe.error })
  const dsg = s.designer || { when: 'plan' as const, mode: 'lead' as const, lead_review: false, cli: 'cursor', model: null }
  const dOff = dsg.when === 'off'
  const de = engineInfo(ctx, dsg.cli, dsg.model, 'designer', true)
  const dSub = dOff ? 'выключен' : dsg.mode === 'cli'
    ? (dsg.lead_review ? 'CLI, затем ревью lead' : 'CLI до кодера')
    : 'в сессии лида · E10'
  add({ id: 'designer', kind: 'stage', title: 'Дизайнер', sub: dSub,
    badges: dOff ? [] : [
      { text: dsg.when === 'ui' ? 'поле + эвристика' : 'как в PLAN', type: 'default' },
      ...(dsg.mode === 'cli' ? de.badges.slice(0, 1) : [{ text: 'сессия лида', type: 'info' as const }]),
    ],
    off: dOff, error: (!dOff && dsg.mode === 'cli') ? de.error : undefined })
  const co = engineInfo(ctx, s.coder.cli, s.coder.model, 'coder', true)
  add({ id: 'coder', kind: 'stage', title: 'Кодер', sub: s.auto_retries ? `до ${s.auto_retries} авто-повторов` : 'без авто-повторов',
    badges: [...co.badges, ...nb(ubBadge(ubOf(s, s.coder), s, s.coder))], off: false, error: co.error })
  if (s.bestof.enabled)
    add({ id: 'bestof', kind: 'stage', title: `Best-of-${s.bestof.n}`, sub: `на повторе №${s.bestof.at_retry} · worktree`,
      badges: [{ text: 'меньший diff, прошедший gate', type: 'default' }], off: false, error: co.error })
  add({ id: 'gate', kind: 'stage', title: 'Gate', sub: s.gate ? 'сборка · тесты · scope' : 'выключен', badges: [], off: !s.gate })

  const fixed = s.review.mode === 'fixed'
  const revs = fixed ? s.review.reviewers : s.review.pool
  const revErr = revs.map(r => engineInfo(ctx, r.cli, r.model, 'reviewer', false)).find(x => x.error)?.error
  const revOff = fixed && !revs.length
  add({ id: 'review', kind: 'stage', title: revOff ? 'Ревью' : fixed ? `Ревью ×${revs.length}` : 'Ревью 1–3 по риску',
    sub: revOff ? 'без ревью' : fixed ? revs.map(r => r.focus).join(' · ') : `пороги ${s.review.risk_thresholds.join('/')} · пул ${revs.length}`,
    badges: revOff ? [] : [{ text: fixed && revs.length > 1 ? 'единогласно, иначе E4' : 'BLOCKERS → повтор', type: 'default' }, ...nb(revUb(s, revs))],
    off: revOff, error: revOff ? undefined : revErr })
  const ac = engineInfo(ctx, s.accepter.cli, s.accepter.model, 'accepter', false)
  add({ id: 'accepter', kind: 'stage', title: 'Приёмка Cursor', sub: s.accepter.enabled ? 'проверка Acceptance' : 'выключена',
    badges: s.accepter.enabled ? [...ac.badges.slice(0, 1), ...nb(ubBadge(ubOf(s, s.accepter), s, s.accepter))] : [], off: !s.accepter.enabled, error: s.accepter.enabled ? ac.error : undefined })
  add({ id: 'leadacc', kind: 'stage', title: 'Приёмка lead', sub: 'всегда (E6)', badges: [{ text: 'нельзя отключить', type: 'success' }], off: false, lock: true })
  add({ id: 'done', kind: 'terminal', title: 'Готово', sub: `бюджет ${(s.token_budget / 1e6).toLocaleString('ru-RU')}M ток./задачу`, badges: [], off: false })
  add({ id: 'lead', kind: 'lead', title: 'Lead (Claude Code)', sub: 'решает эскалации E1–E10', badges: [], off: false })

  // main flow (disabled stages stay in the chain, greyed: tasks pass through them)
  const chain: StageKey[] = ['start', 'plan', 'qa', 'designer', 'coder', 'gate', 'review', 'accepter', 'leadacc', 'done']
  for (let i = 0; i < chain.length - 1; i++) edges.push({ id: `m-${chain[i]}`, source: chain[i], target: chain[i + 1], kind: 'main' })
  edges.push({ id: 'o-scout-in', source: 'start', target: 'scout', kind: 'optional', label: 'по желанию' })
  edges.push({ id: 'o-scout-out', source: 'scout', target: 'plan', kind: 'optional' })
  if (s.bestof.enabled) {
    edges.push({ id: 'b-in', source: 'coder', target: 'bestof', kind: 'bestof', label: `повтор №${s.bestof.at_retry}` })
    edges.push({ id: 'b-out', source: 'bestof', target: 'gate', kind: 'bestof' })
  }
  // auto-retries back to the coder
  if (s.auto_retries > 0) {
    const checkers: StageKey[] = (['gate', 'review', 'accepter'] as StageKey[]).filter(k => !nodes.find(n => n.id === k)?.off)
    const why = checkers.map(k => ({ gate: 'gate', review: 'BLOCKERS', accepter: 'отказ' } as Record<string, string>)[k]).join(' / ')
    // one loop edge (from the gate, or the first enabled checker) — the checkers' own badges say they send work back
    if (checkers.length) edges.push({ id: 'r-loop', source: checkers[0], target: 'coder', kind: 'retry', label: `↺ ×${s.auto_retries}: ${why}` })
  }
  // escalations to the lead
  const esc = (src: StageKey, codes: (string | false)[]) => {
    const c = codes.filter(Boolean) as string[]
    if (c.length) edges.push({ id: `e-${src}`, source: src, target: 'lead', kind: 'esc', label: c.join(' ') })
  }
  esc('plan', ['E1'])
  esc('scout', ['E9'])
  esc('designer', [!dOff && 'E10'])
  esc('coder', ['E2', s.escalate.questions && 'E3', (s.escalate.budget || s.escalate.overlap) && 'E5', 'E8'])
  esc('review', [!revOff && s.escalate.verdict_conflict && 'E4'])
  esc('leadacc', ['E6'])
  esc('done', ['E7'])
  for (const n of nodes) if ((n.id === 'review' || n.id === 'accepter') && !n.off && s.auto_retries > 0) n.badges.push({ text: '↺ повтор кодера', type: 'warning' })
  return dir === 'LR' ? snake(nodes, edges) : layout(nodes, edges, dir)
}

function revUb(s: Scheme, revs: { focus: string; ub?: 'on' | 'off' | null }[]): GNode['badges'][number] | null {
  const masked = revs.filter(r => r.ub === 'off').map(r => r.focus)
  if (s.ub !== 'on') return masked.length ? { text: `без UB: ${masked.join(', ')}`, type: 'default' } : null
  const on = revs.filter(r => ubOf(s, r)).map(r => r.focus)
  if (on.length === revs.length) return ubBadge(true)
  if (!on.length) return { text: 'без UB', type: 'default' }
  return { text: `UB: ${on.join(', ')}`, type: 'success' }
}

type Raw = Omit<GNode, 'x' | 'y' | 'w' | 'h' | 'hp'>

/** Desktop: two-row "snake" — row 1 left→right (start…gate), row 2 right→left (review…done), optional branches in a top lane,
 *  the lead on the right between the rows so escalation edges run in the channel between them. Readable at ~0.8 zoom. */
function snake(raw: Raw[], edges: GEdge[]): Graph {
  const CW = W + 40, Y0 = 0, Y1 = 112, Y2 = 330
  const pos: Partial<Record<StageKey, [number, number, HandlePos]>> = {
    scout: [0.6, Y0, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
    bestof: [4.6, Y0, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
    start: [0, Y1, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
    plan: [1, Y1, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
    qa: [2, Y1, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
    designer: [3, Y1, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
    coder: [4, Y1, { in: 'left', out: 'right', loop: 'bottom', esc: 'bottom' }],
    gate: [5, Y1, { in: 'left', out: 'bottom', loop: 'bottom', esc: 'right' }],
    review: [5, Y2, { in: 'top', out: 'left', loop: 'bottom', esc: 'right' }],
    accepter: [4, Y2, { in: 'right', out: 'left', loop: 'bottom', esc: 'top' }],
    leadacc: [3, Y2, { in: 'right', out: 'left', loop: 'bottom', esc: 'top' }],
    done: [1.5, Y2, { in: 'right', out: 'left', loop: 'bottom', esc: 'top' }],
    lead: [6.2, (Y1 + H + Y2) / 2 - H / 2, { in: 'left', out: 'right', loop: 'top', esc: 'bottom' }],
  }
  // the gate's escalations are none; the review's go right to the lead; row-1 nodes go down into the channel
  const nodes: GNode[] = raw.map(n => { const [c, y, hp] = pos[n.id]!; return { ...n, x: 12 + c * CW, y: y + 12, w: W, h: H, hp } })
  // branches into the top lane leave from the top of start/coder and re-enter plan/gate from the top
  const lane = new Set<StageKey>(['scout', 'bestof'])
  edges = edges.map(e => (e.kind === 'optional' || e.kind === 'bestof')
    ? { ...e, sh: lane.has(e.source) ? 'out' : 'up-s', th: lane.has(e.target) ? 'in' : 'up-t' } : e)
  const hasTop = raw.some(n => n.id === 'scout' || n.id === 'bestof')
  const shift = hasTop ? 0 : -Y1
  for (const n of nodes) n.y += shift
  return { nodes, edges, width: Math.max(...nodes.map(n => n.x + n.w)) + 12, height: Math.max(...nodes.map(n => n.y + n.h)) + 12, dir: 'LR' }
}

function layout(raw: Raw[], edges: GEdge[], dir: Dir): Graph {
  const hp: HandlePos = dir === 'LR' ? { in: 'left', out: 'right', loop: 'top', esc: 'bottom' } : { in: 'top', out: 'bottom', loop: 'left', esc: 'right' }
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: dir, nodesep: dir === 'LR' ? 34 : 26, ranksep: dir === 'LR' ? 46 : 40, marginx: 12, marginy: 12 })
  g.setDefaultEdgeLabel(() => ({}))
  for (const n of raw) if (n.id !== 'lead') g.setNode(n.id, { width: W, height: H })
  for (const e of edges) if (e.kind === 'main' || e.kind === 'bestof' || e.kind === 'optional') g.setEdge(e.source, e.target, { weight: e.kind === 'main' ? 4 : 1, minlen: 1 })
  dagre.layout(g)
  const nodes: GNode[] = raw.filter(n => n.id !== 'lead').map(n => { const p = g.node(n.id); return { ...n, x: p.x - W / 2, y: p.y - H / 2, w: W, h: H, hp } })
  const maxX = Math.max(...nodes.map(n => n.x + n.w)), maxY = Math.max(...nodes.map(n => n.y + n.h))
  const minX = Math.min(...nodes.map(n => n.x)), minY = Math.min(...nodes.map(n => n.y))
  const lead = raw.find(n => n.id === 'lead')!
  // the lead sits beside the flow: below it (LR) or to the right of it (TB), so escalation edges don't cross the chain
  const L = dir === 'LR'
    ? { ...lead, x: (minX + maxX) / 2 - W / 2, y: maxY + 70, w: W, h: H, hp: { ...hp, in: 'top' as Side } }
    : { ...lead, x: maxX + 60, y: (minY + maxY) / 2 - H / 2, w: W, h: H, hp: { ...hp, in: 'left' as Side } }
  nodes.push(L)
  return { nodes, edges, width: Math.max(maxX, L.x + W) + 12, height: Math.max(maxY, L.y + H) + 12, dir }
}

/** Run page: map task stages onto graph nodes. */
const STAGE_NODE: Record<string, StageKey> = {
  WAIT: 'coder', READY: 'coder', TODO: 'coder', CODING: 'coder',
  QA_PENDING: 'qa', QAING: 'qa', RED_PENDING: 'qa', REDCHECK: 'qa',
  DESIGN_PENDING: 'designer', DESIGNING: 'designer',
  BESTOF_PENDING: 'bestof', BESTOF_CODING: 'bestof', BESTOF_GATE_PENDING: 'bestof', BESTOF_GATING: 'bestof',
  GATE_PENDING: 'gate', GATING: 'gate', REVIEW_PENDING: 'review', REVIEWING: 'review', ACCEPT_PENDING: 'accepter', ACCEPTING: 'accepter',
  ACCEPTED: 'done', BLOCKED: 'done',
}
const WAITING = new Set(['WAIT', 'READY', 'TODO', 'QA_PENDING', 'RED_PENDING', 'DESIGN_PENDING', 'BESTOF_PENDING', 'GATE_PENDING', 'REVIEW_PENDING', 'ACCEPT_PENDING'])

export function applyRunState(gr: Graph, d: RunDetail): Graph {
  const live = new Map<StageKey, NonNullable<GNode['live']>>()
  const L = (k: StageKey) => { if (!live.has(k)) live.set(k, { active: 0, done: 0, failed: 0, waiting: 0, current: false }); return live.get(k)! }
  const st = d.run.status
  const order: StageKey[] = ['start', 'scout', 'plan', 'qa', 'designer', 'coder', 'bestof', 'gate', 'review', 'accepter', 'leadacc', 'done', 'lead']
  const batches = (d.run.scout_batches as { status: string }[] | undefined) || []
  if (batches.some(b => b.status === 'running') || st === 'SCOUTING') L('scout').active++
  else if (batches.length) L('scout').done++
  if (st === 'DRAFT') L('plan').active++
  else { L('start').done++; L('plan').done++ }
  const openEsc = d.escalations.filter(e => e.status === 'open')
  if (openEsc.length) L('lead').active += openEsc.length
  for (const t of d.tasks) {
    let stage = t.state.stage || 'WAIT'
    if (stage === 'PAUSED') stage = String((t.state as Record<string, unknown>).paused_from || 'WAIT')
    let k: StageKey | undefined = STAGE_NODE[stage]
    if (stage === 'ESCALATED') {
      const e = openEsc.find(x => x.task === t.n)
      k = e?.code === 'E6' ? 'leadacc' : e?.code === 'E10' ? 'designer' : 'lead'
    }
    if (!k) continue
    const x = L(k)
    if (stage === 'ACCEPTED') x.done++
    else if (stage === 'BLOCKED') x.failed++
    else if (WAITING.has(stage)) x.waiting++
    else x.active++
  }
  let cur: StageKey | null = null
  for (const k of order) if (live.get(k)?.active) cur = cur ?? k
  if (cur) L(cur).current = true
  return { ...gr, nodes: gr.nodes.map(n => (live.has(n.id) ? { ...n, live: live.get(n.id) } : n)) }
}

export const NODE_STAGE_ID: Partial<Record<StageKey, string>> = {
  scout: 'st-scout', qa: 'st-qa', designer: 'st-designer', coder: 'st-coder', gate: 'st-gate', review: 'st-review', accepter: 'st-accepter',
  bestof: 'st-bestof', leadacc: 'st-leadacc', done: 'st-budget', lead: 'st-escalate', plan: 'st-scout', start: 'st-scout',
}
