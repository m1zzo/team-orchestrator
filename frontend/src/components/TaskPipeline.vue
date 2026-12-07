<script setup lang="ts">
import { computed } from 'vue'
import { NTag, NIcon, NTooltip, NProgress } from 'naive-ui'
import { CheckmarkCircle, CloseCircle, AlertCircle, EllipseOutline, LockClosedOutline, TrophyOutline, RemoveCircleOutline, TimeOutline } from '@vicons/ionicons5'
import { fmtTok, fmtClock } from '@/lib/format'
import { stageLabel, PLAN_STATUS } from '@/lib/labels'
import type { Escalation, RunTask } from '@/lib/types'

const props = defineProps<{ task: RunTask; escalations: Escalation[]; vertical?: boolean }>()

type St = 'done' | 'active' | 'error' | 'warn' | 'wait' | 'off'
interface Step { key: string; title: string; st: St; note?: string }

const s = computed(() => props.task.state || {})
const esc = computed(() => props.escalations.find(e => e.id === s.value.esc))
const ORDER: Record<string, string> = {
  WAIT: 'coder', READY: 'coder', QA_PENDING: 'qa', QAING: 'qa', RED_PENDING: 'qa', REDCHECK: 'qa',
  CODING: 'coder', BESTOF_PENDING: 'coder', BESTOF_CODING: 'coder', BESTOF_GATE_PENDING: 'coder', BESTOF_GATING: 'coder',
  GATE_PENDING: 'gate', GATING: 'gate', REVIEW_PENDING: 'review', REVIEWING: 'review', ACCEPT_PENDING: 'accept', ACCEPTING: 'accept',
}
const lastReview = computed(() => (s.value.reviews || [])[(s.value.reviews || []).length - 1])
const reviewers = computed(() => {
  if (s.value.stage === 'REVIEWING' && s.value.review_plan?.length) return s.value.review_plan.map(r => ({ focus: r.focus, model: r.model, verdict: null as string | null, ub: r.ub }))
  return (lastReview.value?.reviewers || []).map(r => ({ focus: r.focus, model: r.model, verdict: r.verdict, ub: r.ub }))
})
// ub-mode: what each role gets now (scheme + PLAN + lead's run option); state.ub = what actually ran
const ub = computed(() => {
  const u = props.task.ub
  if (!u) return null
  const rows: { who: string; on: boolean; src: string }[] = []
  if (u.enabled) rows.push({ who: 'задача', ...u.enabled })
  if (u.coder) rows.push({ who: 'кодер', ...u.coder })
  for (const r of u.reviewers || []) rows.push({ who: `ревью ${r.focus}`, on: r.on, src: r.src })
  if (u.accepter && props.task.scheme_cfg.accepter) rows.push({ who: 'приёмщик', ...u.accepter })
  const roles = rows.filter(r => r.who !== 'задача')
  const n = roles.filter(r => r.on).length
  const text = n === roles.length ? 'UB' : n === 0 ? 'без UB' : `UB ${n}/${roles.length}`
  rows.length && rows[0].who === 'задача' && (rows[0].who = 'UB для задачи')
  return { rows, text, type: (n === 0 ? 'default' : n === roles.length ? 'success' : 'info') as 'default' | 'success' | 'info' }
})
const riskScore = computed(() => { const r = s.value.risk; return r == null ? null : typeof r === 'number' ? r : r.score })
// isolation: own git worktree (gate sees only this task's code) or shared tree with a gate barrier
const iso = computed(() => {
  const m = s.value.isolation || props.task.isolation
  if (!m) return null
  if (m === 'worktree') return { text: 'worktree', type: 'info' as const,
    tip: s.value.wt ? `Свой git worktree: ${s.value.wt}. Кодер, gate и ревью видят только код этой задачи; после твоего accept diff переносится в дерево прогона (конфликт → E8).`
      : s.value.merged ? 'Работала в своём worktree; diff уже перенесён в дерево прогона.' : 'Свой git worktree создаётся при запуске кодера.' }
  const fb = s.value.iso_fallback
  return { text: 'общее дерево', type: (fb ? 'warning' : 'default') as 'warning' | 'default',
    tip: (fb ? `worktree недоступен: ${fb}. ` : '') + 'Barrier: gate ждёт, пока другие кодеры в этом дереве допишут, а новые кодеры не стартуют, пока идёт gate.' }
})

const steps = computed<Step[]>(() => {
  const cfg = props.task.scheme_cfg
  const list: Step[] = []
  if (props.task.qa) list.push({ key: 'qa', title: 'QA / red', st: 'wait' })
  list.push({ key: 'coder', title: 'Кодер', st: 'wait' })
  list.push({ key: 'gate', title: 'Gate', st: cfg.gate ? 'wait' : 'off' })
  list.push({ key: 'review', title: 'Ревью', st: cfg.reviewers > 0 || cfg.review_mode === 'risk' ? 'wait' : 'off' })
  list.push({ key: 'accept', title: 'Приёмка Cursor', st: cfg.accepter ? 'wait' : 'off' })
  list.push({ key: 'lead', title: 'Lead', st: 'wait' })

  const stage = s.value.stage || 'WAIT'
  if (stage === 'ACCEPTED' || props.task.plan === 'ACCEPTED') {
    list.forEach(x => { if (x.st !== 'off') x.st = 'done' })
    return list
  }
  let at: string
  let mark: St = 'active'
  if (stage === 'ESCALATED') {
    if (esc.value?.code === 'E6') { at = 'lead'; mark = 'active' }
    else { at = ORDER[s.value.paused_from || ''] || 'coder'; mark = 'error' }
  } else if (stage === 'PAUSED') { at = ORDER[s.value.paused_from || ''] || 'coder'; mark = 'warn' }
  else if (stage === 'BLOCKED') { at = ORDER[s.value.paused_from || ''] || 'coder'; mark = 'error' }
  else { at = ORDER[stage] || 'coder'; if (stage === 'WAIT' || stage === 'READY' || stage.endsWith('_PENDING')) mark = 'wait' }
  const idx = list.findIndex(x => x.key === at)
  list.forEach((x, i) => {
    if (x.st === 'off') return
    if (i < idx) x.st = 'done'
    else if (i === idx) x.st = mark === 'wait' ? 'wait' : mark
  })
  if (mark === 'wait' && idx >= 0) list[idx].note = s.value.wait || 'в очереди'
  return list
})

const icon = (st: St) => ({ done: CheckmarkCircle, active: TimeOutline, error: CloseCircle, warn: AlertCircle, wait: EllipseOutline, off: RemoveCircleOutline })[st]
const verdictType = (v: string | null) => (v === 'OK' || v === 'PASS' ? 'success' : v === 'BLOCKERS' || v === 'FAIL' ? 'error' : 'default')
const budgetPct = computed(() => props.task.budget ? Math.min(100, Math.round(((s.value.tokens || 0) / props.task.budget) * 100)) : 0)
const lastLog = computed(() => (s.value.log || []).slice(-1)[0])
</script>

<template>
  <div class="tp">
    <div class="tp-head">
      <div class="row" style="gap: 8px; min-width: 0; flex: 1">
        <span class="tnum">#{{ task.n }}</span>
        <span class="ttitle">{{ task.title }}</span>
      </div>
      <div class="row" style="gap: 6px">
        <n-tag size="small" :type="stageLabel(s.stage)[1]" :bordered="false">{{ stageLabel(s.stage)[0] }}</n-tag>
        <n-tag size="small" :type="PLAN_STATUS[task.plan] || 'default'" :bordered="false" class="hide-mobile">PLAN: {{ task.plan }}</n-tag>
        <n-tooltip :style="{ maxWidth: '340px' }">
          <template #trigger><router-link :to="`/schemes/${task.scheme}`"><n-tag size="small" round :bordered="true">{{ task.scheme }}</n-tag></router-link></template>
          {{ task.scheme_summary }}
        </n-tooltip>
        <n-tooltip v-if="iso" :style="{ maxWidth: '380px' }">
          <template #trigger><n-tag size="small" :type="iso.type" :bordered="false">{{ iso.text }}</n-tag></template>
          {{ iso.tip }}
        </n-tooltip>
        <n-tooltip v-if="s.merge_conflict?.length" :style="{ maxWidth: '380px' }">
          <template #trigger><n-tag size="small" type="error" :bordered="false">конфликт переноса</n-tag></template>
          Diff задачи не перенёсся в дерево прогона (E8): {{ s.merge_conflict.join(', ') }}
        </n-tooltip>
        <n-tooltip v-if="ub" :style="{ maxWidth: '360px' }">
          <template #trigger><n-tag size="small" :type="ub.type" :bordered="false" class="ubtag">{{ ub.text }}</n-tag></template>
          <div><b>ub-mode</b> (тест до кода · UB-BLOCKER · строка [ub])</div>
          <div v-for="r in ub.rows" :key="r.who">{{ r.who }}: {{ r.on ? 'вкл' : 'выкл' }} — {{ r.src }}</div>
        </n-tooltip>
      </div>
    </div>

    <div class="pipe" :class="{ vertical }">
      <template v-for="(st, i) in steps" :key="st.key">
        <div class="step" :class="'st-' + st.st">
          <div class="step-top">
            <n-icon :component="st.key === 'lead' && st.st === 'wait' ? LockClosedOutline : icon(st.st)" class="sicon" />
            <span class="stitle">{{ st.title }}</span>
          </div>
          <div class="sbody">
            <template v-if="st.st === 'off'"><span class="muted small">выкл. в схеме</span></template>
            <template v-else-if="st.key === 'coder'">
              <div class="small">запусков {{ s.coder_runs || 0 }} · повторов {{ s.auto_retries || 0 }}/{{ task.scheme_cfg.auto_retries }}</div>
              <div v-for="b in s.bestof_history || []" :key="b.round" class="bestof">
                <span class="small muted">best-of, раунд {{ b.round }}:</span>
                <n-tooltip v-for="c in b.results" :key="c.k">
                  <template #trigger>
                    <n-tag size="tiny" :type="b.winner === c.k ? 'success' : verdictType(c.verdict)" :bordered="b.winner === c.k">
                      <template v-if="b.winner === c.k" #icon><n-icon :component="TrophyOutline" /></template>
                      c{{ c.k }} · {{ c.lines }} стр
                    </n-tag>
                  </template>
                  кандидат {{ c.k }}: gate {{ c.verdict || '—' }} (exit {{ c.exit }}), diff {{ c.lines }} строк в {{ c.files }} файлах{{ b.winner === c.k ? ' — победитель' : '' }}
                </n-tooltip>
              </div>
              <div v-if="s.stage?.startsWith('BESTOF') && s.bestof" class="small">best-of: {{ s.bestof.cands.length }} кандидата в worktree</div>
              <div v-if="st.note && st.note !== 'в очереди'" class="small waitnote">{{ st.note }}</div>
            </template>
            <template v-else-if="st.key === 'review'">
              <div class="revs">
                <n-tooltip v-for="r in reviewers" :key="r.focus">
                  <template #trigger><n-tag size="tiny" :type="verdictType(r.verdict)" :bordered="false">{{ r.focus }}{{ r.ub ? ' · UB' : '' }}{{ r.verdict ? ': ' + r.verdict : '' }}</n-tag></template>
                  {{ r.focus }} · {{ r.model || 'модель по умолчанию' }}{{ r.ub === undefined ? '' : r.ub ? ' · ub-mode вкл' : ' · ub-mode выкл' }}
                </n-tooltip>
                <span v-if="!reviewers.length" class="small muted">{{ task.scheme_cfg.review_mode === 'risk' ? 'по риску 1–3' : `${task.scheme_cfg.reviewers} ревьюер.` }}</span>
              </div>
              <div v-if="riskScore != null" class="small muted">риск {{ riskScore }}{{ s.extra_catches ? ` · доп. ревьюеры поймали ${s.extra_catches}` : '' }}</div>
            </template>
            <template v-else-if="st.key === 'lead'">
              <div class="small muted">{{ st.st === 'active' ? 'ждёт твою приёмку (E6)' : st.st === 'done' ? 'принято' : 'всегда, нельзя выключить' }}</div>
            </template>
            <template v-else-if="st.note"><span class="small" :class="st.note === 'в очереди' ? 'muted' : 'waitnote'">{{ st.note }}</span></template>
          </div>
        </div>
        <div v-if="i < steps.length - 1" class="conn" :class="{ done: st.st === 'done' }" />
      </template>
    </div>

    <div class="tp-foot">
      <div class="budget">
        <span class="small muted nowrap">токены {{ fmtTok(s.tokens || 0) }} / {{ fmtTok(task.budget) }}</span>
        <n-progress type="line" :percentage="budgetPct" :show-indicator="false" :height="6" :status="budgetPct >= 100 ? 'error' : budgetPct > 80 ? 'warning' : 'default'" style="width: 140px" />
      </div>
      <span v-if="lastLog" class="small muted ellipsis lastlog">{{ fmtClock(lastLog[0]) }} — {{ lastLog[1] }}</span>
    </div>
  </div>
</template>

<style scoped>
.tp { display: flex; flex-direction: column; gap: 12px; }
.tp-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
.tnum { opacity: .55; font-weight: 600; }
.ttitle { font-weight: 600; font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.pipe { display: flex; align-items: stretch; gap: 0; overflow-x: auto; padding-bottom: 2px; }
.step { flex: 1 1 0; min-width: 130px; border-radius: 10px; padding: 10px 10px 9px; border: 1px solid rgba(127,127,127,.2); background: rgba(127,127,127,.04); display: flex; flex-direction: column; gap: 6px; }
.step-top { display: flex; align-items: center; gap: 6px; }
.stitle { font-weight: 600; font-size: 13px; }
.sicon { font-size: 17px; }
.sbody { display: flex; flex-direction: column; gap: 4px; }
.st-done { border-color: rgba(54,197,160,.45); } .st-done .sicon { color: #36c5a0; }
.st-active { border-color: #5b7cfa; background: rgba(91,124,250,.09); box-shadow: 0 0 0 1px rgba(91,124,250,.35) inset; } .st-active .sicon { color: #5b7cfa; }
.st-error { border-color: rgba(229,89,107,.6); background: rgba(229,89,107,.08); } .st-error .sicon { color: #e5596b; }
.st-warn { border-color: rgba(245,165,36,.6); background: rgba(245,165,36,.08); } .st-warn .sicon { color: #f5a524; }
.st-wait .sicon { opacity: .45; }
.st-off { opacity: .45; border-style: dashed; }
.conn { flex: 0 0 14px; align-self: center; height: 2px; background: rgba(127,127,127,.3); }
.conn.done { background: rgba(54,197,160,.6); }
.revs, .bestof { display: flex; gap: 4px; flex-wrap: wrap; align-items: center; }
.tp-foot { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.budget { display: flex; align-items: center; gap: 8px; }
.lastlog { flex: 1 1 220px; min-width: 0; }
.waitnote { color: #d9921a; line-height: 1.3; }
.pipe.vertical { flex-direction: column; }
@media (max-width: 767px) { .ttitle { white-space: normal; } }
.pipe.vertical .step { min-width: 0; }
.pipe.vertical .conn { width: 2px; height: 10px; flex: 0 0 10px; margin-left: 18px; align-self: flex-start; }
</style>
