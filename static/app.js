"use strict";
const $ = (id) => document.getElementById(id);
let TZ = 240, WARN = 150000, charts = {};

const fmtN = (n) => { n = n || 0; const a = Math.abs(n);
  if (a >= 1e9) return (n / 1e9).toFixed(2) + "B"; if (a >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (a >= 1e3) return (n / 1e3).toFixed(1) + "K"; return String(Math.round(n)); };
const fmtUsd = (v) => "$" + (v || 0).toLocaleString("ru-RU", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const costCell = (r) => {
  if (!r.cost && r.unpriced_tokens) return `<span class="np">нет цены</span>`;
  let s = fmtUsd(r.cost);
  if (r.unpriced_tokens) s += ` <span class="np" title="${(r.unpriced_models||[]).join(", ")}">+ ${fmtN(r.unpriced_tokens)} без цены</span>`;
  return s; };
const pct = (x) => (100 * (x || 0)).toFixed(1) + "%";
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const tz = (ts) => { if (!ts) return ""; const d = new Date(ts.replace(" ", "T") + "Z"); d.setUTCMinutes(d.getUTCMinutes() + TZ);
  return d.toISOString().slice(0, 16).replace("T", " "); };
const tzLbl = () => `UTC${TZ >= 0 ? "+" : "-"}${Math.abs(TZ) / 60}`;
const q = () => { const p = new URLSearchParams(); if ($("frm").value) p.set("frm", $("frm").value); if ($("to").value) p.set("to", $("to").value); return p.toString(); };
const get = async (u) => { const r = await fetch(u); if (!r.ok) throw new Error(u + " " + r.status); return r.json(); };

function table(el, cols, rows, opts = {}) {
  const h = cols.map((c) => `<th class="${c.l ? "l" : ""}">${c.t}</th>`).join("");
  const b = rows.map((r, i) => `<tr class="${opts.click ? "click" : ""}" data-i="${i}">` +
    cols.map((c) => `<td class="${c.l ? "l" : ""} ${c.cls ? c.cls(r) : ""}">${c.f ? c.f(r) : esc(r[c.k])}</td>`).join("") + "</tr>").join("");
  $(el).innerHTML = `<div class="scroll"><table><thead><tr>${h}</tr></thead><tbody>${b || `<tr><td class="l muted" colspan="${cols.length}">пусто</td></tr>`}</tbody></table></div>`;
  if (opts.click) $(el).querySelectorAll("tr.click").forEach((tr) => tr.onclick = () => opts.click(rows[+tr.dataset.i]));
}

const aggCols = (title) => [
  {t: title, k: "key", l: 1}, {t: "токены", f: (r) => fmtN(r.total)}, {t: "cache read", f: (r) => pct(r.cache_read_share)},
  {t: "output", f: (r) => fmtN(r.out)}, {t: "$ по прайсу", f: costCell}, {t: "событий", f: (r) => fmtN(r.events)}];

function kpis(s) {
  const t = s.total, src = Object.fromEntries(s.by_source.map((x) => [x.key, x]));
  const c = src["Claude Code"] || {}, u = src["Cursor"] || {};
  const k = [
    ["Всего токенов", fmtN(t.total)], ["$ по прайсу (что имеет цену)", fmtUsd(t.cost)],
    ["Доля cache read", pct(t.cache_read_share)],
    ["Claude Code (лид)", `${fmtN(c.total)} · ${fmtUsd(c.cost)}`], ["Cursor (CSV)", `${fmtN(u.total)} · ${fmtUsd(u.cost)}`],
    ["Если composer-2.5 был бы Fast", fmtUsd(t.cost_alt_fast)],
    ["Без цены", `${fmtN(t.unpriced_tokens)} ток.`, (t.unpriced_models || []).join(", ")],
  ];
  $("kpis").innerHTML = k.map(([l, v, title]) => `<div class="kpi" title="${esc(title || "")}"><div class="l">${l}</div><div class="v">${v}</div></div>`).join("");
}

function dayCharts(rowsC, rowsU) {
  const days = [...new Set([...rowsC, ...rowsU].map((r) => r.key))].sort();
  const m = (rows, f) => { const o = Object.fromEntries(rows.map((r) => [r.key, f(r)])); return days.map((d) => o[d] || 0); };
  const mk = (id, label, dsets) => { charts[id]?.destroy();
    charts[id] = new Chart($(id), {type: "bar", data: {labels: days, datasets: dsets},
      options: {maintainAspectRatio: false, plugins: {title: {display: true, text: label, color: "#c9d1dd"}, legend: {labels: {color: "#c9d1dd"}}},
        scales: {x: {stacked: true, ticks: {color: "#8a93a3"}}, y: {stacked: true, ticks: {color: "#8a93a3", callback: (v) => id === "chDayTok" ? fmtN(v) : "$" + v}}}}}); };
  mk("chDayCost", "$ по прайсу в день", [
    {label: "Claude Code", data: m(rowsC, (r) => r.cost), backgroundColor: "#c9845a"},
    {label: "Cursor", data: m(rowsU, (r) => r.cost), backgroundColor: "#5aa9ff"}]);
  mk("chDayTok", "Токены в день", [
    {label: "Claude cache read", data: m(rowsC, (r) => r.cache_r), backgroundColor: "#8a5a3c"},
    {label: "Claude прочее", data: m(rowsC, (r) => r.total - r.cache_r), backgroundColor: "#e0a070"},
    {label: "Cursor cache read", data: m(rowsU, (r) => r.cache_r), backgroundColor: "#2f5f8f"},
    {label: "Cursor прочее", data: m(rowsU, (r) => r.total - r.cache_r), backgroundColor: "#7fc0ff"}]);
}

const sessCols = [
  {t: "сессия", l: 1, f: (r) => `<code>${esc(r.session.slice(0, 8))}</code> <span class="muted">${esc(r.project_dir || "")}</span>`},
  {t: "прогоны (≈)", l: 1, f: (r) => esc(r.runs || "")},
  {t: `период, ${tzLbl()}`, f: (r) => `${tz(r.first)} → ${tz(r.last).slice(5)}`},
  {t: "ходов", f: (r) => r.turns}, {t: "токены", f: (r) => fmtN(r.total)}, {t: "cache read", f: (r) => pct(r.cache_read_share)},
  {t: "ср. контекст", f: (r) => fmtN(r.avg_ctx), cls: (r) => r.avg_ctx > WARN ? "bad" : ""},
  {t: "макс", f: (r) => fmtN(r.max_ctx), cls: (r) => r.max_ctx > WARN ? "warn" : ""},
  {t: `ходов >${fmtN(WARN)}`, f: (r) => r.over_warn ? `${r.over_warn} (${pct(r.over_warn / Math.max(1, r.turns))})` : "0", cls: (r) => r.over_warn ? "bad" : ""},
  {t: "$ лид", f: (r) => costCell(r)}, {t: "сабагенты", f: (r) => r.side_total ? `${fmtN(r.side_total)} · ${fmtUsd(r.side_cost)}` : ""}];

async function showSession(s) {
  const d = await get(`/api/session/${encodeURIComponent(s.session)}/turns`);
  $("sessChartBox").classList.remove("hidden");
  $("sessTitle").textContent = `Сессия ${s.session} · ${d.turns} ходов · ${s.runs || "без прогона"}`;
  charts.sess?.destroy();
  charts.sess = new Chart($("chSess"), {type: "line", data: {labels: d.points.map((p) => tz(p.ts)), datasets: [
      {label: "контекст хода", data: d.points.map((p) => p.ctx), borderColor: "#5aa9ff", pointRadius: 0, borderWidth: 1,
       segment: {borderColor: (c) => c.p1.parsed.y > d.warn ? "#ff6b6b" : "#5aa9ff"}},
      {label: "порог", data: d.points.map(() => d.warn), borderColor: "#f0b75a", borderDash: [6, 4], pointRadius: 0, borderWidth: 1}]},
    options: {maintainAspectRatio: false, animation: false, plugins: {legend: {labels: {color: "#c9d1dd"}}},
      scales: {x: {ticks: {color: "#8a93a3", maxTicksLimit: 12}}, y: {ticks: {color: "#8a93a3", callback: fmtN}}}}});
  $("sessChartBox").scrollIntoView({behavior: "smooth", block: "nearest"});
}

async function showRun(r) {
  const d = await get(`/api/run?id=${encodeURIComponent(r.run_id)}`);
  $("runDetail").innerHTML = `<h3>${esc(d.run.slug)} — ${esc(d.run.title)}</h3><div id="rdT"></div><h3>Роли (токены Cursor: «точно» из usage.json, иначе ≈ по окну времени в CSV)</h3><div id="rdP"></div>`;
  table("rdT", [{t: "#", k: "num"}, {t: "задача", k: "title", l: 1}, {t: "статус", k: "status", cls: (x) => x.status === "ACCEPTED" ? "ok" : ""},
    {t: "полоса", k: "role"}, {t: "ревью", k: "review", cls: (x) => x.review === "BLOCKERS" ? "bad" : ""}, {t: "gate", k: "gate", cls: (x) => x.gate === "FAIL" ? "bad" : ""},
    {t: "accept", k: "accept"}, {t: "accept лида", k: "lead_accept"}, {t: "запусков кодера", k: "coder_runs", cls: (x) => x.coder_runs >= 3 ? "bad" : ""},
    {t: "ревью", k: "review_runs"}], d.tasks);
  table("rdP", [{t: "роль", k: "tag", l: 1}, {t: "модель", k: "model"}, {t: `старт, ${tzLbl()}`, f: (x) => tz(x.started)}, {t: "финиш", f: (x) => tz(x.finished)},
    {t: "exit", k: "exit_code", cls: (x) => x.exit_code && x.exit_code !== "0" ? "bad" : ""}, {t: ".done", f: (x) => x.has_done ? "да" : "<span class='warn'>нет</span>"},
    {t: "ретраи API", k: "retry_lines"}, {t: "источник", f: (x) => x.usage_source === "exact" ? "<span class='ok'>точно (usage.json)</span>" : (x.usage_source || "")},
    {t: "токены", f: (x) => fmtN(x.cursor_total)}, {t: "$", f: (x) => fmtUsd(x.cursor_cost)}], d.participants);
  $("runDetail").scrollIntoView({behavior: "smooth", block: "nearest"});
}

async function loadStatus() {
  const s = await get("/api/status");
  TZ = s.tz_offset_min; WARN = s.ctx_warn; $("warnLbl").textContent = fmtN(WARN);
  const li = s.last_import;
  $("importState").textContent = s.import_running ? "импорт идёт…" :
    (li ? `импорт: ${tz(li.finished)} ${tzLbl()}, ${li.seconds} с` : "импорта ещё не было") + (s.import_error ? " · ошибка: " + s.import_error : "");
  $("assumptions").innerHTML = "Допущения: " + s.assumptions.map(esc).join(" · ");
  $("footer").innerHTML = `Ходов Claude: ${fmtN(s.counts.claude_turns)} (${tz(s.claude_range[0])} → ${tz(s.claude_range[1])}) · строк Cursor CSV: ${fmtN(s.counts.cursor_rows)} (${tz(s.cursor_range[0])} → ${tz(s.cursor_range[1])}) · ролей с точным usage.json: ${s.counts.role_usage} (заменили строк CSV: ${s.counts.cursor_rows_superseded}) · прогонов: ${s.counts.runs}, задач: ${s.counts.tasks}, ролей: ${s.counts.participants} · адреса: ${s.bound.join(", ")} · время ${tzLbl()} · <a href="/api/docs" style="color:#5aa9ff">API</a>`;
  return s;
}

async function loadAll() {
  const p = q();
  const [sum, dC, dU, mod, role, spr, run, ses, lk, runs] = await Promise.all([
    get(`/api/summary?${p}`), get(`/api/by/day?source=claude&${p}`), get(`/api/by/day?source=cursor&${p}`),
    get(`/api/by/model?${p}`), get(`/api/by/role?${p}`), get(`/api/by/sprint?${p}`), get(`/api/by/run?${p}`),
    get(`/api/sessions?limit=60&${p}`), get(`/api/leaks?${p}`), get(`/api/runs`)]);
  kpis(sum); dayCharts(dC, dU);
  table("tblModel", aggCols("модель"), mod); table("tblRole", aggCols("роль"), role);
  table("tblSprint", aggCols("спринт"), spr); table("tblRun", aggCols("прогон (≈)"), run);
  table("tblSessions", sessCols, ses, {click: showSession});
  table("tblLeakCost", sessCols.filter((_, i) => [0, 1, 3, 4, 6, 9].includes(i)), lk.top_cost_sessions, {click: showSession});
  table("tblLeakCtx", sessCols.filter((_, i) => [0, 1, 3, 6, 7, 8, 9].includes(i)), lk.top_ctx_sessions, {click: showSession});
  table("tblRetries", [{t: "прогон", k: "slug", l: 1}, {t: "#", k: "num"}, {t: "задача", k: "title", l: 1}, {t: "статус", k: "status"},
    {t: "кодер", k: "coder_runs", cls: (x) => x.coder_runs >= 3 ? "bad" : ""}, {t: "ревью", k: "review_runs"}, {t: "ревью сейчас", k: "review"}, {t: "gate", k: "gate"}], lk.retries);
  table("tblOpen", [{t: "прогон", k: "slug", l: 1}, {t: "роль", k: "tag", l: 1}, {t: "модель", k: "model"}, {t: `старт, ${tzLbl()}`, f: (x) => tz(x.started)},
    {t: "идёт, мин", k: "age_min", cls: () => "bad"}, {t: "тишина, мин", k: "silent_min"}], lk.open_roles);
  table("tblFailed", [{t: "прогон", k: "slug", l: 1}, {t: "роль", k: "tag", l: 1}, {t: "exit", k: "exit_code"}, {t: "ретраи API", k: "retry_lines"}, {t: "финиш", f: (x) => tz(x.finished)}], lk.failed_roles);
  table("tblAttr", [{t: "модель движка", k: "model", l: 1}, {t: "строк", k: "n"}, {t: "привязано к ролям", k: "attributed"}, {t: "токены", f: (x) => fmtN(x.tot)}], lk.engine_models_attribution);
  table("tblRuns", [{t: "прогон", k: "slug", l: 1}, {t: "название", k: "title", l: 1}, {t: "где", k: "location", l: 1}, {t: "спринт", k: "sprint"},
    {t: "статус", k: "status"}, {t: "задач", f: (x) => `${x.tasks_accepted}/${x.tasks_total}`}, {t: "кодер запусков", k: "coder_runs"},
    {t: "повторов", k: "retries", cls: (x) => x.retries ? "warn" : ""}, {t: "идут роли", k: "running_roles", cls: (x) => x.running_roles ? "warn" : ""},
    {t: "Cursor", f: (x) => `${fmtN(x.cursor_total)} · ${fmtUsd(x.cursor_cost)}` + (x.exact_roles ? ` <span class="ok" title="ролей с usage.json">✓${x.exact_roles}</span>` : "")}, {t: "лид ≈", f: (x) => `${fmtN(x.lead_total)} · ${fmtUsd(x.lead_cost)}`},
    {t: `активность, ${tzLbl()}`, f: (x) => tz(x.last_ts)}], runs, {click: showRun});
}

function preset(kind) {
  const now = new Date(Date.now() + TZ * 60000), iso = (d) => d.toISOString().slice(0, 10);
  if (kind === "all") { $("frm").value = ""; $("to").value = ""; }
  else if (kind === "today") { $("frm").value = iso(now); $("to").value = iso(now); }
  else if (kind === "7") { $("frm").value = iso(new Date(now - 6 * 864e5)); $("to").value = iso(now); }
  else { $("frm").value = iso(now).slice(0, 8) + "01"; $("to").value = iso(now); }
  loadAll().catch(showErr);
}
const showErr = (e) => { $("importState").textContent = "ошибка: " + e.message; };

document.querySelectorAll("[data-preset]").forEach((b) => b.onclick = () => preset(b.dataset.preset));
["frm", "to"].forEach((id) => $(id).onchange = () => loadAll().catch(showErr));
$("btnImport").onclick = async () => {
  await fetch("/api/import", {method: "POST"}); $("importState").textContent = "импорт идёт…";
  const t = setInterval(async () => { const s = await loadStatus(); if (!s.import_running) { clearInterval(t); loadAll().catch(showErr); } }, 2000);
};
(async () => { await loadStatus(); preset("month");
  setInterval(() => loadStatus().catch(() => {}), 30000); setInterval(() => loadAll().catch(() => {}), 300000); })().catch(showErr);
