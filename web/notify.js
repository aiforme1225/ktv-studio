/* 製作進度與完成通知（2026-10-12，規格書 §7.1）
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 為什麼要有這支 ★★                                                ║
 * ║                                                                      ║
 * ║ 一首歌要做好幾分鐘，使用者通常會切去做別的事。改版前分頁標題不會變、  ║
 * ║ 做完也沒有任何提示 —— 只能自己切回來看，常常早就做完了還在等。        ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 *
 * 五個頁面都掛（各頁入口呼叫 initJobWatch()）。連 /ws/queue：
 *   · 有票在跑：分頁標題前面加「(壓制封裝 42%)」，切到別的分頁也看得到進度
 *     ★百分比是「目前這個階段」的★（票的 percent），不是整首 —— 只印數字的話
 *     字幕產生 100% 接著壓制從 0% 開始，看起來像倒退（2026-10-12 實測），所以連階段名一起印
 *   · 做完：這個分頁在前景 → 頁內 toast；不在前景 → 桌面通知（使用者允許過才有）
 *           ＋分頁標題標「✓ 歌名 預覽好了」，切回來就清掉
 *   · 提示音（設定頁可關）
 *   · 通知的內容依「做完時這首歌在哪一步」（票的 phase，見 jobstore.phase_of）：
 *     預覽好了／成品完成／可以打點了／失敗，點通知直接開到下一步那一頁
 *
 * ★開了好幾個分頁只通知一次★ 每一頁都連著同一個佇列，各自通知的話一首歌會響
 *   五次。用 localStorage 記「這張票通知過了」，先搶到的那頁負責桌面通知與聲音。
 *
 * ★設定只存在這台瀏覽器★（localStorage）—— 通知權限本來就是瀏覽器各自的，
 *   放進伺服器的 prefs.yaml 反而會讓另一個瀏覽器以為已經允許了。
 */
import { toast, PHASES, STAGE_LABELS } from '/static/common.js'
import { t as tr } from '/static/i18n.js'

const PREF_KEY = 'ktv-notify'
const SEEN_PREFIX = 'ktv-notified:'
const DEFAULTS = { desktop: true, sound: true }

/** 這台瀏覽器的通知偏好 {desktop, sound}。讀不到（隱私模式等）就用內建值。 */
export function notifyPrefs () {
  try {
    return { ...DEFAULTS, ...JSON.parse(localStorage.getItem(PREF_KEY) || '{}') }
  } catch { return { ...DEFAULTS } }
}

export function setNotifyPrefs (p) {
  try { localStorage.setItem(PREF_KEY, JSON.stringify({ ...notifyPrefs(), ...p })) } catch { /* 存不了就算了 */ }
}

/** 瀏覽器目前的通知權限：granted／denied／default／unsupported。 */
export function permissionState () {
  return 'Notification' in window ? Notification.permission : 'unsupported'
}

/** 要求桌面通知權限。★必須在使用者按下按鈕的當下呼叫★（瀏覽器規定），
 *  所以由「開始製作」與設定頁的「允許桌面通知」呼叫，不在載入時自動跳。 */
export async function askPermission () {
  if (!('Notification' in window)) return 'unsupported'
  if (Notification.permission !== 'default') return Notification.permission
  try { return await Notification.requestPermission() } catch { return Notification.permission }
}

/** 製作頁按「開始製作」時順手問一次（只在還沒問過、而且使用者沒關掉通知時）。 */
export function askPermissionOnStart () {
  if (notifyPrefs().desktop && permissionState() === 'default') askPermission()
}

/** song_id（「周杰倫_夜曲」）→ 給人看的名字（「周杰倫 夜曲」）。重複序號「_2」去掉。 */
function songName (t) {
  const id = t?.song_id || ''
  return id ? id.replace(/_\d+$/, '').replace(/_/g, ' ') : '這首歌'
}

/** 做完的票 → 通知內容 {title, body, url, kind}；不必通知的（取消）回 null。 */
export function messageOf (t) {
  const name = `〈${songName(t)}〉`
  const sid = encodeURIComponent(t?.song_id || '')
  if (t?.status === 'failed') {
    return { title: `${name}製作失敗`, body: (t.error || '').slice(0, 120) || '到批次佇列頁看日誌',
             url: '/queue.html', kind: 'err' }
  }
  if (t?.status !== 'done') return null
  switch (t.phase) {
    case 'preview':
      return { title: `${name}預覽好了`, body: PHASES.preview.next,
               url: `/editor.html?song=${sid}`, kind: 'ok' }
    case 'awaiting_tap':
      return { title: `${name}可以開始打點了`, body: PHASES.awaiting_tap.next,
               url: `/timeline.html?song=${sid}&mode=tap`, kind: 'ok' }
    default:
      return { title: `${name}成品完成`, body: '到製作頁或批次佇列頁開啟成品資料夾',
               url: '/queue.html', kind: 'ok' }
  }
}

/** 搶「這張票由我通知」：先搶到的分頁回 true。localStorage 不能用時每頁自己通知。 */
function claim (ticketId) {
  try {
    const k = SEEN_PREFIX + ticketId
    if (localStorage.getItem(k)) return false
    localStorage.setItem(k, String(Date.now()))
    // 順手清掉一天以前的紀錄，免得一直累積
    for (let i = localStorage.length - 1; i >= 0; i--) {
      const key = localStorage.key(i)
      if (key?.startsWith(SEEN_PREFIX) && Date.now() - Number(localStorage.getItem(key)) > 864e5) {
        localStorage.removeItem(key)
      }
    }
    return true
  } catch { return true }
}

/** 兩聲短促的提示音（WebAudio 合成，不必另外放音檔）。分頁從沒被點過時瀏覽器
 *  不讓出聲（自動播放限制），那就安靜 —— 桌面通知本身也會有系統音。 */
let audioCtx = null
export function chime () {
  try {
    audioCtx ??= new (window.AudioContext || window.webkitAudioContext)()
    audioCtx.resume?.()
    const now = audioCtx.currentTime
    for (const [i, f] of [[0, 880], [1, 1318.5]]) {
      const o = audioCtx.createOscillator()
      const g = audioCtx.createGain()
      o.type = 'sine'
      o.frequency.value = f
      const t0 = now + i * 0.16
      g.gain.setValueAtTime(0.0001, t0)
      g.gain.exponentialRampToValueAtTime(0.18, t0 + 0.02)
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.32)
      o.connect(g).connect(audioCtx.destination)
      o.start(t0)
      o.stop(t0 + 0.35)
    }
  } catch { /* 沒有聲音也不影響通知 */ }
}

const W = { base: '', running: null, unseen: null, ws: null, retry: 1000 }

function inFront () { return document.visibilityState === 'visible' && document.hasFocus() }

/** 階段代號 → 短名稱（「S8_render」→「壓制封裝」）。認不得就不印階段。 */
function stageName (stage) {
  return String(STAGE_LABELS[stage] ?? '').replace(/^S\d+\s*/, '')
}

/** 分頁標題：製作中「(壓制封裝 42%) 原標題」；背景做完「✓〈歌名〉預覽好了 — 原標題」。 */
function renderTitle () {
  if (W.running) {
    const st = tr(stageName(W.running.stage))      // 英文模式：階段名稱也要英文（分頁標題 DOM 翻不到組起來的字）
    document.title = `(${st ? st + ' ' : ''}${Math.round(W.running.percent || 0)}%) ${W.base}`
  } else if (W.unseen) document.title = `✓${W.unseen} — ${W.base}`
  else document.title = W.base
}

function onFinished (t) {
  if (W.running?.ticket_id === t.ticket_id) W.running = null
  const m = messageOf(t)
  if (!m) { renderTitle(); return }
  if (inFront()) {
    toast(`${m.title}${m.body ? '：' + m.body : ''}`, m.kind)
  } else {
    W.unseen = m.title
  }
  renderTitle()
  if (!claim(t.ticket_id)) return              // 別的分頁已經通知過了
  const p = notifyPrefs()
  if (p.sound) chime()
  if (p.desktop && !inFront() && permissionState() === 'granted') {
    try {
      // tag 相同的通知會互相取代：同一張票不會疊兩則
      const n = new Notification(m.title, { body: m.body, tag: `ktv-${t.ticket_id}` })
      n.onclick = () => { window.focus(); location.href = m.url; n.close() }
    } catch { /* 有些環境（例如沒有通知中心）會丟錯 —— 頁內 toast 已經有了 */ }
  }
}

function onMessage (m) {
  if (m.type === 'snapshot') {
    const r = (m.tickets || []).find(t => t.status === 'running')
    W.running = r ? { ticket_id: r.ticket_id, percent: r.percent, stage: r.stage } : null
  } else if (m.type === 'started' && m.ticket) {
    W.running = { ticket_id: m.ticket.ticket_id, percent: 0, stage: m.ticket.stage }
  } else if (m.type === 'stage_progress') {
    W.running = { ticket_id: m.ticket_id, percent: m.percent, stage: m.stage }
  } else if (m.type === 'finished' && m.ticket) {
    onFinished(m.ticket)
    return
  }
  renderTitle()
}

function connect () {
  let ws
  try { ws = new WebSocket(`ws://${location.host}/ws/queue`) } catch { return }
  W.ws = ws
  ws.onopen = () => { W.retry = 1000 }
  ws.onmessage = ev => { try { onMessage(JSON.parse(ev.data)) } catch { /* 看不懂的訊息略過 */ } }
  ws.onclose = () => {
    // 伺服器重開時會斷：慢慢退讓重連（最多 30 秒一次），標題先拿掉進度免得停在舊數字
    W.running = null
    renderTitle()
    setTimeout(connect, W.retry)
    W.retry = Math.min(W.retry * 2, 30000)
  }
}

/** 各頁入口呼叫一次。 */
export function initJobWatch () {
  if (W.ws) return
  W.base = document.title
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') { W.unseen = null; renderTitle() }
  })
  window.addEventListener('focus', () => { W.unseen = null; renderTitle() })
  connect()
}
