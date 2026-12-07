<#
 lead.ps1 - one-call interface for an EXTERNAL lead (Grok Bot) to drive team-orch via orchd HTTP (127.0.0.1 only; mutations are localhost-only).
 Default output is short on purpose (token budget). Usage:
   lead.ps1                                  # bundle: orchd up?, active runs, open escalations + briefs (+ Paths and git diff --stat for E6/E2/E4)
   lead.ps1 bundle [-Full] [-Lines 200]      # -Full: whole brief + git diff limited to -Lines lines
   lead.ps1 start   -Repo R -Name slug [-Title t] [-Goal g] [-Worktree] [-Base b] [-Scheme s] [-Paths a,b]
   lead.ps1 scout   -Run slug -AreasFile areas.json | -AreasJson '[{"name":"api","paths":["src/"],"questions":["..."]}]'   (call it with & from a PowerShell Shell, not via a child powershell: quotes in JSON get mangled)
   lead.ps1 ack     -Esc e1,e2 [-Note text]                                       # seen it, deciding later (wait stops waking on it)
   lead.ps1 plan    -Run slug [-Scheme s] [-Isolation worktree|barrier|settings]     # submit_plan (PLAN.md must already be written)
   lead.ps1 design  -Run slug -Task N [-Path file] [-Summary text]                 # submit_design (closes E10)
   lead.ps1 resolve -Esc eXXXXXX -Decision accept|retry_with_brief|edit_task|split|block|answer [-Note text]
   lead.ps1 pause|resume -Run slug [-Task N]
   lead.ps1 close   -Run slug [-Note text] [-Force]
   lead.ps1 wait    [-Max 600]               # blocks (orch_wait.py) until an unacked escalation appears; exit 0 wake, 1 timeout, 3 idle
   lead.ps1 status  [-Run slug]              # raw compact status JSON
#>
param(
  [Parameter(Position = 0)][string]$Cmd = 'bundle',
  [string]$Run, [string]$Esc, [string]$Decision, [string]$Note, [string]$Repo, [string]$Name, [string]$Title, [string]$Goal,
  [string]$Base, [string]$Scheme, [string[]]$Paths, [string]$Isolation, [int]$Task = 0, [string]$Path, [string]$Summary,
  [string]$AreasJson, [string]$AreasFile, [switch]$Worktree, [switch]$Force, [switch]$Full, [int]$Lines = 200, [int]$Max = 600
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Orch = if ($env:TEAM_ORCH_URL) { $env:TEAM_ORCH_URL.TrimEnd('/') } else { 'http://127.0.0.1:48740' }
$Base_ = (Split-Path -Parent $PSScriptRoot)

function Api([string]$Method, [string]$Uri, $Body = $null, [string]$Client = '', [int]$Timeout = 60) {
  $h = @{}; if ($Client) { $h['X-Orch-Client'] = $Client }
  $p = @{ Uri = "$Orch$Uri"; Method = $Method; UseBasicParsing = $true; TimeoutSec = $Timeout; Headers = $h }
  if ($null -ne $Body) { $p.Body = [Text.Encoding]::UTF8.GetBytes(($Body | ConvertTo-Json -Depth 8 -Compress)); $p.ContentType = 'application/json; charset=utf-8' }
  try {
    $r = Invoke-WebRequest @p
    $txt = [Text.Encoding]::UTF8.GetString($r.RawContentStream.ToArray())
  } catch {
    $txt = $null
    if ($_.Exception.Response) {
      try { $sr = New-Object IO.StreamReader($_.Exception.Response.GetResponseStream(), [Text.Encoding]::UTF8); $txt = $sr.ReadToEnd() } catch {}
    }
    if (-not $txt -and $_.ErrorDetails) { $txt = $_.ErrorDetails.Message }
    if (-not $txt) { throw "orchd request failed: $Method $Uri : $($_.Exception.Message)" }
  }
  return ($txt | ConvertFrom-Json)
}

function Clip([string]$s, [int]$n) { if ($null -eq $s) { return '' }; if ($s.Length -le $n) { $s } else { $s.Substring(0, $n - 1) + '...' } }
function Out-Json($o, [int]$n = 3000) { Clip ($o | ConvertTo-Json -Depth 6 -Compress) $n }

function Task-Paths([string]$runDir, [int]$n) {
  $plan = Join-Path $runDir 'PLAN.md'
  if (-not (Test-Path $plan)) { return @() }
  $inSec = $false
  foreach ($line in (Get-Content $plan -Encoding UTF8)) {
    if ($line -match '^##\s+Task\s+(\d+)\b') { $inSec = ([int]$Matches[1] -eq $n); continue }
    if ($inSec -and $line -match '^Paths:\s*(.+)$') {
      return @($Matches[1].Split(',') | ForEach-Object { $_.Trim().Trim('`') } | Where-Object { $_ -and $_ -ne 'none' })
    }
  }
  return @()
}

function Run-Tree($runInfo, $task) {
  if ($task -and $task.wt) { return [string]$task.wt }
  $rj = Join-Path $runInfo.run_dir 'run.json'
  if (Test-Path $rj) { return [string]((Get-Content $rj -Raw -Encoding UTF8 | ConvertFrom-Json).repo) }
  return ''
}

function Diff-Block($runInfo, $task, [int]$n) {
  $paths = Task-Paths $runInfo.run_dir $n
  $tree = Run-Tree $runInfo $task
  if (-not $tree -or -not (Test-Path $tree)) { return "  (no tree to diff: '$tree')" }
  $o = New-Object Collections.Generic.List[string]
  $o.Add("  Paths: " + ($(if ($paths.Count) { $paths -join ', ' } else { '(none parsed)' })) + "  | tree: $tree")
  $stat = & git -C $tree diff --stat --no-color -- @paths 2>&1
  $o.Add("  diff --stat:"); foreach ($l in ($stat | Select-Object -First 25)) { $o.Add("    $l") }
  $un = & git -C $tree status --short -- @paths 2>&1 | Where-Object { $_ -match '^\?\?' } | Select-Object -First 15
  if ($un) { $o.Add("  untracked:"); foreach ($l in $un) { $o.Add("    $l") } }
  if ($Full) {
    $d = & git -C $tree diff --no-color -- @paths 2>&1
    $o.Add("  diff (first $Lines of $(@($d).Count) lines):"); foreach ($l in ($d | Select-Object -First $Lines)) { $o.Add("    $l") }
  }
  return ($o -join "`n")
}

function Bundle {
  try { $st = Api GET '/orch/status' } catch { Write-Output "orchd: DOWN ($($_.Exception.Message)). Start: powershell -File $Base_\start.ps1"; return }
  $wh = 'n/a'
  try { $w = Api GET '/api/lead_webhook'; $wh = if ($w.active) { "on -> $($w.host)" } elseif ($w.enabled) { 'enabled but inactive (secret/url?)' } else { 'off' } } catch {}
  $active = @($st.runs | Where-Object { $_.status -notin @('DONE', 'CLOSED') })
  Write-Output ("orchd: UP | engines_running={0}/{1} | lead_connected={2} | webhook={3} | runs: {4} active, {5} finished" -f $st.engines_running, $st.max_parallel, $st.lead_connected, $wh, $active.Count, ($st.runs.Count - $active.Count))
  foreach ($r in $active) {
    $ts = ($r.tasks | ForEach-Object { "#$($_.n):$($_.stage)$(if ($_.esc) { '!' + $_.esc })" }) -join ' '
    $sch = ($r.tasks | ForEach-Object { $_.scheme } | Select-Object -Unique) -join '/'
    Write-Output ("RUN {0} [{1}] scheme={2} open_esc={3} | {4}" -f $r.run, $r.status, $sch, $r.open_escalations, (Clip $ts 400))
  }
  $esc = @((Api GET '/orch/escalations?brief=true&deliver=true' -Client 'mcp').escalations)
  Write-Output "OPEN ESCALATIONS: $($esc.Count)"
  foreach ($e in $esc) {
    $age = ''
    try { $c = $e.created; if ($c -is [string]) { $c = [datetime]::Parse($c, [Globalization.CultureInfo]::InvariantCulture, 'AdjustToUniversal,AssumeUniversal') } else { $c = $c.ToUniversalTime() }; $age = ' age=' + [int]((Get-Date).ToUniversalTime() - $c).TotalMinutes + 'm' } catch {}
    Write-Output ("=== {0} {1} {2}{3}{4} options: {5}{6}" -f $e.id, $e.code, $e.run, $(if ($e.task) { " #$($e.task)" }), $age, ($e.options -join ','), $(if ($e.acked) { ' (acked)' }))
    Write-Output (Clip ([string]$e.brief) $(if ($Full) { 6000 } else { 1200 }))
    if ($e.task -and $e.code -in @('E6', 'E2', 'E4', 'E8')) {
      $ri = $st.runs | Where-Object { $_.run -eq $e.run } | Select-Object -First 1
      if ($ri) { $tk = $ri.tasks | Where-Object { $_.n -eq $e.task } | Select-Object -First 1; Write-Output (Diff-Block $ri $tk ([int]$e.task)) }
    }
  }
}

switch ($Cmd.ToLower()) {
  'bundle' { Bundle }
  'status' { $q = if ($Run) { "?run=$([uri]::EscapeDataString($Run))" } else { '' }; Out-Json (Api GET "/orch/status$q") 6000 }
  'start' {
    if (-not $Repo -or -not $Name) { throw 'start needs -Repo and -Name' }
    $b = @{ repo = $Repo; name = $Name; title = $Title; goal = $Goal; worktree = [bool]$Worktree }
    if ($Base) { $b.base = $Base }; if ($Scheme) { $b.scheme = $Scheme }; if ($Paths) { $b.paths = @($Paths) }
    Out-Json (Api POST '/orch/start_run' $b -Timeout 320)
  }
  'scout' {
    if ($AreasFile) { $AreasJson = Get-Content $AreasFile -Raw -Encoding UTF8 }
    if (-not $Run -or -not $AreasJson) { throw 'scout needs -Run and -AreasJson or -AreasFile' }
    Out-Json (Api POST '/orch/scout' @{ run = $Run; areas = @($AreasJson | ConvertFrom-Json) } -Timeout 120)
  }
  'ack' { if (-not $Esc) { throw 'ack needs -Esc id[,id]' }; Out-Json (Api POST '/orch/ack' @{ ids = @($Esc -split ','); note = [string]$Note } -Client 'mcp') }
  'plan' {
    if (-not $Run) { throw 'plan needs -Run' }
    $b = @{ run = $Run }; if ($Scheme) { $b.scheme = $Scheme }; if ($Isolation) { $b.isolation = $Isolation }
    Out-Json (Api POST '/orch/submit_plan' $b -Timeout 300) 4000
  }
  'design' {
    if (-not $Run -or $Task -le 0) { throw 'design needs -Run and -Task' }
    $b = @{ run = $Run; task = $Task }; if ($Path) { $b.path = $Path }; if ($Summary) { $b.summary = $Summary }
    Out-Json (Api POST '/orch/submit_design' $b)
  }
  'resolve' {
    if (-not $Esc -or -not $Decision) { throw 'resolve needs -Esc and -Decision' }
    Out-Json (Api POST '/orch/resolve' @{ esc_id = $Esc; decision = $Decision; note = [string]$Note } -Client 'mcp')
  }
  { $_ -in 'pause', 'resume' } { if (-not $Run) { throw "$Cmd needs -Run" }; $b = @{ run = $Run }; if ($Task -gt 0) { $b.task = $Task }; Out-Json (Api POST "/orch/$($Cmd.ToLower())" $b) }
  'close' { if (-not $Run) { throw 'close needs -Run' }; Out-Json (Api POST '/orch/close_run' @{ run = $Run; note = [string]$Note; force = [bool]$Force }) }
  'wait' { & "$Base_\.venv\Scripts\python.exe" "$Base_\tools\orch_wait.py" --max $Max; exit $LASTEXITCODE }
  default { throw "unknown command '$Cmd' (bundle|status|start|scout|plan|design|resolve|pause|resume|close|wait)" }
}