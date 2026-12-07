// node shot.mjs <base> <outdir> <w> <h> <full:0|1> name=path ...
import puppeteer from 'puppeteer-core'
const [base, out, w, h, full, ...pages] = process.argv.slice(2)
const exe = process.env.CHROME || '/usr/bin/google-chrome'
import { spawn } from 'node:child_process'
const udd = process.env.SHOT_PROFILE
let browser
if (process.env.SHOT_PORT) {
  // Edge on Windows: msedge.exe is a stub that exits; spawn it and connect over the devtools port
  const port = process.env.SHOT_PORT
  spawn(exe, ['--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run', `--user-data-dir=${udd}`, `--remote-debugging-port=${port}`, 'about:blank'], { detached: true, stdio: 'ignore' }).unref()
  for (let i = 0; i < 40 && !browser; i++) {
    await new Promise(r => setTimeout(r, 250))
    try { browser = await puppeteer.connect({ browserURL: `http://127.0.0.1:${port}`, defaultViewport: null }) } catch {}
  }
  if (!browser) throw new Error('edge did not start')
} else {
  browser = await puppeteer.launch({ executablePath: exe, headless: true, userDataDir: udd || undefined, args: ['--no-sandbox', '--disable-gpu', '--hide-scrollbars', '--no-first-run'] })
}
for (const spec of pages) {
  const [name, path, theme] = spec.split('=')
  const page = await browser.newPage()
  const mobile = +w < 600
  await page.setViewport({ width: +w, height: +h, deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, hasTouch: mobile })
  const logs = []
  page.on('console', m => { if (['error', 'warning'].includes(m.type())) logs.push(`${m.type()}: ${m.text()}`) })
  page.on('pageerror', e => logs.push('pageerror: ' + e.message))
  page.on('requestfailed', r => { if (!r.url().includes('/orch/events')) logs.push('reqfail: ' + r.url()) })
  await page.evaluateOnNewDocument(t => { localStorage.setItem('theme', t || 'dark') }, theme || 'dark')
  await page.goto(base + path, { waitUntil: 'domcontentloaded', timeout: 30000 })
  await new Promise(r => setTimeout(r, 3500))
  let clip
  if (full === '1') {
    // the app scrolls inside .n-layout-scroll-container: expand the viewport to its scroll height
    const sh = await page.evaluate(() => Math.max(...[...document.querySelectorAll('.n-layout-scroll-container, .n-scrollbar-container')].map(e => e.scrollHeight), document.body.scrollHeight))
    await page.setViewport({ width: +w, height: Math.min(sh + 10, 6000), deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, hasTouch: mobile })
    await new Promise(r => setTimeout(r, 900))
  }
  await page.screenshot({ path: `${out}/${name}.png`, clip })
  console.log(name, logs.length ? logs.slice(0, 8).join(' | ') : 'ok')
  await page.close()
}
await browser.close()
