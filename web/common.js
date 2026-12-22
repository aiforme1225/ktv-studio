/* 三個頁面共用的小工具（規格書 §7.1）
 *
 * 刻意不引入任何前端框架 —— 這個工具的定位是「雙擊 ktv-studio.bat 就能用」，
 * 加一層 node build 會讓雙機可攜（§9.5）多出一整套要同步的東西。
 */

// 英文模式下讀回畫面上的字（產生 aria-label）要拿中文原文，見 i18n.js srcText
import { srcText, srcAttr } from '/static/i18n.js'

export const $ = (sel, root = document) => root.querySelector(sel)
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)]

/* ★worker 與 wasm 的路徑必須明寫★ JASSUB 預設用 import.meta.url 去猜，
 * 猜錯只會在建立 Worker 時默默失敗 —— 畫面沒有字幕，但也沒有任何錯誤。 */
const V = '/static/vendor/jassub/'
export const JASSUB_URLS = {
  workerUrl:     V + 'jassub-worker.js',
  wasmUrl:       V + 'jassub-worker.wasm',
  modernWasmUrl: V + 'jassub-worker-modern.wasm',
  legacyWasmUrl: V + 'jassub-worker.wasm.js',   // 不支援 WASM 時的 asm.js 後備
}

/* ★給使用者看的階段名稱：代號＋白話★（2026-10-16 impeccable clarify）
   ★S1–S9 代號保留★（使用者要求）—— 跟日誌、規格書、工作日誌對得上，問題回報時也好講。
   後面的名稱改成「動詞＋東西」的白話：原本的「電平回貼」「壓制封裝」「畫面層」一般人看不懂。
   通知（notify.js 的 stageName）會自己去掉代號，只留白話。鍵名（S7_ass…）不變。 */
export const STAGE_LABELS = {
  S1_ingest: 'S1 讀取來源',
  S2_visual: 'S2 準備畫面',
  S3_separate: 'S3 分離人聲',
  S4_loudness: 'S4 調整音量',
  S5_lyrics: 'S5 取得歌詞',
  S6_align: 'S6 逐字對齊',
  S7_ass: 'S7 產生字幕',
  S8_render: 'S8 壓製影片',
  S9_cleanup: 'S9 清理暫存',
}

/* 極速雙音軌（模式一）不會執行的三個階段。
 *
 * ★必須與後端 `app/core/models.py` 的 `FAST_MODE_SKIPPED` 一致★
 *   後端建立 job.json 時就已經把這三個階段寫成 skipped；前端另外留一份，
 *   是為了「還沒有 job.json 的時候」—— 剛按下開始製作、進度列第一次畫出來
 *   的那幾秒 —— 也能正確標示，而不是先顯示成待處理、跑到 S8 才變樣。 */
/* 檔位與模式的中文名 —— 製作頁與佇列頁共用。
 * ★收在這裡的理由★（2026-09-26 使用者回報）佇列頁的「檔位」欄原本直接印
 *   `j.profile`，於是同一列裡「完整」「完成」都是中文，只有檔位是
 *   `balanced`。製作頁自己有一份中文對照、佇列頁沒有 —— 一個東西兩份
 *   實作就是這樣漏的。 */
export const PROFILE_LABEL = { speed: '極速', balanced: '平衡', flagship: '旗艦' }
export const MODE_LABEL = { fast: '極速', full: '完整' }

/** 「另有 N 個資料夾無法讀取」的那一行（製作頁與佇列頁共用）。
 *
 * ★為什麼要提★（2026-09-26 使用者回報）`JobStore.list_all()` 讀不到的
 *   資料夾會直接略過 —— 那個決定是對的（一首壞掉不該弄掛整個清單），
 *   但沒有人告訴使用者：資料夾還在、還佔硬碟，卻從 UI 上整個消失。
 *   依專案一貫的判準，可見的問題比隱形的損失好。
 *
 * 空的時候整列收起來 —— 不留一條永遠在的灰字。
 */
export function renderUnreadable (el, names) {
  if (!el) return
  const n = (names || []).length
  el.classList.toggle('hidden', n === 0)
  if (!n) return
  // 名字直接列出來（多半就一兩個）—— 講得出是哪個資料夾，使用者才知道
  // 要去哪裡看；太多就收尾。
  const shown = names.slice(0, 3).map(esc).join('、')
  el.innerHTML = `⚠ 另有 <b>${n}</b> 個資料夾無法讀取（${shown}${n > 3 ? ' 等' : ''}）`
    + '，可能是中斷的工作，仍佔著硬碟空間（可從「📁 專案工作區」進去確認）。'
}

/* ── 伺服器重開前沒做完的歌（2026-10-11）──────────────────────────────
 *
 * 佇列原本只活在伺服器的記憶體裡，重開就整批消失。現在後端會把沒做完的票
 * 存進 logs/queue.json，重開後**不自動開跑**（重開常常正是想先停下來），
 * 由這條橫幅問使用者要不要接著做。製作頁與批次佇列頁共用。
 *
 * 做完（接著做或不要了）會發出 `queue-restore-done` 事件，頁面自己決定要不要重整。
 */
export async function initRestoreBanner () {
  let q
  try { q = await api('/api/queue') } catch { return }
  const list = q.restorable || []
  if (!list.length || document.querySelector('.restore-banner')) return
  const names = list.map(r => r.song_id || sourceLabel(r.input_ref || ''))
  const shown = names.slice(0, 3).map(esc).join('、') + (names.length > 3 ? ' 等' : '')
  const el = document.createElement('div')
  el.className = 'restore-banner'
  el.setAttribute('role', 'status')
  el.innerHTML = `<span>⏯ 伺服器重開前還有 <b>${list.length}</b> 首沒做完（${shown}）。`
    + '已完成的階段會沿用，從中斷的地方接著做。</span>'
    + '<span class="spacer"></span>'
    + '<button class="btn primary" type="button" data-act="restore">▶ 接著做</button>'
    + '<button class="btn" type="button" data-act="discard" '
    + 'title="只丟掉這份清單，工作區不會刪；之後仍可在工作清單按續跑">不要了</button>'
  el.addEventListener('click', async e => {
    const act = e.target.closest('button')?.dataset.act
    if (!act) return
    el.querySelectorAll('button').forEach(b => { b.disabled = true })
    try {
      if (act === 'restore') {
        const r = await api('/api/queue/restore', { method: 'POST' })
        toast(`已重新排入 ${r.count} 首`, 'ok')
      } else {
        await api('/api/queue/restore', { method: 'DELETE' })
        toast('已略過；工作區都還在，之後可在批次佇列的工作清單續跑', 'ok')
      }
      el.remove()
      document.dispatchEvent(new CustomEvent('queue-restore-done'))
    } catch (err) {
      el.querySelectorAll('button').forEach(b => { b.disabled = false })
      toast(err.message, 'err')
    }
  })
  const header = document.querySelector('header.topbar')
  if (header) header.after(el)
  else document.body.prepend(el)
}

export const FAST_MODE_SKIPPED = new Set(['S5_lyrics', 'S6_align', 'S7_ass'])

/* 階段的補充說明：`short` 直接顯示在名稱後面，`full` 是滑鼠停留時的詳細內容。
 *
 * ★S9 到底刪了什麼，使用者問過★（2026-09-15）「清理」這個名字會讓人擔心
 *   自己要的東西被刪掉 —— 所以短註記同時講「刪什麼」與「留什麼」。
 * ★實際刪哪些依設定而定★ `config.yaml` 的 retention 四個開關預設全開，
 *   那時 S9 只會刪 source.wav 與下載暫存；把 keep_* 關掉就會多刪。
 *   短註記寫的是預設行為，詳細說明裡註明它可以改。 */
export const STAGE_NOTES = {
  /* ★「停在預覽」時 S8 仍然會跑★（2026-09-20 使用者回報）
   *   使用者看到 S8「壓制封裝」打勾，以為它去壓成品了 —— 實際上那個模式
   *   下它只產預覽底片。與 S9「清理」、模式一的 S5–S7 是同一種困惑：
   *   **階段名稱描述的是它平常做的事，而某個模式下它做的是另一件事**。 */
  S8_render: {
    short: '停在預覽時只產預覽底片，不出成品',
    full: '把字幕燒進影片、封裝兩條音軌。\n'
        + '停在預覽時只做預覽底片 —— 打勾不代表成品已壓好，要按「產生成品」。',
  },
  S9_cleanup: {
    short: '刪暫存檔，保留重壓要用的',
    full: '刪除：暫存音檔、下載暫存。\n'
        + '保留：伴奏、人聲、預覽底片、原始來源（之後調整不必重跑 AI）。',
  },
}

/** 模式一跳過的階段，在名稱後面附註原因。
 *  （2026-09-15 使用者回報：看到 S5–S7 打勾，以為這三步真的跑過。） */
export const SKIPPED_NOTE = '（極速模式不執行）'

/** 把字串塞進 HTML 之前先跳脫。歌名、檔名都可能含有 & < > " 。
 *
 * ★放在共用模組★ 原本只有 queue.js 自己有一份，製作頁要用時差點又複製
 *   一次 —— 這種小工具一旦有兩份，補洞就只會補到其中一份。
 * ★2026-10-22 全專案只剩這一份★ settings.js 原本自己抄了一份、editor-lines.js 另有一支 escapeHtml
 *   （多跳脫 '、遇到 null 會丟例外）—— 三份各管各的字元。現在都用這支（含 '，放進單引號屬性也安全）。 */
export const esc = s => String(s ?? '').replace(/[&<>"']/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]))

/** ★製作頁與樣式／時間軸頁共用一份★（2026-10-22 /simplify；原本兩頁各抄一份）
 * 等到 video 至少有 metadata（readyState ≥ 1）。回傳是否成功。
 *
 *  ★一定要有逾時★ 檔案不存在或格式不對時 `loadedmetadata` 永遠不會來，
 *  沒有逾時就會卡在這裡，而且是靜默地卡住。
 */
export function videoMetadataReady (video, timeoutMs = 10000) {
  if (video.readyState >= 1 && video.videoWidth > 0) return Promise.resolve(true)
  return new Promise(resolve => {
    const finish = ok => {
      clearTimeout(timer)
      video.removeEventListener('loadedmetadata', onMeta)
      video.removeEventListener('error', onErr)
      resolve(ok)
    }
    const onMeta = () => finish(true)
    const onErr = () => finish(false)
    const timer = setTimeout(() => finish(false), timeoutMs)
    video.addEventListener('loadedmetadata', onMeta)
    video.addEventListener('error', onErr)
  })
}

/** 毫秒 → 「分:秒」。★全站一支★（2026-10-22 /simplify；原本行清單、打點、模糊框、時間軸各寫一份，
 *  分鐘要不要補零、小數幾位各不相同）。呼叫端照原本的樣子選參數，畫面上的格式不變：
 *    digits：秒的小數位（0＝整秒、無條件捨去，跟播放器一樣；1、2＝四捨五入到那一位）
 *    padMin：分鐘補成兩位（「01:05」）
 *  例：fmtTime(65400)＝"1:05"、fmtTime(65400, {padMin: true})＝"01:05"、fmtTime(65456, {digits: 2})＝"1:05.46" */
export function fmtTime (ms, { digits = 0, padMin = false } = {}) {
  const v = Math.max(0, Number(ms) || 0)
  const per = 10 ** digits                         // 每秒幾格
  const t = digits ? Math.round(v / (1000 / per)) : Math.floor(v / 1000)
  const m = Math.floor(t / (60 * per))
  const sec = (t - m * 60 * per) / per
  const ss = digits ? sec.toFixed(digits).padStart(3 + digits, '0') : String(sec).padStart(2, '0')
  return `${padMin ? String(m).padStart(2, '0') : m}:${ss}`
}

/** 呼叫後端。失敗時把伺服器給的訊息原樣帶出來，不要吞成「請求失敗」。 */
export async function api (path, { method = 'GET', body, raw = false } = {}) {
  const opts = { method, headers: {} }
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(body)
  }
  const r = await fetch(path, opts)
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const j = await r.json()
      if (j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* 非 JSON 的錯誤回應就沿用狀態碼 */ }
    throw new Error(msg)
  }
  return raw ? r.text() : r.json()
}

/** 分段選擇器：把一組 button[data-v] 變成單選。 */
export function segment (sel, onChange) {
  const root = $(sel)
  if (!root) return
  root.addEventListener('click', e => {
    const b = e.target.closest('button[data-v]')
    if (!b) return
    $$('button[data-v]', root).forEach(x =>
      x.setAttribute('aria-pressed', String(x === b)))
    onChange(b.dataset.v)
  })
}

/** 把來源（本機路徑或線上網址）變成畫面上好讀的一行。
 *
 * ★網址不能用路徑分隔符去切★ 分享網址帶追蹤參數，`split` 之後會留下
 *   `iE0l8Tx62DE?si=ZDTOb68tCdbYPQRO` —— `?si=` 是 YouTube 的分享追蹤碼，
 *   對使用者沒有意義，還會讓那一列爆長。只保留真正定位得到影片的參數。
 *   本機檔案維持原本行為：只顯示檔名。
 */
export function sourceLabel (ref) {
  if (!ref) return ''
  if (!/^https?:\/\//i.test(ref)) return ref.split(/[\\/]/).pop()
  try {
    const u = new URL(ref)
    // v＝YouTube 影片 id、p＝Bilibili 分P、t＝起播秒數，其餘（si、pp、
    // feature、utm_* …）都是來源追蹤，丟掉不影響使用者辨識是哪一首
    const KEEP = new Set(['v', 'p', 't'])
    const kept = [...u.searchParams].filter(([k]) => KEEP.has(k))
    return u.host.replace(/^www\./, '')
      + u.pathname.replace(/\/$/, '')
      + (kept.length ? '?' + kept.map(([k, v]) => `${k}=${v}`).join('&') : '')
  } catch { return ref }          // 不是合法網址就原樣顯示，不要吞掉
}

/** 把 ISO 時間印成「09-06 10:32」。認不出來就回空字串，不要吐 Invalid Date。
 *  製作頁的工作區清單與批次佇列頁的工作日誌共用（2026-10-11 從 index.js 搬來）。 */
export function fmtWhen (iso) {
  if (!iso) return ''
  const t = new Date(iso)
  if (isNaN(t)) return ''
  const p = n => String(n).padStart(2, '0')
  return `${p(t.getMonth() + 1)}-${p(t.getDate())} ${p(t.getHours())}:${p(t.getMinutes())}`
}

/* ── 一首歌「現在在哪一步」（2026-10-12）──────────────────────────────
 * 值由後端算（app/core/jobstore.py 的 phase_of，/api/jobs 每一列的 `phase`、
 * 做完那張票的 `phase`）；★這裡只管怎麼顯示★ 批次佇列頁的狀態欄、製作頁工作區
 * 清單的標籤、完成通知都讀這一份，換頁看到的字一樣。
 *   word  畫面上的狀態字    cls  配色（app.css 的 .pill.<cls>）
 *   next  下一步該做什麼（tooltip 與通知用） */
export const PHASES = {
  failed:       { word: '失敗',       cls: 'failed',  next: '看日誌找原因，修好後按「續跑」' },
  awaiting_tap: { word: '待打點',     cls: 'partial', next: '到字幕時間軸頁打點，打完按「完成打點」' },
  preview:      { word: '預覽好了',   cls: 'preview', next: '確認樣式與字幕時間軸，沒問題就按「產生成品」' },
  stale:        { word: '成品要更新', cls: 'partial', next: '做完成品後又改過樣式、歌詞或背景，按「重壓」更新成品' },
  done:         { word: '成品完成',   cls: 'done',    next: '' },
  partial:      { word: '未完成',     cls: 'partial', next: '做到一半中斷了，按「續跑」接著做（做完的階段不重跑）' },
  new:          { word: '尚未開始',   cls: 'partial', next: '' },
}

/** 秒數 → 人看得懂的長度。 */
export function fmtDuration (s) {
  if (!s || s < 0) return '—'
  if (s < 60) return `${Math.round(s)} 秒`
  const m = Math.floor(s / 60)
  const r = Math.round(s % 60)
  return r ? `${m} 分 ${r} 秒` : `${m} 分`
}

/** 環境檢查的清單（2026-10-17，onboard 方案 B；資料：/api/system/checks）。
 *  ★符號＋文字，不只靠顏色★ ✓ 好了／✗ 要先處理／! 可以之後再說／– 用得到才需要。 */
const ENV_ICON = { ok: '✓', bad: '✗', warn: '!', info: '–' }
const ENV_WORD = { ok: '好了', bad: '要先處理', warn: '可以之後再說', info: '用得到才需要' }
export function renderEnvList (ul, items) {
  // action：這一項旁邊的「下載／安裝」按鈕（2026-10-17，使用者：不要另一個安裝.bat，在設定頁處理）。
  //   按了之後的進度畫在 .env-log（設定頁 settings.js 的 runEnvAction）
  ul.innerHTML = items.map(i => `<li class="${i.level}" data-env="${esc(i.id)}">`
    + `<span class="ic" aria-hidden="true">${ENV_ICON[i.level] ?? ''}</span>`
    + `<span><span class="sr-only">${ENV_WORD[i.level] ?? ''}：</span><b>${esc(i.title)}</b>`
    + `${i.detail ? ` —— ${esc(i.detail)}` : ''}</span>`
    + (i.action ? `<span class="env-act"><button type="button" class="btn tiny${i.level === 'bad' ? ' primary' : ''}"`
        + ` data-env-act="${esc(i.action.id)}">${esc(i.action.label)}</button>`
        + `${i.action.note ? `<span class="hint">${esc(i.action.note)}</span>` : ''}</span>` : '')
    + (i.fix ? `<span class="how">${esc(i.fix)}${i.link ? ` <a href="${i.link}">前往 ↓</a>` : ''}</span>` : '')
    + '<pre class="env-log hidden" aria-live="polite"></pre>'
    + '</li>').join('')
}

/** 製作頁：有「擋住製作」的項目才出一行提示，連到設定頁（onboard 方案 B）。
 *  ★沒有擋住製作的就什麼都不顯示★ 可以之後再說的不在製作頁吵。查不到（伺服器舊版）也不顯示。 */
export async function initEnvLine (el) {
  if (!el) return
  try {
    const r = await api('/api/system/checks')
    const bad = r.items.filter(i => i.level === 'bad')
    if (!bad.length) return
    el.innerHTML = `<b>✗ ${esc(bad.map(i => i.title).join('、'))}</b>`
      + `<span>${esc(bad[0].detail)}</span>`
      + '<a class="btn tiny" href="/settings.html#envCheck">到設定頁看怎麼補 →</a>'
    el.classList.remove('hidden')
  } catch { /* 查不到就不打擾 */ }
}

/** 後端警告字串 → HTML（2026-10-17 再評估：`**模型自己沒把握**` 星號原樣顯示在畫面上）。
 *  後端用 `**…**` 標重點（runner.py 的 store.warn）。★先跳脫再轉粗體★ 警告裡可能帶歌名或路徑。 */
export function fmtWarning (w) {
  // ★畫面上一律寫中文，原句（含 **）另外放在 data-i18n-md★（2026-10-29 中英切換）
  //   字典的句型連 ** 一起比對，轉成粗體標籤之後就對不上了，所以 i18n.js 拿這份原句查字典、自己換成英文＋粗體。
  //   不在這裡當下翻：那樣換語言時已經畫好的警告不會跟著換（使用者回報要點別首歌才會變）。
  //   舊歌存著的警告也是同一條路（web/i18n/en-backend-core.js）
  const src = esc(humanizeWarning(w))
  return `<span data-i18n-md="${src}">${src.replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')}</span>`
}

/** 舊工作區存著的警告 → 現行白話文案（2026-10-17 再評估 P1）。
 *
 *  警告是做那首歌的當下寫進 job.json 的。後端文案改白話之後，只有新做的歌受惠 ——
 *  而使用者最常回頭看的正是做過的歌（實際掃過：16 首還是「歌詞無行級時間戳，S6…LRC」、
 *  11 首還寫著已經改名的「時間軸微調頁」）。★只在顯示時換★ 不改 job.json（不動使用者的資料）。
 *  新的舊字串出現時加進這張表就好；test_ui_harden.py 鎖住這幾條。 */
const OLD_WARNINGS = [
  [/^歌詞無行級時間戳，S6 將採整首對齊，逐字準確度會低於有 LRC 的情況$/,
    '找到的歌詞沒有每一句的時間，只能整首一起對齊，逐字時間會比較不準（有時間標記的歌詞檔會準一些）'],
  [/^語音辨識未取得行級時間戳，S6 將採整首對齊，逐字準確度會較低$/,
    'AI 聽寫沒有拿到每一句的時間，只能整首一起對齊，逐字時間會比較不準'],
  [/時間軸微調頁/g, '字幕時間軸頁'],
  [/歌詞沒有行級時間戳\*\*（純文字只能整首對齊）—— 換成 \.lrc 會差很多/g,
    '歌詞沒有每一句的時間**（純文字只能整首一起對齊）—— 換成有時間標記的歌詞檔（.lrc）會差很多'],
  [/歌詞沒有行級錨點可以把行釘回正確位置/g, '歌詞沒有每一句的時間可以把句子釘回正確位置'],
]
export function humanizeWarning (w) {
  let s = String(w ?? '')
  for (const [re, to] of OLD_WARNINGS) s = s.replace(re, to)
  return s
}

/** Toast 通知（§7.1）。 */
export function toast (msg, kind = '') {
  const box = $('#toasts')
  if (!box) return
  const el = document.createElement('div')
  el.className = `toast ${kind}`
  // 錯誤要馬上唸、打斷其他播報；其他照容器的 polite（2026-10-17 harden）
  if (kind === 'err') el.setAttribute('role', 'alert')
  el.textContent = msg
  box.appendChild(el)
  // 警告與錯誤都要留久一點 —— 它們通常需要使用者看完才知道要做什麼
  setTimeout(() => leaveToast(el), (kind === 'err' || kind === 'warn') ? 8000 : 4000)
}

/** Toast 退場（2026-10-17，impeccable animate B5）：先淡出，再把它佔的高度收掉，
 *  上面的 Toast 平順往下補位（不是瞬間跳一格）。
 *  ★一定會移除★ 動畫事件可能不觸發（分頁在背景、減少動態效果），所以另設保險計時器。 */
function leaveToast (el) {
  if (!el.isConnected) return
  let gone = false
  const remove = () => { if (!gone) { gone = true; el.remove() } }
  el.classList.add('out')
  el.addEventListener('animationend', () => {
    // 收高度：Toast 之間有 8px 的 gap，收到負的 margin 才不會留一條縫
    if (!el.animate || prefersReducedMotion()) return remove()
    const h = el.offsetHeight
    // ★曲線讀 app.css 的 --ease-out★（2026-10-18，emil-design-eng 審查：原本這裡另寫了一份 cubic-bezier）
    //   140ms＝「關閉」的時長，跟對話框關閉（.dlg:not([open])）同一個值
    const easing = getComputedStyle(document.documentElement).getPropertyValue('--ease-out').trim() || 'ease-out'
    el.animate([{ height: `${h}px`, marginTop: '0px' }, { height: '0px', marginTop: '-8px', paddingTop: '0px', paddingBottom: '0px' }],
      { duration: 140, easing }).onfinish = remove
  }, { once: true })
  setTimeout(remove, 800)
}

/** 系統是否設定「減少動態效果」。 */
export function prefersReducedMotion () {
  return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
}

/** 用程式整段換掉輸入框的內容，★但保留 Ctrl＋Z 復原★（2026-10-18，Vercel 介面準則審查）。
 *
 *  直接寫 `el.value = …` 會清掉瀏覽器的復原紀錄 —— 🧹 清完標點才發現清錯，按 Ctrl＋Z 救不回來
 *  （headless 實測）。改成「全選後用 insertText 貼上」，瀏覽器把它當成一次編輯，Ctrl＋Z 一次就回到原文。
 *  ★會觸發 input 事件★（跟使用者自己打字一樣），oninput 的處理會照常跑。
 *  execCommand 不能用時（極舊的瀏覽器）退回直接設 value，並手動送一個 input 事件。
 *  @returns {boolean} 有沒有保住復原紀錄 */
export function replaceTextUndoable (el, text) {
  if (!el || el.value === text) return true
  el.focus()
  let ok = false
  // ★一定要確定焦點真的在它身上★ insertText 是打進「目前有焦點的元素」—— 框已經被重畫換掉
  //   （不在畫面上）時 focus() 不會成功，硬打會把歌詞貼進別的輸入框
  if (el.isConnected && document.activeElement === el) {
    el.select()
    try { ok = document.execCommand('insertText', false, text) } catch { ok = false }
  }
  if (!ok || el.value !== text) {
    el.value = text
    el.dispatchEvent(new Event('input', { bubbles: true }))
    return false
  }
  el.setSelectionRange(0, 0)                // 游標放回開頭，不要停在一大段反白
  el.scrollTop = 0
  return true
}

/** 完成動作輕閃（2026-10-17，impeccable animate A2）：被改到的那個元素閃一圈綠光（.did）。
 *  用在「按了之後畫面只有細微變化」的動作：標為看過、🧹 清符號。
 *  連按兩次也要再閃 —— 先拿掉 class、強制重排，再加回去。 */
export function flashDone (el) {
  if (!el) return
  el.classList.remove('did')
  void el.offsetWidth
  el.classList.add('did')
  el.addEventListener('animationend', () => el.classList.remove('did'), { once: true })
}

/** 狀態徽章「換狀態」的動畫（2026-10-17，impeccable animate B6／B7）。
 *
 *  徽章是每次更新時整張表／整份清單重畫出來的，CSS transition 不會觸發。所以這裡記住
 *  每一首「上一次的狀態」，★真的變了★才回傳要加的 class 與 style：
 *    · 換成 preview（預覽好了）或 done（成品完成）→ ' chg lamp'（亮燈，焦點時刻）
 *    · 其他改變 → ' chg'（底色淡淡浮出）
 *  ★重畫不會讓動畫從頭再播★ 回傳負的 animation-delay（＝已經播了多久），重畫後接著播；
 *  過了動畫時間就什麼都不加。
 *  ★頁面剛打開不亮★ 第一次看到某一首、以及看到後 1.5 秒內的改變都不算 —— 頁面載入時
 *  資料分兩次到（工作區清單、佇列），狀態會「變」一下，那不是真的有歌做完。
 *
 *  @param {Map} memo   每頁自己的一份（佇列頁、製作頁各一個），key＝歌的 id
 *  @param {string} id  這一首的 id
 *  @param {string} st  目前狀態（佇列的 statusOf／製作頁的 phase；製作中傳 'running'）
 *  @returns {{cls: string, style: string}}  cls 以空白開頭，可直接接在 class 後面 */
const LAMP_STATES = new Set(['preview', 'done'])
// 動畫多長 ★直接讀 app.css 的 --dur-base／--dur-lamp★（同一個值只能有一個來源）；讀不到才用預設
let CHIP_MS = null
function chipMs () {
  if (CHIP_MS) return CHIP_MS
  const cs = getComputedStyle(document.documentElement)
  const ms = (name, dflt) => {
    const v = cs.getPropertyValue(name).trim()
    const n = parseFloat(v)
    return Number.isFinite(n) ? (v.endsWith('ms') ? n : n * 1000) : dflt
  }
  CHIP_MS = { chg: ms('--dur-base', 220), lamp: ms('--dur-lamp', 900) }
  return CHIP_MS
}
export function chipMotion (memo, id, st) {
  const now = performance.now()
  const rec = memo.get(id)
  if (!rec) { memo.set(id, { st, at: -Infinity, seen: now }); return { cls: '', style: '' } }
  if (rec.st !== st) {
    rec.st = st
    rec.at = now - rec.seen < 1500 ? -Infinity : now
  }
  const lamp = LAMP_STATES.has(st)
  const age = now - rec.at
  if (age >= (lamp ? chipMs().lamp : chipMs().chg)) return { cls: '', style: '' }
  return { cls: lamp ? ' chg lamp' : ' chg', style: ` style="animation-delay:-${Math.round(age)}ms"` }
}

// ── 預覽的音軌同步（三頁共用）────────────────────────────────────────
// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 預覽是「無聲影片 ＋ 獨立音軌」，聽得到的那條不可以用硬跳對時 ★★ ║
// ║                                  （2026-09-24 使用者回報「斷斷續續」）║
// ║                                                                      ║
// ║ 設定 currentTime 會讓解碼器重新定位，輸出必然不連續 —— 每跳一次，    ║
// ║ 聲音就斷一下。製作頁 2026-09-21 為了「氣泡雜訊」改成用播放速度追，   ║
// ║ 但樣式設定頁與時間軸頁（editor.js）自己另有一份「偏差 > 0.1 秒就硬跳」║
// ║ 的舊寫法，沒有跟著改 —— 本專案反覆出現的「兩份實作各自演化」。       ║
// ║                                                                      ║
// ║ ★為什麼一般喇叭聽不出來、藍牙耳機就會斷★ 音軌的 currentTime 回報的是  ║
// ║   「此刻聽到的位置」（已扣掉輸出延遲）。有線裝置延遲約 40ms，偏差停在 ║
// ║   50ms 上下、碰不到門檻；藍牙動輒 150–300ms，偏差永遠超過 0.1 秒 ——  ║
// ║   硬跳完它還是慢那麼多，於是**每過冷卻時間就再跳一次**。模擬 200ms   ║
// ║   延遲實測：舊寫法 30 秒內硬跳 19 次（每 1.6 秒一次），用速度追是 0 次，║
// ║   4 秒內從落後 151ms 追到 16ms 後穩定。                              ║
// ║                                                                      ║
// ║ 所以規則是：                                                          ║
// ║   · 小偏差用播放速度追（±5%，聽不出來、不會斷音）——而且這樣追到的   ║
// ║     是「聽到的聲音」對上畫面，等於自動補償了輸出延遲                 ║
// ║   · 差太多（影片緩衝卡了一下）才硬跳，跳完冷卻 3 秒                  ║
// ║   · ★硬跳完回頭看一眼★ 0.7 秒後偏差還是那麼大 ⇒ 那是裝置延遲造成的  ║
// ║     結構性偏差，硬跳沒有用 —— 之後只用速度追，直到下一次 seek／切軌。 ║
// ║     只靠冷卻不夠：模擬 500ms 延遲時，冷卻期間 5% 只追得回 150ms，    ║
// ║     冷卻一過又跳，24 秒跳了 7 次                                     ║
// ║   · 靜音的那條也照同一套規則追（見 nudgeTrack 的說明）                ║
// ╚══════════════════════════════════════════════════════════════════════╝
export const TRACK_SYNC = Object.freeze({
  DEADBAND_S: 0.02,          // 20ms 以內不動 —— 兩個元素的 currentTime 本來就有這麼多量測雜訊
  RATE_MAX_ADJ: 0.05,        // 播放速度最多 ±5%：人耳聽不出來，又追得夠快（100ms 約 2 秒）
  HARD_S: 0.35,              // 超過才硬跳：用 5% 去追要 7 秒以上，不如直接對齊
  HARD_COOLDOWN_MS: 3000,    // 硬跳後的冷卻：擋住短時間內的連續硬跳
  VERIFY_AFTER_MS: 700,      // 硬跳後多久回頭檢查（★從音軌「真的開始播」算起★，見下方 2026-10-12）
  SETTLE_S: 0.06,            // 跳轉／按播放之後，音軌一起播就對一次的門檻（見下方 2026-10-12）
})

// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 跳轉之後，音軌「還在定位／緩衝」不可以拿來判斷 ★★（2026-10-12）   ║
// ║                          使用者回報「頻繁切換時間軸，常常影音不同步」 ║
// ║                                                                      ║
// ║ 跳轉之後音軌要重新下載、解碼，起播比影片慢 0.3–0.6 秒。舊規則：       ║
// ║   · 落後 > 0.35 秒 → 硬跳；硬跳本身又是一次定位，0.7 秒後回頭看時    ║
// ║     音軌多半還在緩衝、看起來還是落後 → 判定「硬跳沒用」（當成藍牙那種 ║
// ║     結構性延遲）→ 之後只用 ±5% 追，落後 0.5 秒要追 10 秒以上          ║
// ║   · 落後 < 0.35 秒 → 從不硬跳，只用 5% 追，0.3 秒要 6–7 秒            ║
// ║ 量測（scripts/measure_preview_seek_sync.py，請求延遲 250ms 模擬硬碟忙）：║
// ║   暫停→連跳→再播，一條音軌最大偏差 572ms、10 秒後還差 180ms。         ║
// ║ 改成：                                                                ║
// ║   · 音軌正在定位、緩衝不夠、或停著 → 這一次不判斷（等它好）           ║
// ║   · 跳轉／切軌／按播放之後（resetTrackSync），音軌一真的開始播就看一次 ║
// ║     偏差，超過 60ms 立刻對齊 —— 這時那一段已經在緩衝裡，對齊很快      ║
// ║   · 「硬跳有沒有用」改成從音軌真的開始播算起 0.7 秒才看                ║
// ║ 平常播放（沒有跳轉）的規則完全不變：藍牙耳機那種結構性延遲照舊只用   ║
// ║ 速度追（test_preview_audio_sync.py 的模擬一項都沒變）。               ║
// ╚══════════════════════════════════════════════════════════════════════╝

// 每個音軌元素的同步狀態：上次硬跳的時刻、何時回頭檢查、硬跳是否已證明無效
const syncState = new WeakMap()

/** seek／切軌／按播放之後呼叫：清掉這條音軌的同步狀態，重新開始判斷。
 *  （換了位置或換了音軌，「硬跳沒用」的結論不一定還成立。）
 *  ★並且排一次「一起播就對齊」★（settlePending，見上方 2026-10-12 的方框）。 */
export function resetTrackSync (a) { syncState.set(a, newSyncState({ settlePending: true })) }

function newSyncState (extra = {}) {
  return { lastHard: -Infinity, verifyAt: null, hardUseless: false, lastClock: null,
           readySince: null, settlePending: false, ...extra }
}

/** 音軌現在能不能拿來判斷偏差：正在定位、緩衝不夠起播、或根本停著，都不行。
 *  （測試用的假元素沒有這些屬性 —— undefined 一律當成「可以」。） */
function trackBusy (a, clock) {
  return Boolean(a.seeking || clock.seeking || (a.readyState !== undefined && a.readyState < 3)
                 || (a.paused && clock.paused === false))
}

/** 設定播放速度，★值沒變就不要動★ —— 每次 timeupdate 都重設一次，
 *  會讓瀏覽器的變速（保持音高的時間伸縮）一再重新起算。 */
function setRate (a, r) {
  if (Math.abs(a.playbackRate - r) > 1e-3) a.playbackRate = r
}

/** 播放中每次主時鐘 timeupdate 呼叫一次：把一條音軌對到主時鐘。
 *
 * 回傳偏差（秒；正＝音軌跑在前面），給畫面上的「音畫偏差」顯示用。
 *
 * ★靜音的那條也要傳進來★（2026-09-24 實測後改）
 *   原本的想法是「聽不見就不必校正」。但實測 200ms 延遲時，靜音那條一直
 *   沒被追、切過去的那一刻就得硬跳 —— 原始音軌讀的是整支 source.mkv，
 *   重新起播又慢，結果切軌後落後 500ms、要 10 秒才追回來。
 *   用速度追沒有成本也聽不到，兩條一直保持對齊，切軌時就不必再跳。
 *   舊版（製作頁）是對靜音那條「偏差 > 80ms 就硬跳、不冷卻」，在高延遲
 *   裝置上等於每秒硬跳好幾次 —— 現在它跟聽得到的那條走同一套冷卻與
 *   「硬跳無效就停」的規則，不會再連續硬跳。
 *
 * `now` 只給測試用（模擬時間不能用真的時鐘）。
 */
export function nudgeTrack (a, clock, now = performance.now()) {
  const drift = a.currentTime - clock.currentTime
  let st = syncState.get(a)
  if (!st) {
    st = newSyncState()
    syncState.set(a, st)
  }
  // ★音軌還在定位／緩衝 → 這次不判斷★（2026-10-12）這時它回報的位置不代表聽到的聲音，
  //   拿來硬跳只會再觸發一次定位、拿來判定「硬跳沒用」更是誤判
  if (trackBusy(a, clock)) {
    st.readySince = null
    st.lastClock = clock.currentTime
    return drift
  }
  if (st.readySince === null) st.readySince = now
  // ★影片時間沒在走就什麼都不做★ 影片卡住（緩衝）時聲音照走，偏差一路變大；
  //   這時硬跳只是對著一個凍結的時間點跳，影片一恢復又差回去。等它恢復、
  //   時鐘重新前進的第一次再處理，一次就對回來。
  //   （瀏覽器在卡住時通常也不會發 timeupdate，這裡是保險。）
  const clockMoved = st.lastClock === null || clock.currentTime !== st.lastClock
  st.lastClock = clock.currentTime
  if (!clockMoved) return drift
  // ★跳轉／按播放之後，音軌一真的開始播就對一次★（2026-10-12）起播慢造成的落後
  //   （0.3–0.6 秒）用 5% 追要好幾秒；這時那一段已經在緩衝裡，對齊一下就好。
  //   只做一次，之後交給下面的平常規則（冷卻與「硬跳無效就停」照常保護）
  if (st.settlePending) {
    st.settlePending = false
    if (Math.abs(drift) > TRACK_SYNC.SETTLE_S) {
      st.lastHard = now
      st.verifyAt = now + TRACK_SYNC.VERIFY_AFTER_MS
      st.readySince = null            // 對齊又是一次定位：重新等它起播
      a.currentTime = clock.currentTime
      setRate(a, clock.playbackRate)
      return drift
    }
  }
  // 硬跳之後回頭看：音軌還是落後那麼多 ⇒ 偏差是結構性的，再跳也一樣。
  // ★只看「落後」（drift < 0）★ 輸出延遲、音軌重新起播的延遲，都只會讓音軌
  //   落後；再跳一次只是重演一遍。反過來「音軌跑在前面」是影片卡住（緩衝）
  //   而聲音照走 —— 回頭看的那一刻影片可能還卡著，偏差還在變大，不能據此
  //   判定硬跳沒用（模擬：這樣誤判之後只能用 5% 慢慢追，花 8 秒才對回來）。
  //   那種情況冷卻過後允許再跳。
  // ★從音軌真的開始播算起★ 才回頭看（2026-10-12）—— 硬跳後它要重新定位、起播，
  //   剛起播那一下一定還落後；舊版在那時下結論，把「還在緩衝」誤判成結構性延遲
  if (st.verifyAt !== null && now >= st.verifyAt
      && now - st.readySince >= TRACK_SYNC.VERIFY_AFTER_MS) {
    st.verifyAt = null
    if (drift < -TRACK_SYNC.HARD_S) st.hardUseless = true
  }
  if (!st.hardUseless && Math.abs(drift) > TRACK_SYNC.HARD_S
      && now - st.lastHard > TRACK_SYNC.HARD_COOLDOWN_MS) {
    st.lastHard = now
    st.verifyAt = now + TRACK_SYNC.VERIFY_AFTER_MS
    st.readySince = null
    a.currentTime = clock.currentTime
    setRate(a, clock.playbackRate)
  } else if (Math.abs(drift) > TRACK_SYNC.DEADBAND_S) {
    // drift > 0 ＝ 音軌跑在前面 ⇒ 放慢一點，讓主時鐘追上來
    const adj = Math.max(-TRACK_SYNC.RATE_MAX_ADJ, Math.min(TRACK_SYNC.RATE_MAX_ADJ, drift))
    setRate(a, clock.playbackRate * (1 - adj))
  } else {
    setRate(a, clock.playbackRate)
  }
  return drift
}

/** 亮／暗主題：跟隨系統，可手動切換並記憶（§7.1）。 */
export function initTheme () {
  const KEY = 'ktv-theme'
  // ★換了主題要通知畫布★（2026-10-17 harden）CSS 會自己換色，但時間軸是 canvas，
  //   顏色在重畫時才讀 —— 不通知的話，暗色頁面上會掛著一條亮色時間軸，等到捲動才更新。
  //   手動切換、跟隨系統時系統換了，都發 'themechange'（掛在 window 上，誰要聽誰聽）
  const apply = v => {
    if (v) document.documentElement.dataset.theme = v
    else delete document.documentElement.dataset.theme
    dispatchEvent(new Event('themechange'))
  }
  // ★<meta name="theme-color"> 跟著主題★（2026-10-18，Vercel 介面準則審查）手機網址列、
  //   裝成 App 的視窗標題列用它上色。★顏色讀 app.css 的 --bg★（同一個值只能有一個來源），
  //   所以不寫在各頁 HTML 裡、由這裡建一個並在每次換主題時更新
  addEventListener('themechange', () => {
    const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()
    if (!bg) return
    let m = document.querySelector('meta[name="theme-color"]')
    if (!m) {
      m = document.createElement('meta')
      m.name = 'theme-color'
      document.head.appendChild(m)
    }
    m.content = bg
  })
  apply(localStorage.getItem(KEY))
  matchMedia?.('(prefers-color-scheme: dark)').addEventListener?.('change', () => {
    if (!localStorage.getItem(KEY)) dispatchEvent(new Event('themechange'))
  })
  const btn = $('#themeToggle')
  if (!btn) return
  const say = v => v === 'light' ? '目前：亮色' : v === 'dark' ? '目前：暗色' : '目前：跟隨系統'
  // 名稱帶著目前狀態（原本只改 title，螢幕閱讀器一直唸載入時的那一個）
  btn.setAttribute('aria-label', `切換亮／暗主題（${say(localStorage.getItem(KEY) || '')}）`)
  btn.onclick = () => {
    const cur = localStorage.getItem(KEY)
    // 三態循環：跟隨系統 → 亮 → 暗 → 跟隨系統
    const next = cur === 'light' ? 'dark' : cur === 'dark' ? '' : 'light'
    next ? localStorage.setItem(KEY, next) : localStorage.removeItem(KEY)
    // ★整頁淡入淡出換主題★（2026-10-17，impeccable animate C8）不然每個元素各自瞬間換色，
    //   整頁閃一下。用 View Transitions：瀏覽器不支援、或系統設了「減少動態效果」就直接換。
    //   ★連點時前一個轉場會被中止★ 它的 promise 會 reject（AbortError），不接住會在主控台報錯
    if (document.startViewTransition && !prefersReducedMotion()) {
      const vt = document.startViewTransition(() => apply(next))
      vt.ready.catch(() => {}); vt.finished.catch(() => {})
    } else apply(next)
    btn.title = say(next)
    btn.setAttribute('aria-label', `切換亮／暗主題（${say(next)}）`)
  }
}

/** 只有圖示的按鈕（🗑 ⏱ ◀ ◐ …）補上無障礙名稱（2026-10-16 impeccable audit）。
 *
 * ★名稱的來源就是 title，不另外寫一份★ 每顆按鈕的說明本來就寫在 title 上
 * （同一個值只能有一個來源）；但 title 常是一整句，螢幕閱讀器把它當名稱讀出來
 * 又長又拖。所以取 title 的第一個子句當 aria-label：「刪除這首的工作區（會先列出…）」
 * → 「刪除這首的工作區」，完整說明仍留在 title。
 *
 * ★只處理「看不到任何文字」的按鈕★ 有中文或英數字的按鈕，畫面上的字就是名稱，
 * 不碰；已經有 aria-label 的也不碰。
 *
 * ★沒有標籤的欄位也一起補★（2026-10-16 harden）樣式設定頁的數字框、滑桿、色碼框很多是
 * 「一個欄位標題配兩個控制項」（滑桿＋數字框），只有其中一個被 <label> 包住，另一個螢幕閱讀器
 * 只會唸「滑桿」「編輯文字」。取所在 .field 的標題文字（第一個 <span>）當名稱；
 * 已有 label／aria-label／aria-labelledby／title 的不碰。
 *
 * ★要看著 DOM 變動★ 批次佇列、工作區清單、對話框裡的按鈕都是 JS 動態產生的，
 * 只在載入時掃一次會漏掉大半。MutationObserver 只在有新節點時掃新增的那一段；
 * 也看 title 的變動 —— 🎬 這類按鈕的 title 是載入資料後才補上的。
 */
export function initIconLabels (root = document.body) {
  const HAS_TEXT = /[\p{Script=Han}A-Za-z0-9]/u
  const label = el => {
    if (el.hasAttribute('aria-label') || HAS_TEXT.test(el.textContent)) return
    const t = (el.dataset.titleBase ?? srcAttr(el, 'title') ?? '').trim()
    const name = t.split(/[（(：:，,；;]/)[0].trim()
    if (name) el.setAttribute('aria-label', name)
  }
  const FIELD = 'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), select, textarea'
  const labelField = el => {
    if (el.hasAttribute('aria-label') || el.hasAttribute('aria-labelledby') || el.getAttribute('title')) return
    // 色票被 <label> 命名成「字色」也要往下補組名（未唱／已唱各有一個「字色」）；其他有 label 的不動
    if (el.labels?.length && !el.closest('.color-group .cpick')) return
    // ★標題裡的 <output>（目前數值）、<small>（附註）不算名稱★ 只取 span 自己的文字
    const capEl = el.closest('.field, label, .cfield')?.querySelector(':scope > span:not(.cpick)')
    let cap = ''
    if (capEl) {
      cap = srcText(capEl, e => e.matches('output, small')).trim()
    }
    let name = (cap || el.getAttribute('placeholder')?.trim() || '')
    name = name.split(/[（(]/)[0].trim() || name
    // ★色票＋色碼並排（.cpick）要分得出是哪一個★（2026-10-18，Vercel 介面準則審查）
    //   原本兩個都叫「字色」；「未唱」「已唱」兩組又各有一個「字色」，報讀時分不出來。
    //   名稱前面加組名（.color-group 的標題），色碼框再加「色碼」
    if (name && el.closest('.cpick')) {
      const group = srcText(el.closest('.color-group')?.querySelector(':scope > b')).trim()
      if (group) name = `${group.split(/[（(]/)[0].trim()}的${name}`
      if (el.type === 'text') name += '（色碼）'
    }
    if (name) el.setAttribute('aria-label', name)
  }
  const scan = node => {
    if (node.nodeType !== 1) return
    if (node.matches('button, a.btn, [role="button"]')) label(node)
    node.querySelectorAll('button, a.btn, [role="button"]').forEach(label)
    if (node.matches(FIELD)) labelField(node)
    node.querySelectorAll(FIELD).forEach(labelField)
  }
  scan(root)
  new MutationObserver(recs => {
    for (const r of recs) {
      if (r.type === 'attributes') scan(r.target)
      else r.addedNodes.forEach(scan)
    }
  }).observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ['title'] })
}

/* ── 主題色票（製作頁與樣式設定頁共用）──────────────────────────────
 *
 * ★描邊色一定要畫出來★（2026-09-17 使用者回報兩頁長得不一樣）
 *   有些主題的識別度全在那圈邊上 ——「經典 KTV」是藍紫字**白框**、
 *   「傳統卡拉OK」是白字**藍邊** —— 只塗底色與字色的話，卡片上看起來
 *   跟別的主題沒兩樣。樣式設定頁原本就是這樣，所以同一個主題在兩頁
 *   長得不同。
 */
/* ★只有「背景色」可以寫死★（2026-09-26 使用者回報霓虹風色票與預覽不同色）
 *
 * 舊版連字色與描邊都寫在這張表裡，於是主題在 themes.py 改了顏色、
 * 色票卻停在舊值 —— 實測 `neon` 的色票是螢光綠 `#39ff14`，而主題的
 * 已唱色早就是青色 `#00E5FF`，**那個綠色在主題定義裡根本不存在**。
 * 使用者選主題時看的就是色票，等於拿一個不存在的顏色在招攬。
 *
 * 背景色不一樣 —— 它不對應主題的任何欄位（是「想像中的影片畫面」，
 * 拿描邊色當底會太暗或太搶），沒有來源可取，寫死才是對的。
 * ★通則：寫死的只該是「沒有來源可以取」的東西★
 */
const THEME_SWATCH_BG = {
  classic_ktv:  '#0b0f1a',
  classic:      '#0f1729',
  karaoke_blue: '#0a1420',
  minimal:      '#1b1b1b',
  neon:         '#12002b',
}

/* ★刻意畫「未唱」而不是「已唱」的主題★
 * 「傳統卡拉OK（白字藍邊）」的名字講的就是它未唱時的樣子，色票畫成
 * 已唱的亮藍字會跟自己的名字對不起來。這是設計選擇、不是漏改，所以
 * 明確登記在這裡（`scripts/test_theme_swatch.py` 只放行這份名單）。 */
const THEME_SWATCH_UNSUNG = new Set(['karaoke_blue'])

/** 主題色票的 inline style。顏色一律取自主題本身，只有背景可以覆寫。 */
export function themeSwatch (t) {
  const c = t.colors || {}
  const bg = THEME_SWATCH_BG[t.id] ?? c.outline ?? '#333'
  const unsung = THEME_SWATCH_UNSUNG.has(t.id)
  const fg = (unsung ? c.unsung : c.sung) ?? '#fff'
  // ★描邊要看 `outline` 的粗細，不是看有沒有 outline 色★
  //   「現代簡約」的 outline 是 0（完全不描邊），但 colors.outline 仍是
  //   黑色 —— 只看顏色的話會在色票上畫出一圈影片裡根本沒有的黑邊。
  //   掃過之後描邊會換色的主題（classic_ktv 的白框）要畫換色後那一圈。
  const stroke = (t.outline ?? 0) > 0
    ? (unsung ? c.outline : (c.outline_sung || c.outline))
    : null
  return `background:${bg};color:${fg}`
    + (stroke && stroke !== bg
        ? `;-webkit-text-stroke:1.5px ${stroke};paint-order:stroke fill`
        : '')
}

/* ── 預覽舞台的全螢幕（三頁共用，2026-09-18 使用者要求）──────────────────
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 全螢幕的目標一定是 `.stage`，不可以是 `<video>` ★★                 ║
 * ║                                    （2026-09-18 使用者回報）         ║
 * ║                                                                      ║
 * ║ 症狀：在製作頁按原生播放器的全螢幕鈕，**歌詞整個不見了**。            ║
 * ║                                                                      ║
 * ║ 真因是 DOM 結構 —— 字幕不是畫在 video 裡，而是 JASSUB 疊上去的        ║
 * ║ 一張 canvas，兩者是**兄弟節點**：                                     ║
 * ║                                                                      ║
 * ║     .stage > video                                                   ║
 * ║     .stage > div.JASSUB > canvas                                     ║
 * ║                                                                      ║
 * ║ `video.requestFullscreen()` 只把 video 這個元素放大到全螢幕，canvas   ║
 * ║ 不在那棵子樹裡，於是被留在原本的頁面上（看不見）。而 video 是         ║
 * ║ replaced element，**塞不進任何子節點** —— 這條路沒有別的解法，        ║
 * ║ 全螢幕的對象只能是包住兩者的容器。                                    ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */

/** 這個瀏覽器目前全螢幕中的元素（Safari 用 webkit 前綴）。 */
function fsElement () {
  return document.fullscreenElement ?? document.webkitFullscreenElement ?? null
}

function requestFs (el) {
  return (el.requestFullscreen ?? el.webkitRequestFullscreen)?.call(el)
}

function exitFs () {
  return (document.exitFullscreen ?? document.webkitExitFullscreen)?.call(document)
}

/** 把預覽舞台接上全螢幕：自訂的全螢幕鈕 ＋ 全螢幕時才出現的音軌切換列。
 *
 * 三個頁面的預覽區結構相同（`#stage` ＋ `#trkInst`／`#trkOrig`），所以
 * 這段邏輯放在共用檔，各頁 init 時呼叫一次即可。
 *
 * ★音軌鈕不自己管狀態★ 它只是轉呼叫頁面原本那兩顆的 click —— 雙音軌的
 *   切換規則（只切 muted、切軌要對齊時鐘…）各頁已經寫好了，複製一份
 *   遲早漂移。狀態則反向從原按鈕的 aria-pressed 同步過來。
 */
/* ── 背景樣式的縮圖卡（2026-10-04，製作頁與樣式設定頁共用）─────────────────
 *
 * ★兩頁同一份★ 名單由 /api/backgrounds 給（app/core/bg_styles.py 是唯一來源）。
 * 卡片是 button[data-v]，放進呼叫端的分段選擇容器 —— 製作頁靠 segment() 的
 * 事件委派收點擊，樣式設定頁自己掛 onclick。
 */
export function buildBgCards (styles, grids, scenery = null) {
  // ★世界風景照自成一組★（2026-10-11）：給了 grids.scenery 就放那裡，沒給就跟其他動態款式排在一起。
  //   scenery 是 /api/backgrounds 的 {地區: {have, total}}，卡片上標「N 張」或「尚未下載」——
  //   另一台電腦還沒跑 fetch_scenery.py 時，選了會退回內建背景，先讓人看得到。
  const groupOf = st => (st.scenery && grids.scenery) ? 'scenery' : st.kind
  for (const [kind, el] of Object.entries(grids)) {
    if (!el) continue
    el.innerHTML = ''
    for (const st of styles.filter(x => groupOf(x) === kind)) {
      const b = document.createElement('button')
      b.type = 'button'
      b.className = 'bg-card'
      b.dataset.v = st.id
      b.setAttribute('aria-pressed', 'false')
      b.title = st.desc + (st.extra_s ? `（4 分鐘的歌壓製約多 ${st.extra_s} 秒）` : '')
      const sc = st.scenery && scenery ? scenery[st.scenery] : null
      const scTag = !sc ? ''
        : sc.have > 0 ? `<span class="bg-tag bg-count">${sc.have} 張</span>`
          : '<span class="bg-tag bg-count warn">尚未下載</span>'
      if (sc && sc.have === 0) {
        b.title += '\n照片還沒下載（選了會先用內建背景）：uv run python scripts/fetch_scenery.py'
      }
      b.innerHTML = '<img alt="" loading="lazy" decoding="async">'
        + (st.cover_base ? '<span class="bg-tag">取自封面</span>' : '') + scTag
        + `<span class="bg-name">${esc(st.label)}</span>`
      // ★滑過去就播動態預覽★ 動態樣式光看縮圖分不出來（呼吸明顯／輕、背景推移
      //   的靜態畫面幾乎一樣），差別就在「怎麼動」。短片走成品同一套畫法。
      b.addEventListener('mouseenter', () => playBgClip(b))
      b.addEventListener('mouseleave', () => stopBgClip(b))
      el.appendChild(b)
    }
  }
}

function playBgClip (card) {
  if (card.querySelector('.bg-clip')) return
  const root = card.closest('.bg-picker')
  const v = document.createElement('video')
  v.className = 'bg-clip'
  v.muted = true; v.loop = true; v.playsInline = true
  const colors = root?.dataset.colors ? root.dataset.colors.split(',') : null
  v.src = bgMediaUrl(card.dataset.v, 'clip', (root?.dataset.cover ?? '1') === '1',
                     root?.dataset.ver ?? 1, colors)
  card.querySelector('img')?.after(v)
  v.play().catch(() => {})          // 被瀏覽器擋自動播放也沒關係，縮圖還在
}

function stopBgClip (card) { card.querySelector('.bg-clip')?.remove() }

/** 背景縮圖／預覽的網址（封面開關、配色都帶進去 —— 兩者都會改變畫面）。 */
export function bgMediaUrl (id, kind, cover, version, colors) {
  const c = colors?.length ? `&colors=${colors.map(x => x.replace('#', '')).join(',')}` : ''
  return `/api/backgrounds/${encodeURIComponent(id)}/${kind}?cover=${cover ? 1 : 0}${c}&v=${version}`
}

/** 縮圖跟著「顯示專輯封面」與「背景配色」換。 */
export function refreshBgThumbs (root, cover, version, colors = null) {
  if (!root) return
  // 滑過去播的預覽短片也要跟著（playBgClip 讀這幾個值）
  root.dataset.cover = cover ? 1 : 0
  root.dataset.ver = version
  root.dataset.colors = colors?.length ? colors.join(',') : ''
  for (const img of $$('.bg-card img', root)) {
    const id = img.closest('.bg-card').dataset.v
    const src = bgMediaUrl(id, 'thumb', cover, version, colors)
    if (img.getAttribute('src') !== src) img.src = src
  }
}

/* ── 背景配色（2026-10-04 使用者要求「這些背景都是紅紫色系，請提供調色盤」）──────
 *
 * 製作頁與樣式設定頁共用。選項：自動（null）／預設配色組（名單由 /api/backgrounds
 * 給，只在 bg_styles.PALETTES 定義一次）／自訂（2–3 個顏色選擇器）。
 * 回傳一個小控制器：set(colors) 由外部帶入（換歌、帶入設定）、get() 取目前的值。
 * ★外部帶入不觸發 onChange★ 只有使用者親手改才算（製作頁靠它記「動過」）。
 */
export function initPalettePicker (root, palettes, onChange) {
  if (!root) return null
  const grad = cs => `linear-gradient(90deg, ${cs.join(', ')})`
  root.innerHTML =
    '<div class="pal-chips">'
    + '<button type="button" class="pal-chip" data-pal="auto" title="取自封面的背景用封面本身的顏色，其他用內建配色">'
    + '<span class="pal-swatch pal-auto"></span><span>自動</span></button>'
    + palettes.map(p => `<button type="button" class="pal-chip" data-pal="${esc(p.id)}" title="${esc(p.label)}">`
      + `<span class="pal-swatch" style="background:${grad(p.colors)}"></span><span>${esc(p.label)}</span></button>`).join('')
    + '<button type="button" class="pal-chip" data-pal="custom" title="自己挑漸層的顏色">'
    + '<span class="pal-swatch pal-custom-sw"></span><span>自訂</span></button>'
    + '</div>'
    + '<div class="pal-custom hidden">'
    + '<label>色 1 <input type="color" data-i="0" value="#3b2a8f"></label>'
    + '<label>色 2 <input type="color" data-i="1" value="#2f7fd0"></label>'
    + '<label class="pal-c3">色 3 <input type="color" data-i="2" value="#b03a8c"></label>'
    + '<label class="pal-three"><input type="checkbox" checked> 用三個顏色</label>'
    + '<span class="pal-preview"></span>'
    + '</div>'
  const inputs = $$('input[type=color]', root)
  const three = $('.pal-three input', root)
  const panel = $('.pal-custom', root)
  let current = null     // null ＝ 自動；否則 ["#rrggbb", …]
  let mode = 'auto'      // auto／預設組 id／custom
  const customColors = () => inputs.slice(0, three.checked ? 3 : 2).map(i => i.value.toLowerCase())
  const fillInputs = cs => {
    cs.forEach((c, i) => { if (inputs[i]) inputs[i].value = c })
    three.checked = cs.length >= 3
  }
  const render = () => {
    for (const b of $$('.pal-chip', root)) b.setAttribute('aria-pressed', String(b.dataset.pal === mode))
    panel.classList.toggle('hidden', mode !== 'custom')
    $('.pal-c3', root).classList.toggle('pal-off', !three.checked)
    $('.pal-preview', root).style.background = grad(customColors())
  }
  const emit = () => { render(); onChange?.(current) }
  root.addEventListener('click', e => {
    const b = e.target.closest('.pal-chip')
    if (!b) return
    mode = b.dataset.pal
    if (mode === 'auto') current = null
    else if (mode === 'custom') current = customColors()
    else {
      current = [...palettes.find(p => p.id === mode).colors]
      fillInputs(current)              // 之後按「自訂」就是以這組為起點微調
    }
    emit()
  })
  // ★拖顏色選擇器時會一直觸發 input★ 每一下都通知外面，製作頁就會一次要 13 張新縮圖、
  //   拖一秒就是幾百張（2026-10-04 使用者看到破圖的起因之一）。漸層預覽條照常即時跟著，
  //   通知外面等手停下來 350ms 再送。
  let customTimer = null
  const onCustom = () => {
    render()
    if (mode !== 'custom') return
    clearTimeout(customTimer)
    customTimer = setTimeout(() => { current = customColors(); emit() }, 350)
  }
  for (const i of inputs) i.addEventListener('input', onCustom)
  three.addEventListener('change', onCustom)
  const ctl = {
    get: () => current,
    set (colors) {
      current = colors?.length ? [...colors] : null
      if (!current) mode = 'auto'
      else {
        const hit = palettes.find(p => p.colors.join() === current.join())
        mode = hit ? hit.id : 'custom'
        fillInputs(current)
      }
      render()
    },
  }
  render()
  return ctl
}

/** 配色底下那一行說明。 */
export function paletteHint (colors) {
  return colors?.length
    ? '每款背景都用這組顏色（封面本身不變）'
    : '自動：取自封面的背景用封面的顏色，其他用內建配色'
}

/** 「顯示專輯封面」底下那一行：依目前選的樣式講清楚會發生什麼。
 *  ★不勾＝畫面上完全沒有封面的東西★（2026-10-04 使用者定案）取自封面的背景
 *  一律改用內建預設背景，見 app/core/backgrounds.plan。 */
export function bgCoverHint (style, showCover) {
  if (!style) return '自訂圖片或影片不會疊封面'
  // 世界風景照（2026-10-11）：封面卡照開關疊，★背景配色不套★（照片維持原色，使用者定案）
  if (style.scenery) {
    return (showCover ? '照片上疊一張正方形封面' : '只有風景照，不疊封面')
      + '；背景配色不套用（照片維持原色）'
  }
  if (!showCover) {
    return style.cover_base
      ? '不會出現任何封面的圖案：這款原本取自封面的背景改用內建預設背景'
      : '不會出現任何封面的圖案'
  }
  const where = style.id === 'vinyl' ? '封面印在唱片中間的標籤上' : '畫面中間疊一張正方形封面'
  return style.cover_base ? `${where}，背景也取自封面` : where
}

export function setupStageFullscreen () {
  const stage = $('#stage')
  if (!stage || stage.dataset.fsReady) return
  stage.dataset.fsReady = '1'

  // ★記住這一頁原本有沒有原生控制列★
  //   製作頁的 <video> 帶 controls；樣式設定頁與時間軸頁沒有，它們用的是
  //   舞台下方那排自訂按鈕（播放／±5s／上下一行／速度）。那排按鈕在頁面上，
  //   **不會跟著 .stage 進全螢幕** —— 於是那兩頁一進全螢幕就完全沒有東西
  //   可以控制播放（2026-09-18 使用者回報）。
  //   進全螢幕時一律補上 controls，離開時再還原成這一頁本來的樣子。
  const video = stage.querySelector('video')
  const hadControls = video?.hasAttribute('controls') ?? false

  // ── 全螢幕時浮在畫面「右上角」的控制列 ────────────────────────────
  // ★不可以放畫面下緣★（2026-09-18 使用者回報）
  //   第一版放 bottom:0，結果左下的音軌鈕與右下的離開鈕**正好壓在原生
  //   播放器的進度條上**，變成拖不到時間軸。下緣同時還有 KTV 歌詞
  //   （經典 KTV 的下行貼著底部），是整個畫面最擠的一條帶。
  //   右上角那一帶只有原片的台標浮水印，不擋歌詞也不擋進度條。
  const bar = document.createElement('div')
  bar.className = 'fs-bar'
  bar.innerHTML =
    '<button type="button" class="btn" data-fs-trk="inst">純伴奏</button>'
    + '<button type="button" class="btn" data-fs-trk="orig">原始音軌</button>'
    + '<button type="button" class="btn" data-fs-exit title="離開全螢幕">✕ 離開全螢幕</button>'
  stage.appendChild(bar)

  // ── 右下角的全螢幕觸發鈕（非全螢幕時 hover 才浮現）──────────────────
  const toggle = document.createElement('button')
  toggle.type = 'button'
  toggle.className = 'fs-toggle'
  toggle.title = '全螢幕預覽'
  toggle.setAttribute('aria-label', '全螢幕預覽')
  toggle.textContent = '⛶'
  stage.appendChild(toggle)

  const srcBtn = kind => $(kind === 'inst' ? '#trkInst' : '#trkOrig')

  toggle.onclick = () => (fsElement() ? exitFs() : requestFs(stage))
  bar.querySelector('[data-fs-exit]').onclick = () => exitFs()
  for (const b of bar.querySelectorAll('[data-fs-trk]')) {
    b.onclick = () => srcBtn(b.dataset.fsTrk)?.click()
  }

  /** 讓浮層的兩顆鈕跟著頁面原本那兩顆的狀態走（含 disabled）。 */
  const syncTrack = () => {
    for (const b of bar.querySelectorAll('[data-fs-trk]')) {
      const src = srcBtn(b.dataset.fsTrk)
      if (!src) continue
      b.setAttribute('aria-pressed', src.getAttribute('aria-pressed') ?? 'false')
      b.disabled = src.disabled
    }
  }
  syncTrack()

  // 原按鈕的 aria-pressed／disabled 是各頁自己在改的，用 observer 跟著走，
  // 才不必去猜它們什麼時候會變（切軌、換歌、清空預覽都會變）。
  for (const kind of ['inst', 'orig']) {
    const src = srcBtn(kind)
    if (src) {
      new MutationObserver(syncTrack)
        .observe(src, { attributes: true, attributeFilter: ['aria-pressed', 'disabled'] })
    }
  }

  const onFsChange = () => {
    const el = fsElement()

    // ★保險：萬一是 video 自己進了全螢幕，換成讓 stage 進★
    //   製作頁的 <video> 帶原生 controls，它的全螢幕鈕已用 CSS 藏掉，
    //   但那是 shadow DOM 的偽元素、不保證每個版本都吃 —— 真的漏過來時
    //   在這裡接住，使用者頂多看到一閃，不會落到「字幕不見」。
    if (el && el.tagName === 'VIDEO' && stage.contains(el)) {
      Promise.resolve(exitFs()).then(() => requestFs(stage)).catch(() => {})
      return
    }

    const isFs = el === stage
    stage.classList.toggle('is-fs', isFs)

    // ★全螢幕時一定要有原生控制列★ 進度條、播放鈕、播放速度都在那裡，
    //   而各頁自訂的那排按鈕留在頁面上、進不了全螢幕。離開時還原成
    //   這一頁本來的狀態（製作頁本來就有，另外兩頁本來沒有）。
    if (video) video.toggleAttribute('controls', isFs || hadControls)

    // ★JASSUB 不會自己跟上尺寸變化★（2026-09-07 實測，見各頁的 kick()）
    //   `.stage` 全螢幕時視窗尺寸沒變，瀏覽器不會送 resize，字幕畫布會
    //   停在原本的小尺寸上。三頁都已經監聽 window 的 resize 來重算，
    //   所以補送一個就好 —— 不必把 jassub 實例傳進這個共用函式。
    setTimeout(() => dispatchEvent(new Event('resize')), 60)
  }
  document.addEventListener('fullscreenchange', onFsChange)
  document.addEventListener('webkitfullscreenchange', onFsChange)
}
