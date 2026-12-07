export interface Whoami {
  local: boolean; readonly: boolean; client: string | null; tz: string; tz_label: string; tz_offset_min: number
  bound: string[]; ctx_warn: number; ui_built: boolean; legacy: string
}
export interface Agg {
  key: string; split?: string; inp: number; cache_w: number; cache_r: number; out: number; total: number; cost: number
  cost_alt_fast: number; unpriced_tokens: number; events: number; claude_total: number; cursor_total: number
  unpriced_models: string[]; cache_read_share: number
}
export interface Summary { total: Agg; by_source: Agg[] }
export interface Session {
  session: string; project_dir: string | null; cwd: string | null; branch: string | null; first: string | null; last: string | null
  turns: number; max_ctx: number; avg_ctx: number; over_warn: number; runs: string | null; models: string | null
  total: number; cache_r: number; cache_read_share: number; cost: number; side_total: number; side_cost: number; unpriced_tokens: number
}
export interface Turn { ts: string; model: string; ctx: number; inp: number; cache_w: number; cache_r: number; out: number; run: string | null }
export interface Leaks {
  top_cost_sessions: Session[]; top_ctx_sessions: Session[]
  retries: { slug: string; run_status: string; num: number; title: string; status: string; coder_runs: number; review_runs: number; review: string | null; gate: string | null }[]
  open_roles: { slug: string; run_status: string; tag: string; model: string | null; started: string; age_min: number; silent_min: number | null }[]
  failed_roles: { slug: string; tag: string; model: string | null; exit_code: string; finished: string; retry_lines: number }[]
}
export interface Status {
  counts: Record<string, number>; claude_range: [string, string]; cursor_range: [string, string]
  last_import: Record<string, unknown> & { finished?: string; seconds?: number } | null
  import_running: boolean; import_error: string | null; next_import_utc: string | null; bound: string[]
  tz_offset_min: number; ctx_warn: number; assumptions: string[]
}
export interface DbRun {
  run_id: string; slug: string; title: string | null; repo: string | null; status: string; sprint: string | null
  created: string | null; last_ts: string | null; tasks_total: number; tasks_accepted: number; coder_runs: number
  retries: number; review_runs: number; cursor_total: number; cursor_cost: number; lead_total: number; lead_cost: number
  running_roles: number; exact_roles: number
}
export interface OrchTaskBrief {
  n: number; title: string; plan: string; stage: string | null; lane: string; scheme: string | null; budget: number
  coder_runs: number; auto_retries: number; tokens: number; esc: string | null; tag: string | null; last: [string | null, string | null]
  wait?: string | null; isolation?: string | null; wt?: string | null
}
export interface OrchRunBrief { run: string; run_dir: string; status: string; tasks: OrchTaskBrief[]; open_escalations: number; error: string | null }
export interface OrchStatus { cursor: string; engines_running: number; max_parallel: number; lead_connected: boolean; runs: OrchRunBrief[] }
export interface Escalation {
  id: string; code: string; kind: string; task: number | null; why: string; created: string; status: string; options: string[]
  brief?: string; resolution?: { decision: string; ts: string; note?: string } | null; run: string; run_dir: string
}
export interface OrchEvent { seq: number; ts: string; kind: string; run: string | null; task: number | null; esc_id: string | null; text: string }
export interface Reviewer { focus: string; model: string | null; verdict: string | null; primary?: boolean; exit?: number | null; ub?: boolean }
export interface UbState { on: boolean; src: string }
export interface RepoUbInfo { override: UbMode | null; file: boolean | null; file_src: string | null; roles: Record<string, boolean>; skill: boolean; error: string | null; effective: UbMode | null; src: string }
export interface UbView { enabled?: UbState; repo?: { ub: boolean | null; roles: Record<string, boolean>; src: string | null; override: UbMode | null; skill: boolean; repo: string }; plan: 'on' | 'off' | null; plan_roles: Record<string, boolean>; run: UbMode | null; coder?: UbState; accepter?: UbState; reviewers?: (UbState & { focus: string })[] }
export interface TaskState {
  stage?: string; tag?: string | null; coder_runs?: number; auto_retries?: number; round?: number; tokens?: number; esc?: string | null
  log?: [string, string][]; reviews?: { round: number; risk: { score: number; why: string[] } | number | null; caught_by_extra: boolean; reviewers: Reviewer[] }[]
  review_plan?: { focus: string; model: string; report: string; primary?: boolean; tag: string; ub?: boolean; ub_src?: string }[]
  ub?: Record<string, UbState>
  bestof?: { cands: { k: number; wt: string }[]; round?: number }
  bestof_history?: { round: number; results: { k: number; exit: number; verdict: string | null; lines: number; files: number }[]; winner?: number }[]
  risk?: { score: number; why: string[] } | number; sensitive?: boolean; extra_catches?: number; paused_from?: string; scheme_used?: string; scheme_override?: string
  // isolation of parallel tasks: own worktree or shared tree + barrier; wait = why a pending stage does not start yet
  isolation?: 'worktree' | 'barrier'; wt?: string; iso_fallback?: string; wait?: string; merge_conflict?: string[]; merged?: string | null; wt_removed?: string
  [k: string]: unknown
}
export interface RunTask {
  n: number; title: string; plan: string; lane: string; paths: string[]; qa: boolean; blocked_by: number[] | null
  ui?: boolean | null; design?: string | null; design_mode?: string | null
  scheme: string; scheme_summary: string; budget: number
  scheme_cfg: { gate: boolean; accepter: boolean; reviewers: number; review_mode: string; bestof: boolean; auto_retries: number; qa: string
    designer?: { when?: string; mode?: string; lead_review?: boolean } }
  state: TaskState
  ub?: UbView
  isolation?: 'worktree' | 'barrier'
}
export interface RunDetail {
  run: Record<string, unknown> & { slug: string; status: string; run_dir: string; scheme?: string; ub?: UbMode; ub_resolved?: UbState & { repo?: { src: string | null; override: UbMode | null; skill: boolean } }; recommendation?: unknown; scouts?: { area: string; tag: string }[]; scout_reason?: string }
  tasks: RunTask[]; escalations: Escalation[]; events: OrchEvent[]; cursor: string; lead_connected: boolean
}
export type UbMode = 'on' | 'off'
export interface EngineStage { cli?: string; model: string | null; ub?: UbMode | null }
export interface Reviewer2 extends EngineStage { focus: string }
export interface Scheme {
  name: string; description: string; version?: number; builtin?: boolean
  scout: { mode: 'off' | 'on' | 'auto'; max: number; cli?: string; model: string | null; min_areas: number; handoff_fresh_days: number }
  qa: 'plan' | 'on' | 'off'
  ub?: UbMode
  qa_engine?: EngineStage
  designer?: { when: 'off' | 'plan' | 'ui'; mode: 'lead' | 'cli'; lead_review: boolean; cli?: string; model: string | null }
  coder: EngineStage
  gate: boolean
  review: { mode: 'fixed' | 'risk'; reviewers: Reviewer2[]; risk_thresholds: number[]; diff_lines: number; diff_files: number; pool: Reviewer2[] }
  accepter: { enabled: boolean; cli?: string; model: string | null; ub?: UbMode | null }
  bestof: { enabled: boolean; n: number; at_retry: number; min_budget_left: number }
  auto_retries: number
  escalate: { verdict_conflict: boolean; overlap: boolean; budget: boolean; questions: boolean }
  lead_accept: 'always'
  token_budget: number
  summary?: string; stats?: SchemeStats | null; errors?: string[]; warnings?: string[]
}
export interface SchemeStats {
  runs: number; tasks: number; accepted: number; tokens: number; cost: number; escalations: number; retries: number
  reviewer_runs: number; extra_reviewer_runs: number; extra_catches: number; bestof_rounds: number; bestof_wins: number
  avg_cost_per_task: number | null; avg_tokens_per_task: number | null; escalation_rate: number | null
}
export interface SchemeListItem { name: string; description: string; version: number; builtin: boolean; summary: string; errors: string[]; warnings?: string[]; stats: SchemeStats | null; scheme?: Scheme | null }
export interface EngineModel { id: string; label: string; local?: boolean; size?: number; caps?: string[]; price: { input: number | null; cache_read: number | null; output: number | null } | null }
export interface EngineTest { ok: boolean; model: string; ts: string; sec: number; answer: string; exit: number; tokens: number | null; usage_known: boolean; cost_usd?: number | null }
export interface Engine {
  id: string; label: string; adapter: boolean; found: boolean; path: string | null; version?: string; can_write: boolean; tools?: boolean
  usage: 'exact' | 'approx' | 'unknown'; note?: string; models: EngineModel[]; models_source?: string; models_error?: string
  checked?: string; probe_ms?: number; priced?: number; defaults?: Record<string, string>; test?: EngineTest
  auth?: { ok: boolean | null; method: string; note: string; expires?: string | null }; path_source?: string; tiered?: string[]
}
export interface Tier { cli: string; model: string }
export interface EnginesView { ts: string | null; refreshing: boolean; engines: Engine[]; roles: string[]; api_keys: Record<string, boolean>; local: boolean
  tiers?: Record<string, Tier>; role_tiers?: Record<string, string>; per_cli?: Record<string, Record<string, string>> }
export interface McpClient {
  id: string; title: string; config: string; config_exists: boolean; installed: boolean; command: string; restart: string
  connected: boolean; up_to_date: boolean | null; other_servers: string[]
}
export interface SkillTarget { id: string; title: string; path: string; client_present: boolean; installed: boolean; up_to_date: boolean | null }
export interface McpView { local: boolean; clients: McpClient[]; skills: SkillTarget[]; snippet: string; python: string; script: string }
export interface DryRun { ok?: boolean; changed?: boolean; diff?: string; backup?: string | null; error?: string; errors?: string[]; path?: string; message?: string; [k: string]: unknown }
export interface Telegram { enabled: boolean; chat_id: string; token_env: string; token_present: boolean; active: boolean }
export interface Autostart {
  supported: boolean; platform?: 'windows' | 'linux'; manager?: string; task: { state: string; user: string; last_run: string | null; last_result: number; next_run: string | null; delay: string; restart_count: number; trigger: string } | null
  supervisor_pid: number | null; supervisor_alive: boolean | null; server_pid: number | null; scripts: Record<string, string>; error?: string
}

export interface ArchiveRun {
  key: string
  slug: string
  repo: string
  tree: string
  created: string
  kind: string
  status: string
  dir: string
  title: string | null
  tasks_total: number | null
  tasks_accepted: number | null
  prefix: string
  sprint?: string | null
  ambiguous: boolean
  live: boolean
}
export interface ArchiveList {
  items: ArchiveRun[]; total: number; all: number
  prefixes: { prefix: string; n: number }[]
  kinds: string[]; statuses: string[]
}
