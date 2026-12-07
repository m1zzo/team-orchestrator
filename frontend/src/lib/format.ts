// Russian number/time formatting. All times are shown in Europe/Samara (label from /api/whoami).
export const TZ = 'Europe/Samara'
export const TZ_LABEL = 'Самара'

const nf0 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 })
const nf1 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 })
const nf2 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2, minimumFractionDigits: 2 })

export function fmtInt(n: number | null | undefined): string {
  return n == null || Number.isNaN(n) ? '—' : nf0.format(n)
}

/** 1 234 · 12,3 тыс · 4,5 млн · 1,23 млрд */
export function fmtTok(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return '—'
  const a = Math.abs(n)
  if (a >= 1e9) return `${new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 }).format(n / 1e9)} млрд`
  if (a >= 1e6) return `${nf1.format(n / 1e6)} млн`
  if (a >= 1e4) return `${nf1.format(n / 1e3)} тыс`
  return nf0.format(n)
}

export function fmtUsd(n: number | null | undefined, digits = 2): string {
  if (n == null || Number.isNaN(n)) return '—'
  if (digits === 2 && Math.abs(n) > 0 && Math.abs(n) < 0.01) return '<$0,01'
  const f = digits === 2 ? nf2 : new Intl.NumberFormat('ru-RU', { maximumFractionDigits: digits, minimumFractionDigits: digits })
  return (n < 0 ? '−$' : '$') + f.format(Math.abs(n))
}

export function fmtPct(x: number | null | undefined, digits = 1): string {
  if (x == null || Number.isNaN(x)) return '—'
  return `${new Intl.NumberFormat('ru-RU', { maximumFractionDigits: digits }).format(x * 100)}%`
}

/** Backend times: "YYYY-MM-DD HH:MM:SS" in UTC (DB) or ISO with Z/offset. */
export function parseTs(s: string | null | undefined): Date | null {
  if (!s) return null
  let t = s.trim()
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?$/.test(t)) t = t.replace(' ', 'T') + 'Z'
  const d = new Date(t)
  return Number.isNaN(d.getTime()) ? null : d
}

const dtf = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
const dtfY = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' })
const tf = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, hour: '2-digit', minute: '2-digit', second: '2-digit' })

export function fmtTime(s: string | null | undefined, withYear = false): string {
  const d = parseTs(s)
  if (!d) return '—'
  const sameYear = d.getUTCFullYear() === new Date().getUTCFullYear()
  return (withYear || !sameYear ? dtfY : dtf).format(d).replace(',', '')
}

export function fmtClock(s: string | null | undefined): string {
  const d = parseTs(s)
  return d ? tf.format(d) : '—'
}

export function fmtAgo(s: string | null | undefined): string {
  const d = parseTs(s)
  if (!d) return '—'
  const m = Math.round((Date.now() - d.getTime()) / 60000)
  if (m < 1) return 'только что'
  if (m < 60) return `${m} мин назад`
  const h = Math.round(m / 60)
  if (h < 48) return `${h} ч назад`
  return `${Math.round(h / 24)} дн назад`
}

export function fmtMinutes(m: number | null | undefined): string {
  if (m == null) return '—'
  if (m < 60) return `${m} мин`
  if (m < 60 * 48) return `${Math.round(m / 6) / 10} ч`.replace('.', ',')
  return `${Math.round(m / 1440)} дн`
}

/** Calendar date (YYYY-MM-DD) in Samara, shifted by `days`. */
export function samaraDate(days = 0, base = new Date()): string {
  const d = new Date(base.getTime() + days * 86400000)
  const p = new Intl.DateTimeFormat('en-CA', { timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit' }).format(d)
  return p
}

export function monthStart(): string {
  return samaraDate(0).slice(0, 8) + '01'
}

export function fmtDay(key: string): string {
  const [, m, d] = key.split('-')
  return d && m ? `${d}.${m}` : key
}

export function shortId(s: string | null | undefined, n = 8): string {
  return s ? s.slice(0, n) : '—'
}

export function shortPath(p: string | null | undefined, keep = 2): string {
  if (!p) return '—'
  const parts = p.split(/[\\/]/).filter(Boolean)
  return parts.length <= keep ? p : '…\\' + parts.slice(-keep).join('\\')
}
