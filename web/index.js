/* 頁面一：製作頁的行為（規格書 §7.2）
 *
 * 原生 ES 模組，不需建置步驟。狀態集中在 `S`，每次變更後呼叫 render()。
 */
import JASSUB from '/static/vendor/jassub/jassub.es.js'
import {
  $, $$, api, toast, initTheme, initIconLabels, segment, JASSUB_URLS, STAGE_LABELS, fmtDuration,
  sourceLabel, FAST_MODE_SKIPPED, SKIPPED_NOTE, STAGE_NOTES, esc, themeSwatch,
  PROFILE_LABEL, renderUnreadable, initRestoreBanner, fmtWhen, PHASES, chipMotion, flashDone, replaceTextUndoable, initEnvLine, fmtWarning, prefersReducedMotion,
  setupStageFullscreen, nudgeTrack, resetTrackSync,
  buildBgCards, refreshBgThumbs as refreshBgThumbImgs, bgCoverHint,
  initPalettePicker, paletteHint, bgMediaUrl, videoMetadataReady,
} from '/static/common.js'
// 預覽播放速度的彈出面板（2026-10-08，三頁共用）
import { mountRateControl } from '/static/ratectl.js'
import { t as tr, srcText } from '/static/i18n.js'
// 初次使用導覽（2026-10-23）：第一次打開這頁時亮出各區塊在做什麼
import { maybeAutoTour } from '/static/tour.js'
// 刪除工作區的確認對話框（2026-10-15 抽出，批次佇列頁共用）
import { askDeleteJobs, fmtMB } from '/static/delete-dialog.js'
// 製作進度寫在分頁標題、做完跳通知（2026-10-12，五頁共用）
import { initJobWatch, askPermissionOnStart } from '/static/notify.js'

// ── 狀態 ──────────────────────────────────────────────────────────────
const S = {
  // 線上影片要下載影片（video）還是只要音樂（audio）。2026-10-08，預設影片
  downloadKind: 'video',
  picked: [],            // [{path, name, lyrics}]
  cwd: '',
  mode: 'full',
  profile: 'balanced',
  lyricsSource: 'auto',
  // ★預設主題由後端給★ `/api/themes` 的 `default`（見 themes.DEFAULT_THEME）——
  //   前端寫死的話，改預設時這裡會被漏掉，而且要等做完一首歌才發現。
  theme: null,
  // ★背景樣式也由後端給★（2026-10-04，/api/backgrounds）—— 名單與預設都在
  //   app/core/bg_styles.py，這裡只是載入前的暫時值
  background: 'breathe',
  bgStyles: [],          // [{id, label, kind, cover_base, desc, extra_s}]
  bgDefault: 'breathe',
  bgVersion: 1,          // 縮圖網址的版本（畫法改版時讓瀏覽器重抓）
  bgColors: null,        // 背景配色：null ＝ 自動，否則 ["#rrggbb", …]（2–3 個）
  palCtl: null,          // 配色選擇器的控制器（initPalettePicker）
  hardsub: 'keep',       // 原片燒死的字幕怎麼處理：keep／band／full
  device: 'auto',
  keepBacking: 'off',     // 伴奏要不要留和聲：'off'（預設，與改版前相同）／'on'
  backingModelMissing: false,  // 主唱／和聲分離模型還沒下載（loadModels 填）
  lyricsFile: null,      // 手動指定的歌詞檔（單首用）
  fonts: null,
  ticket: null,          // 目前顯示在進度區的那一張票
  pendingDelete: null,   // 刪除對話框正在問的那幾首（陣列）
  chosen: new Set(),     // 工作區清單裡被勾選的 song_id
  showAllJobs: false,    // 工作區清單是否展開到全部（預設只列最近幾個）
  tickets: [],           // ★這一批送出的全部票★ 只存第一張的話，
                         //   第 2 首之後的事件會被 ticket_id 過濾掉，
                         //   使用者看到的畫面會停在第 1 首完成的狀態
                         //   （使用者實際回報：以為第二首沒有開始做）
  selectedJob: null,     // 右側預覽中的工作
  nanAsr: null,          // 台語強制使用的語音辨識模型（由 /api/models 給）
  jassub: null,
  // 畫面播不動（或沒有畫面可播）時，改用音軌自己當播放器兼主時鐘
  audioOnly: false,
  // ── 表單＝「焦點那首歌的設定」＋「你在這頁動過的欄位」（2026-09-25）──
  //   見 syncFormSource() 的方框。
  touched: new Set(),    // 使用者在這一頁親手改過的 JobSpec 欄位名
  formDefaults: null,    // 這一頁的預設值（載入完成當下的畫面）；沒有焦點歌曲時用它
  formSource: null,      // 表單目前帶入的是哪一首：{song_id, title, artist, spec, via}
  viewSong: null,        // 在工作區清單點選、正在右側預覽的那首（已選清單空著才帶入）
  viewToken: 0,          // 連點好幾首時，只採用最後一次點的那首（見 viewJob）
  defaultsFor: null,     // 按過「改用我的預設值」的那首的 song_id
  // 在工作區點了一首時，先收起來的已選清單與表單（2026-10-11，見 viewJob 的說明）
  //   {picked, form, touched, defaultsFor}；null ＝ 沒有收起來的東西
  stash: null,
  // ── 「這份歌詞看起來是台語」的提醒（2026-09-29）── 見 scheduleLangGuess()
  taigiMarks: [],        // 後端抓到的台語記號（空＝不像台語，或還沒問）
  yueMarks: [],          // 後端抓到的粵語口語字（2026-10-11；只有寫口語字的歌抓得到）
  repeatMarks: [],       // 後端抓到的「×2」「（重複副歌）」這類標記（空＝沒有）
  // 後端抓到的聲部標記（2026-10-01，§6.4.14）：{markers, labels, duet, raw}
  singerMarks: { markers: 0, labels: [], duet: false, raw: [] },
  langGuessText: null,   // 上一次拿去問的歌詞（沒變就不再問）
  langGuessTimer: 0,
}

/* ★耗時預估用實測值，不是猜的★（規格書 §6.5，RTX 3050 8GB／5 分 03 秒歌曲）
 * 旗艦檔的 473 秒特別要講清楚 —— 它不是「吃更多顯存」，是「花 8 倍時間
 * 換 3% SDR」。使用者對整個資料夾選旗艦檔之前應該先知道這件事。 */
/* ★檔位一次決定三個模型★ 原本這裡只寫了人聲分離那一個，使用者因此
 * 以為「效能檔位」只影響分離 —— 那是 UI 沒講清楚，不是他理解錯。 */
// ★cpuX＝用 CPU 時約慢幾倍，每個檔位不同★（2026-12-21 筆電實測後改；原本三個檔位都寫 3 倍）
//   極速 3：HTDemucs 分離 3.2 倍、對齊 2.6 倍（規格書 §9.1）。
//   平衡 9：Mel-Band RoFormer 分離 58.8 → 552 秒（桌機 i5-12400）；沒有 N 卡的筆電整首也約 9 倍。
//   旗艦 9：沒有量過，分離模型與平衡同一類（RoFormer），先用同一個值。
const PROFILE_INFO = {
  speed: {
    fast: 56, full: 95, cpuX: 3, vram: '0.8 GB',
    models: [['人聲分離', 'HTDemucs v4 · SDR 9.0'],
             ['語音辨識', 'Whisper large-v3-turbo'],
             // ★三個檔位的對齊器其實是同一個★ 這裡原本寫 WhisperX 並標成
             //   警告色，但它從未實作、每次都降級。講實話比較有用：換檔位
             //   不會換對齊器，變的只有餵給它的人聲品質。
             ['歌詞對齊', 'ctc-forced-aligner（三個檔位相同）']],
    note: '分離最快，但伴奏裡聽得到人聲殘影。',
  },
  balanced: {
    fast: 82, full: 127, cpuX: 9, vram: '3.7 GB',
    models: [['人聲分離', 'Mel-Band RoFormer · SDR 12.6'],
             ['語音辨識', 'Whisper large-v3-turbo'],
             ['歌詞對齊', 'ctc-forced-aligner']],
    note: '三類都用已實作且表現最穩的組合 —— 推薦。',
  },
  flagship: {
    // 旗艦 ASR 改用 Qwen3-ASR（三款裡辨識最準）：比 FireRedASR 慢 8.7 秒、
    // 多吃 1.7 GB，所以峰值顯存由 BS-RoFormer 的 3.05 GB 上升到 4.3 GB
    fast: 501, full: 541, cpuX: 9, vram: '4.3 GB',
    models: [['人聲分離', 'BS-RoFormer · SDR 12.98'],
             ['語音辨識', 'Qwen3-ASR-1.7B · 辨識最準'],
             ['歌詞對齊', 'MFA（尚未實作，會降級為 ctc-forced-aligner）', true]],
    note: '辨識最準的組合；分離慢 8 倍，歌詞對齊仍會降級成跟平衡檔一樣。顯示卡記憶體不夠時可改選 FireRedASR。',
  },
}

// ── 選檔 ──────────────────────────────────────────────────────────────
// ★內建檔案瀏覽器的 render 函式已移除★（2026-09-18 使用者要求）
//   選檔一律走上方那兩顆按鈕（`/api/pick`，後端開原生系統對話框）。
//   ★但 `S.cwd` 必須繼續維護★ —— 它是原生對話框的**起始目錄**
//   （見 pickNativeFiles／pickLyricsFile）。原本只有 browse() 會設它，
//   刪掉就等於每次都從預設目錄開始找，等於把便利性一起砍掉了；
//   現在改由 pickPath() 每次加檔時記住所在資料夾。

/* ── 歌詞文字的整理 ─────────────────────────────────────────────────── */

// 中文標點（含全形引號括號）與 ASCII 標點分兩組，純粹是為了可讀 ——
// 擠成一條正則之後，日後要加減一個符號會完全看不出改到哪裡。
const PUNCT_CJK = /[，。、！？；：．‧·…～－—「」『』（）〔〕【】《》〈〉〝〞“”‘’]/g
const PUNCT_ASCII = /[,.!?;:~^*_+=<>(){}[\]"'`|\\\/@#$%&]/g

/** 去掉每一行的空白與標點，並移除變成空的行。★換行結構保留★
 *
 * ★為什麼需要這個★（2026-09-18 使用者要求）
 *   從網頁複製來的歌詞常夾著全形空格與標點。那些字元會**原封不動進到
 *   S6 的逐字對齊** —— 每一個都算一個 token，但唱的時候根本不發音，
 *   等於要模型在音訊裡找一個不存在的音；經典 KTV 的 clip 掃描也會因此
 *   多切出幾格空白。
 *
 * ★逐行處理，不可以整份一起 replace★ `\s` 也吃 `\n` ——
 *   整份做會把所有歌詞併成一行。
 *
 * ★只清標點與空白，不碰英文字母與數字★ 歌詞裡的英文單字、年份要留著。
 */
function cleanLyricsText (text, keep = []) {
  // ★要保住的字串先換成佔位字元★（聲部標記，見 #cleanLyrics 的處理）
  //   私用區字元不是空白、不是標點、也不是中文字，下面每一步都不會碰到它。
  const slot = i => String.fromCharCode(0xE000 + i)
  return text
    .split('\n')
    .map(l => keep.reduce((s, k, i) => s.split(k).join(slot(i)), l))
    .map(l => l
      .replace(PUNCT_CJK, '')
      .replace(PUNCT_ASCII, '')
      // ★其餘所有標點與符號★（2026-10-17）上面兩組是固定清單，網頁歌詞常見的 ⦅⦆ ♪ ★ ＊ ・ 都不在裡面，
      //   清完照樣留著、字幕上變方框。用 Unicode 分類一次清掉；ASCII 連字號留著（rock-n-roll、e-mail），
      //   聲部標記已經換成私用區佔位字元（不屬於標點也不屬於符號），不受影響
      .replace(/[\p{P}\p{S}]/gu, ch => ch === '-' ? ch : '')
      // ★只清「中文字之間」的空白，不可以全部清掉★
      //   第一版寫成無條件 `replace(/\s+/g, '')`，結果
      //   `I love you 2000 times` 被黏成 `Iloveyou2000times`。
      //   中文字之間的空格是排版用的、拿掉才對；英文單字之間的是**語意**。
      // ★先清標點、再去中文字之間的空白★（2026-10-17）「好天♪ 雨」要先拿掉 ♪，空白兩邊才都是中文字
      .replace(/(?<=[㐀-鿿])[\s　]+(?=[㐀-鿿])/g, '')
      .replace(/[\s　]+/g, ' ')   // 剩下的連續空白收成一個
      .trim())                        // 行首行尾一律不留
    .filter(l => l.length > 0)        // 整行都是標點／空白的，留著也沒意義
    .map(l => keep.reduce((s, k, i) => s.split(slot(i)).join(k), l))
    .join('\n')
}

function pick (f) {
  if (S.picked.some(x => x.path === f.path)) return
  S.picked.push({ path: f.path, name: f.name, lyrics: f.lyrics ?? null })
  render()
  // ★清單一變就重新決定表單★ 不必等探測回來：多了一首就不再是「單首做過的歌」
  syncFormSource()
  probePending()
}

/** 幫清單裡還沒有歌曲資訊的項目補上推測的歌手／歌名。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 加入的當下就探測，不要等到按下「開始製作」★★（2026-09-15 要求）   ║
 * ║                                                                      ║
 * ║ 這兩個欄位決定 **S5 去查哪一首歌的歌詞**、S7 資訊卡印什麼、S8 的輸出  ║
 * ║ 檔名。使用者原本要等整首跑完才看得到確認欄，改完還得重壓一次 S7–S9。 ║
 * ║ 先做成送出前跳對話框，使用者回饋「不要跳出對話框，放在輸入來源下面」  ║
 * ║ —— 那確實更好：加進來就看得見，要改隨時改，不必被打斷。              ║
 * ║                                                                      ║
 * ║ ★整批一起問★ 使用者常常一次拖進一整個資料夾；逐首發請求會變成 N 個    ║
 * ║   來回，而線上來源每一個都要跑 yt-dlp。                               ║
 * ║ ★探測失敗也要給一組空欄位★ 不然使用者連手動填的地方都沒有。          ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
async function probePending () {
  const need = S.picked.filter(p => !p.meta && !p.probing)
  if (!need.length) return
  need.forEach(p => { p.probing = true })
  render()

  let items = []
  try {
    const r = await api('/api/probe-meta',
                        { method: 'POST', body: { inputs: need.map(p => p.path) } })
    items = r.items || []
  } catch (e) {
    toast(`讀取歌曲資訊失敗，可以自己填：${e.message}`)
  }
  // ★路徑要正規化再比對★ 後端回來的是 Path() 整理過的字串，分隔符與
  //   大小寫都可能跟前端手上的不一樣。
  const norm = x => String(x).replace(/[\\/]+/g, '/').toLowerCase()
  for (const p of need) {
    p.probing = false
    const hit = items.find(it => norm(it.ref) === norm(p.path))
    p.meta = hit
      ? { title: hit.title, artist: hit.artist,
          confidence: hit.confidence, source: hit.source }
      : { title: '', artist: '', confidence: 'low', source: '讀不到' }
    // 做過的歌：它是哪一首、上次用什麼設定（2026-09-25，見 syncFormSource）
    p.existing = hit?.existing ?? null
    // 下載畫質的標示（2026-10-08，見 heightChip）：這支影片有哪些解析度、
    //   做過的那份實際是幾 p
    p.heights = hit?.heights ?? []
    p.videoHeight = hit?.video_height ?? 0
  }
  render()
  syncFormSource()
}

/** 已選項目的第二行：歌手／歌名。高信心度的也照樣顯示 —— 讓使用者看得到
 *  系統抓到什麼，比「沒問題就不給看」踏實。 */
function metaRow (p) {
  if (p.probing) return '<div class="meta-inline"><span class="why">讀取歌曲資訊…</span></div>'
  if (!p.meta) return ''
  const m = p.meta
  const low = m.confidence !== 'high'
  const why = low
    ? `⚠ 這是猜的（來源：${esc(m.source)}），請確認 —— 它會決定去哪裡找歌詞`
    : `已從${esc(m.source)}取得`
  // ★標籤不能只靠 placeholder★ 一填上值就看不見了，兩個框長得一模一樣，
  //   使用者根本分不出哪個是歌手 —— 而「A_B 誰是歌手」正是這裡要解決的事。
  return `<div class="meta-inline${low ? ' low' : ''}">`
    + `<label class="field"><span>歌手</span>`
    + `<input type="text" data-k="artist" placeholder="留空也可以" value="${esc(m.artist)}"></label>`
    + `<label class="field"><span>歌名</span>`
    + `<input type="text" data-k="title" placeholder="必填" value="${esc(m.title)}"></label>`
    + `<button class="btn tiny" type="button" data-swap title="把歌手與歌名對調">⇄</button>`
    + `<span class="why">${why}</span>`
    + `</div>`
}

async function pickPath (raw, { quiet = false } = {}) {
  const p = raw.trim().replace(/^["']|["']$/g, '')
  if (!p) return
  if (/^https?:\/\//i.test(p)) { addUrl(p); return }
  try {
    const d = await api(`/api/browse?path=${encodeURIComponent(p)}`)
    // 記住這次的資料夾，下次開原生對話框就從這裡開始（見上面的說明）
    S.cwd = d.path
    // ★貼單一檔案時只加那一支★ 後端會回 selected 指出是哪支，並且已經
    //   替它偵測好同名歌詞檔 —— 前端自己硬湊一筆的話就偵測不到，
    //   明明配得起來卻顯示「缺歌詞檔」。
    const target = d.selected ? d.files.filter(f => f.path === d.selected) : d.files
    target.forEach(pick)
    if (!quiet) toast(`已加入 ${target.length} 個檔案`, 'ok')
  } catch (e) {
    if (!quiet) toast(`加不進來：${e.message}`, 'err')
  }
}

// ── Windows 原生選擇對話框 ────────────────────────────────────────────
// 伺服器就跑在使用者自己的電腦上，所以由它叫 tkinter 的對話框，選完把路徑
// 回傳。網頁自己的 <input type=file> 給不出絕對路徑，而後端要的是路徑。
async function nativePick (kind, filetype = 'media', initial = '') {
  const q = new URLSearchParams({ kind, filetype, initial })
  const r = await api(`/api/pick?${q}`)
  return r.paths ?? []
}

async function pickNativeFiles (kind) {
  try {
    const paths = await nativePick(kind, 'media', S.cwd)
    if (!paths.length) return                     // 使用者按了取消
    // 交給後端展開（資料夾要遞迴、並偵測同名歌詞檔）
    for (const p of paths) await pickPath(p, { quiet: true })
    toast(`已加入 ${S.picked.length} 個項目`, 'ok')
  } catch (e) { toast(`開啟選擇視窗失敗：${e.message}`, 'err') }
}

// ── 線上影片連結 ──────────────────────────────────────────────────────

/** 把貼進來的字串收斂成可用的網址；看起來不是網址就回 null。
 *
 * ★沒有協定就補 https://★（2026-09-15 使用者要求）從網址列或分享選單
 *   複製時常常只拿到 `www.youtube.com/watch?v=…`，直接擋下來只是多一道
 *   手續 —— 補得出來的東西不該要使用者自己補。
 *
 * ★重疊的協定前綴要清掉★ 實際遇過 `https://https://www.youtube.com/…`
 *   （輸入框裡還留著半截時又貼一次就會這樣）。這種字串後端拿到只會回
 *   **「連不上該網站，請檢查網路」** —— 看起來像網路問題，其實是網址壞了，
 *   使用者會往完全錯的方向查。
 *
 * ★補之前要先確認它像網址★ 否則把「請輸入網址」這種字串也補成
 *   `https://請輸入網址`，只是把錯誤延到下載階段才爆，而且訊息更難懂。
 */
function normalizeUrl (raw) {
  let rest = String(raw ?? '').trim()
  if (!rest) return null

  // 一層一層剝掉開頭的協定，只記住**第一個** —— 使用者真正想去的是那個
  let scheme = ''
  let m
  while ((m = rest.match(/^([a-z][a-z0-9+.-]*):\/\//i))) {
    if (!scheme) scheme = m[1].toLowerCase()
    rest = rest.slice(m[0].length)
  }
  rest = rest.replace(/^\/+/, '')        // 協定相對網址：//example.com/…
  if (scheme && scheme !== 'http' && scheme !== 'https') return null
  // 至少要有「主機.網域」的樣子，且不含空白
  if (!/^[^\s/?#]+\.[^\s/?#]+/.test(rest)) return null
  return `${scheme || 'https'}://${rest}`
}

function addUrl (raw) {
  if (!String(raw ?? '').trim()) return
  const u = normalizeUrl(raw)
  if (!u) {
    toast('這看起來不是網址 —— 請貼上影片頁面的連結', 'err'); return
  }
  if (S.picked.some(x => x.path === u)) { toast('這個連結已經加過了'); return }
  // 連結不會有同名歌詞檔 —— lyrics 標成 null，render() 會據此提示
  S.picked.push({ path: u, name: u, lyrics: null, isUrl: true })
  $('#urlInput').value = ''
  render()
  syncFormSource()
  probePending()
}

// ── 音軌順序：記住上次的選擇（2026-09-24）──────────────────────────────
// 存在伺服器端的 使用者偏好.yaml（與設定頁的「停在預覽」同一個檔），
// 不用 localStorage —— 換個瀏覽器、或清掉網站資料，選擇都還在。
// ★讀不到就維持 HTML 的內建值★ 偏好只是方便，不能讓它擋住製作。
async function wireTrackOrder () {
  const sel = $('#trackOrder')
  if (!sel) return
  try {
    const p = await api('/api/prefs')
    if ([...sel.options].some(o => o.value === p.track_order)) sel.value = p.track_order
  } catch { /* 讀不到偏好：沿用內建值 */ }
  sel.onchange = async () => {
    try {
      const p = await api('/api/prefs', { method: 'POST', body: { track_order: sel.value } })
      // ★伺服器還是舊版時，新欄位會被安靜丟掉★ 回傳裡看不到 track_order。
      //   舊版連 JobSpec 都不認得這個欄位（pydantic 預設忽略多餘欄位），
      //   不講的話成品會照舊「純伴奏在前」，而且完全不報錯。
      if (!p || !('track_order' in p)) {
        toast('伺服器還是舊版、還不認得「音軌順序」：請關掉「ktv-studio.bat」的視窗再重新開一次，'
              + '否則成品仍會是純伴奏在前', 'err')
      }
    } catch (e) {
      // ★存不起來要講★ 這次製作仍然會用畫面上選的值（buildPayload 直接讀
      //   select），只是下一首不會記得 —— 講清楚，免得使用者以為記住了。
      toast(`音軌順序沒能記住（這次製作仍會照選的做）：${e.message}`, 'warn')
    }
  }
}

// ── 下載畫質：初始值取自設定頁的「預設下載畫質」（2026-10-08）──────────────
// ★這裡改的只算這一次，不回寫偏好★ 與音軌順序（改了就記住）不同 —— 使用者
//   要求「另外也要有地方能設定預設」，預設就該在設定頁明確地設，不該因為某一首
//   想抓 4K 就悄悄把之後每一首都改成 4K。
async function wireDownloadQuality () {
  const sel = $('#dlQuality')
  if (!sel) return
  try {
    const p = await api('/api/prefs')
    if ([...sel.options].some(o => o.value === p.download_quality)) sel.value = p.download_quality
  } catch { /* 讀不到偏好：沿用 HTML 的內建值（1080p）*/ }
  renderDlQualityHint()
}

/* 各個固定解析度的高度 —— 與 s8_render.RESOLUTIONS 一致（test_download_quality.py 比對） */
const RES_HEIGHT = { '720p': 720, '1080p': 1080, '1440p': 1440, '4k': 2160 }

/**
 * 下載畫質旁的說明（2026-10-08）。
 * ★成品解析度設成固定值、又比下載的畫質低時要講★ 例如做過的歌存著 1080p，
 *   這次下載 4K —— 成品仍會縮成 1080p，使用者會以為 4K 沒生效。
 * ★極速模式＋1080p 以上要講會比較慢★ YouTube 1080p 以上只有 VP9，電視播不了，
 *   S8 會照原尺寸重壓成 HEVC（約與片長一樣久），不再是幾秒完成。
 */
function renderDlQualityHint () {
  const el = $('#dlQualityHint')
  if (!el) return
  // 只要音樂：畫質用不到，選單停用（不藏起來 —— 切回影片時原本選的還在）
  const audio = S.downloadKind === 'audio'
  $('#dlQuality').disabled = audio
  if (audio) {
    el.style.color = ''
    el.textContent = '只下載音樂，畫面用「背景」的樣式合成（與 mp3 相同）。'
    return
  }
  const q = $('#dlQuality').value
  const want = q === 'best' ? Infinity : Number(q)
  const res = $('#resolution').value
  const cap = RES_HEIGHT[res]
  el.style.color = ''
  const msgs = ['只影響線上連結；影片沒有這個畫質時，會取最接近的。']
  if (cap && want > cap) {
    el.style.color = 'var(--warn)'
    msgs.push(`⚠ 成品解析度設成「${srcText($('#resolution').selectedOptions[0])}」，`
      + '下載的畫質會被縮小 —— 要保留原畫質，請把「輸出設定」的解析度改成「跟原片一樣」。')
  }
  if (want > 1080 && S.mode === 'fast') {
    msgs.push('極速模式遇到 2K／4K（YouTube 給的是電視播不了的 VP9）會照原尺寸重新壓成 HEVC，'
      + '大約與片長一樣久。')
  }
  el.textContent = msgs.join(' ')
}

/** 已選清單上的連結：這支影片最高幾 p、做過的那份實際是幾 p。 */
function heightChip (p) {
  if (!p.isUrl) return ''
  if (S.downloadKind === 'audio') return '<span class="lyr">🎵 只下載音樂</span>'
  const q = $('#dlQuality')?.value
  if (p.existing && p.videoHeight) {
    return `<span class="lyr" title="工作區裡那份下載的實際畫質。要換的話改上面的「下載畫質」再送出：只重抓影片、不重跑 AI">`
      + `目前 ${p.videoHeight}p</span>`
  }
  if (!p.heights?.length) return ''
  const top = p.heights[0]
  // 選的比這支影片能給的還高：照實講會拿到幾 p，免得以為下載的是 4K
  const want = q === 'best' ? top : Math.min(Number(q) || top, top)
  const got = p.heights.find(h => h <= want) ?? p.heights[p.heights.length - 1]
  const note = q !== 'best' && Number(q) > top ? `（沒有 ${q}p，會下載 ${got}p）` : ''
  return `<span class="lyr" title="這支影片可下載的畫質：${p.heights.map(h => h + 'p').join('、')}">`
    + `最高 ${top}p${note}</span>`
}

// ── 選到做過的歌：表單帶入它原本的設定（2026-09-25 使用者要求）──────────
/* ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 表單＝「焦點那首歌的設定」＋「你在這頁動過的欄位」★★              ║
 * ║                                                                      ║
 * ║ 原本表單永遠是頁面預設值。選一首做過的歌再按「開始製作」時，它原本   ║
 * ║ 用的主題、檔位、背景…會被畫面上那組預設值換掉 —— 使用者根本沒打算   ║
 * ║ 改，只是表單沒有顯示它原本是什麼。                                   ║
 * ║                                                                      ║
 * ║ 焦點歌曲怎麼決定（syncFormSource）：                                 ║
 * ║   · 已選清單只有一首，而且做過 → 那一首（探測時認出來的，見          ║
 * ║     /api/probe-meta 的 existing；判定規則與 S1 相同）                ║
 * ║   · 已選清單是空的、在工作區清單點了一首 → 右側預覽中的那一首         ║
 * ║   · 其他（新歌、一次好幾首）→ 沒有焦點，表單回到這一頁的預設值        ║
 * ║                                                                      ║
 * ║ ★你親手改過的欄位永遠不被覆蓋★（S.touched）先改了檔位才選歌，檔位    ║
 * ║   照你選的；換下一首也一樣 —— 「＋ 製作下一首」說過「只清輸入，不動  ║
 * ║   任何設定」，連續做好幾首時共用的選擇要留著。                        ║
 * ║ ★送出時附上 touched★ 做過的歌只換你動過的欄位（後端 create_jobs）。  ║
 * ║   一次送好幾首、表單只有一份時，這條規則讓每一首做過的歌各自保留     ║
 * ║   原本的設定 —— 畫面上的「做過」說明說的就是這件事。                  ║
 * ║ ★overwrite 不在表中★ 它是「這一次准不准覆蓋」，不是歌的設定。        ║
 * ╚══════════════════════════════════════════════════════════════════════╝ */

// JobSpec.output_dir 的預設值（scripts/test_form_prefill.py 會核對兩邊一致）。
// 表單上輸出資料夾留空就是它，所以帶入時要換回空字串，否則會顯示成「輸出」。
const JOBSPEC_DEFAULT_OUTPUT = '輸出'

/** 分段按鈕的「程式設值」：更新 S 與按鈕的按下狀態，但**不算使用者動過**。 */
const segSet = (sel, key) => v => {
  S[key] = v
  $$(`${sel} button[data-v]`).forEach(b =>
    b.setAttribute('aria-pressed', String(b.dataset.v === v)))
}

/** 下拉選單設值。★清單裡沒有這個值時補一個臨時選項★ —— 例如那首歌用的
 *  自訂模型後來從設定頁移除了；直接退回「跟隨檔位」會讓畫面說謊。 */
function setSelect (sel, v) {
  const el = $(sel)
  if (!el) return
  el.querySelectorAll('option[data-temp]').forEach(o => o.remove())
  const val = v ?? ''
  if (val && ![...el.options].some(o => o.value === val)) {
    const o = document.createElement('option')
    o.value = val; o.dataset.temp = '1'
    o.textContent = `${val}（這首歌用的，清單裡已經沒有）`
    el.appendChild(o)
  }
  el.value = val
}

function setThemeCard (id) {
  S.theme = id
  $$('#themes button[data-v]').forEach(b =>
    b.setAttribute('aria-pressed', String(b.dataset.v === id)))
  renderEmptyStage({ onlyIfShown: true })   // 空狀態的字幕示範跟著換
  // 換了主題（字型）→ 貼上框的缺字提醒要重新檢查（scheduleLangGuess 的鍵含主題）
  if (!$('#pasteWrap')?.classList.contains('hidden')) scheduleLangGuess($('#lyricsPaste').value)
}

/** 預覽區的空狀態（2026-10-16 impeccable onboard，使用者看示意後定案）。
 *
 * ★最大的一塊畫面，不要在新手最需要的時候是空的★ 原本是一大塊黑框＋「尚未有可預覽的成品」。
 * 改成兩樣東西：
 *   ① 目前選的字幕樣式示範 —— 用 themeSwatch()（與主題卡片同一份配色來源），左邊換主題這裡跟著變。
 *      極速雙音軌不燒字幕，不畫示範。
 *   ② 三步驟：放歌 → 開始製作 → 回來看預覽。★不放按鈕★ 放歌的入口只有左邊那一個，不另開第二個。
 *
 * onlyIfShown：換主題、切模式時只在空狀態正顯示著才重畫 —— 別的訊息（「瀏覽器播不動」）不能被蓋掉。
 */
function renderEmptyStage ({ onlyIfShown = false } = {}) {
  const ph = $('#stagePlaceholder')
  if (!ph || (onlyIfShown && !ph.classList.contains('ob'))) return
  ph.classList.add('ob')
  const t = (S.themes || []).find(x => x.id === S.theme)
  const demo = S.mode === 'full' && t
    ? `<div class="ob-demo"><span class="ob-sample" style="${themeSwatch(t)}">把今晚的歌 唱給你聽</span>`
      + `<span class="hint">目前的字幕樣式「${esc(t.display_name)}」—— 在左邊換樣式，這裡跟著變</span></div>`
    : ''
  const step = (n, title, text) =>
    `<li class="ob-step"><b><i>${n}</i>${title}</b><span>${text}</span></li>`
  ph.innerHTML = demo
    + '<ol class="ob-steps" aria-label="怎麼開始">'
    + step(1, '放歌進來', '左邊「輸入來源」選檔案，或貼上 YouTube 連結')
    + step(2, '按開始製作', '依檔位要幾分鐘，可以先去做別的事')
    + step(3, '回來看預覽', '做好會通知你，在這裡看成果、再微調')
    + '</ol>'
}

const selField = (sel, label) => ({ label, get: () => $(sel).value, set: v => setSelect(sel, v) })
const chkField = (sel, label) => ({ label, get: () => $(sel).checked, set: v => { $(sel).checked = !!v } })
const modelField = (sel, label) => ({
  label,
  get: () => $(sel).value,
  // 選單的 onchange 屬性負責「尚未實作會降級」之類的提示；程式設值不會觸發它
  set: v => { setSelect(sel, v); $(sel).onchange?.() },
})

/** 表單欄位 ↔ JobSpec 欄位。get 讀畫面、set 寫畫面（不算使用者動過）。 */
const FORM_FIELDS = {
  mode: { label: '製作模式', get: () => S.mode, set: segSet('#mode', 'mode') },
  lyrics_source: { label: '歌詞來源', get: () => S.lyricsSource,
                   set: segSet('#lyricsSource', 'lyricsSource') },
  // 歌詞內容兩欄是一組（後端 merge_spec 也一起換），標籤相同、畫面上只列一次
  lyrics_text: { label: '歌詞內容', get: () => $('#lyricsPaste').value,
                 set: v => { $('#lyricsPaste').value = v ?? '' } },
  lyrics_file: { label: '歌詞內容', get: () => S.lyricsFile,
                 set: v => { S.lyricsFile = v || null } },
  auto_singer: chkField('#autoSinger', '合唱歌曲自動標記聲部'),
  singer_from_audio: chkField('#singerFromAudio', '這首是合唱歌（依聲音判斷聲部）'),
  profile: { label: '效能檔位', get: () => S.profile, set: segSet('#profile', 'profile') },
  device: { label: '運算裝置', get: () => S.device, set: segSet('#device', 'device') },
  separator_model: modelField('#separatorModel', '人聲分離模型'),
  keep_backing: { label: '伴奏保留和聲', get: () => S.keepBacking === 'on',
                  set: v => { segSet('#keepBacking', 'keepBacking')(v ? 'on' : 'off'); renderKeepBackingHint() } },
  align_on_lead: chkField('#alignOnLead', '對齊時只聽主唱'),
  asr_model: modelField('#asrModel', '語音辨識模型'),
  aligner_model: modelField('#alignerModel', '歌詞對齊模型'),
  language: selField('#language', '語言'),
  theme: { label: '字幕樣式', get: () => S.theme, set: v => setThemeCard(v) },
  countdown: selField('#countdown', '進歌提示燈'),
  infocard: chkField('#infocard', '前奏資訊卡'),
  dual_line: chkField('#dualLine', '雙行顯示'),
  background: {
    label: '背景',
    // 與 buildPayload 同一個規則：選了「自訂」卻沒挑檔案就等於預設樣式
    get: () => S.background === 'custom'
      ? ($('#bgCustom').value.trim() || S.bgDefault) : S.background,
    set: v => {
      // ★不是內建樣式就是自訂檔案的路徑★（名單由後端給，見 loadBackgrounds）
      const custom = !!v && !isBgStyle(v)
      segSet('#background', 'background')(custom ? 'custom' : (v || S.bgDefault))
      $('#bgCustom').value = custom ? v : ''
      $('#bgCustomWrap').classList.toggle('hidden', !custom)
      renderBgCoverHint()
      renderBgSummary()
    },
  },
  bg_colors: {
    label: '背景配色',
    get: () => S.bgColors,
    // 舊的 job.json 沒有這個欄位（undefined）＝ 自動
    set: v => { S.bgColors = v?.length ? [...v] : null; S.palCtl?.set(S.bgColors); refreshBgThumbs() },
  },
  show_cover: {
    label: '顯示專輯封面',
    get: () => $('#showCover').checked,
    // 舊的 job.json 沒有這個欄位（undefined）＝ 顯示，與 JobSpec 的預設相同
    set: v => { $('#showCover').checked = v !== false; refreshBgThumbs() },
  },
  hardsub: { label: '原片字幕', get: () => S.hardsub, set: segSet('#hardsub', 'hardsub') },
  container: selField('#container', '輸出容器'),
  track_order: selField('#trackOrder', '音軌順序'),
  download_quality: selField('#dlQuality', '下載畫質'),
  download_kind: { label: '下載影片或只要音樂', get: () => S.downloadKind,
                   set: v => { segSet('#dlKind', 'downloadKind')(v || 'video'); renderDlQualityHint() } },
  resolution: selField('#resolution', '解析度'),
  output_dir: { label: '輸出資料夾', get: () => $('#outputDir').value.trim(),
                set: v => { $('#outputDir').value = v ?? '' } },
  extras: {
    label: '附加檔案',
    get: () => [['lrc', '#exLrc'], ['ass', '#exAss'], ['mp3', '#exMp3']]
      .filter(([, sel]) => $(sel).checked).map(([k]) => k),
    set: v => {
      const on = new Set(v ?? [])
      $('#exLrc').checked = on.has('lrc')
      $('#exAss').checked = on.has('ass')
      $('#exMp3').checked = on.has('mp3')
    },
  },
}

/** 把畫面讀成一份「欄位 → 值」。拿來記這一頁的預設值。 */
/* ── 背景樣式的縮圖卡（2026-10-04）────────────────────────────────────────
 *
 * 名單由 /api/backgrounds 給（app/core/bg_styles.py 是唯一來源），這裡只負責畫。
 * 卡片放進 #background 這個分段選擇裡 —— segment() 用事件委派，動態加的卡也收得到
 * 點擊；segSet() 會把所有 button[data-v] 一起更新選中狀態（含「自訂檔案」那顆）。
 */
function isBgStyle (v) { return S.bgStyles.some(s => s.id === v) }

function loadBackgrounds (r) {
  S.bgStyles = r.styles
  S.bgDefault = r.default
  S.bgVersion = r.version
  // 使用者還沒選過背景時，用後端給的預設（與主題同一個做法）
  if (!S.touched.has('background')) S.background = r.default
  buildBgCards(r.styles, { dynamic: $('#bgGridDynamic'), scenery: $('#bgGridScenery'), static: $('#bgGridStatic') }, r.scenery)
  segSet('#background', 'background')(S.background)
  // 配色選擇器：只有使用者親手改才會呼叫這個回呼（帶入設定走 FORM_FIELDS.set）
  S.palCtl = initPalettePicker($('#bgPalette'), r.palettes || [], colors => {
    S.bgColors = colors
    touch('bg_colors')
    refreshBgThumbs()
  })
  S.palCtl?.set(S.bgColors)
  refreshBgThumbs()
}

/** 縮圖跟著「顯示專輯封面」換。 */
function refreshBgThumbs () {
  refreshBgThumbImgs($('#background'), $('#showCover').checked, S.bgVersion, S.bgColors)
  renderBgCoverHint()
  renderBgSummary()
  const ph = $('#bgPaletteHint')
  if (ph) ph.textContent = paletteHint(S.bgColors)
}

/** 收起時那一列：目前選的是哪一款（縮圖＋名稱）。卡片收起來看不到，這列就是唯一的線索。 */
function renderBgSummary () {
  const img = $('#bgCurThumb')
  const name = $('#bgCurName')
  if (!img || !name) return
  if (S.background === 'custom') {
    const path = $('#bgCustom').value.trim()
    name.textContent = path ? `自訂：${path.split(/[\\/]/).pop()}` : '自訂圖片或影片（尚未選檔）'
    img.removeAttribute('src')
    return
  }
  const st = S.bgStyles.find(x => x.id === S.background)
  name.textContent = st ? st.label : S.background
  if (st) {
    const src = bgMediaUrl(st.id, 'thumb', $('#showCover').checked, S.bgVersion, S.bgColors)
    if (img.getAttribute('src') !== src) img.src = src
  }
}

/** 「顯示專輯封面」底下那一行（文字由 common.js 的 bgCoverHint 依樣式決定）。 */
function renderBgCoverHint () {
  const el = $('#bgCoverHint')
  const chk = $('#showCover')
  if (!el || !chk) return
  const custom = S.background === 'custom'
  // 自訂圖片／影片是使用者自己的畫面，不疊封面
  chk.disabled = custom
  el.textContent = bgCoverHint(custom ? null : S.bgStyles.find(x => x.id === S.background),
                               chk.checked)
}

function readForm () {
  return Object.fromEntries(Object.entries(FORM_FIELDS).map(([k, f]) => [k, f.get()]))
}

/** 一首歌的 JobSpec → 表單上的值（「不指定」類的欄位換回表單的空白寫法）。 */
function specToForm (spec) {
  const v = {}
  for (const k of Object.keys(FORM_FIELDS)) v[k] = spec[k]
  v.output_dir = !spec.output_dir || spec.output_dir === JOBSPEC_DEFAULT_OUTPUT
    ? '' : spec.output_dir
  v.lyrics_text = spec.lyrics_text ?? ''
  v.lyrics_file = spec.lyrics_file ?? null
  for (const m of ['separator_model', 'asr_model', 'aligner_model']) v[m] = spec[m] ?? ''
  v.extras = spec.extras ?? []
  return v
}

/** 把一組值寫進表單。★使用者動過的欄位跳過★（force 時例外：改用預設值）。 */
function applyForm (values, { force = false } = {}) {
  if (!values) return
  for (const [k, f] of Object.entries(FORM_FIELDS)) {
    if (!force && S.touched.has(k)) continue
    if (values[k] === undefined) continue
    f.set(values[k])
  }
  render()
}

/** 使用者親手改了某個欄位。 */
function touch (field) {
  S.touched.add(field)
  // 歌詞內容兩欄是一組：改了其中一個，送出時兩個都要算數（見後端 merge_spec ②）
  if (field === 'lyrics_text' || field === 'lyrics_file') {
    S.touched.add('lyrics_text'); S.touched.add('lyrics_file')
  }
  renderFormSource()
}

/** 依已選清單與預覽中的歌，決定表單該帶入哪一首的設定。 */
function syncFormSource () {
  if (!S.formDefaults) return                 // 還在載入，預設值還沒記下來
  const single = S.picked.length === 1 ? S.picked[0] : null
  let src = null
  if (single?.existing?.spec) src = { ...single.existing, via: 'picked' }
  else if (!S.picked.length && S.viewSong?.spec) src = { ...S.viewSong, via: 'view' }
  const same = (src?.song_id ?? null) === (S.formSource?.song_id ?? null)
    && (src?.via ?? null) === (S.formSource?.via ?? null)
  S.formSource = src
  if (same) { renderFormSource(); return }
  // 按過「改用我的預設值」的那一首，維持預設值（見 fsDefaults 的說明）
  const useDefaults = !src || src.song_id === S.defaultsFor
  applyForm(useDefaults ? S.formDefaults : specToForm(src.spec))
}

/** 在工作區清單點了一首：右側預覽它，已選清單空著的話表單也換成它的設定。 */
async function viewJob (job) {
  const token = ++S.viewToken
  // ★先發請求、再切預覽★ 切預覽會建立字幕渲染器（JASSUB），它載入字型時會
  //   卡住主執行緒將近一秒（實測點下去約 1 秒表單才換）。請求搶在前面發出，
  //   回應在渲染器建立之前就到，表單不必排在它後面等。
  const pending = api(`/api/jobs/${encodeURIComponent(job.song_id)}`)
    .catch(() => null)   // 讀不到設定就只預覽，不動表單
  selectJob(job)
  const got = await pending
  if (token !== S.viewToken) return         // 期間又點了別首，這次作廢
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 點了工作區的歌，表單就要換成它的設定 ★★（2026-10-11 使用者回報）  ║
  // ║                                                                      ║
  // ║ 原本「已選清單有東西就不換表單」—— 表單是要送出的那批的設定，換掉    ║
  // ║ 會把使用者貼好的歌詞洗掉。但使用者明明點了〈蒲公英的約定〉，左邊卻還  ║
  // ║ 是另一首（Billie Eilish）的歌名與歌詞，看起來像壞了。               ║
  // ║ ★改成先收起來、不丟掉★ 已選清單與整張表單（含貼的歌詞、改過的欄位） ║
  // ║ 存進 S.stash，表單換成點的那首；上方那列給「放回」，一按回到剛才。   ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  if (got?.spec && S.picked.length) stashPicked()
  S.viewSong = got?.spec
    ? { song_id: job.song_id, title: job.title, artist: job.artist, spec: got.spec,
        // 「重做這首」用的：來源是什麼、還在不在（後端判斷，見 get_job）
        sourceRef: got.source_ref, sourceKind: got.source_kind, sourceOk: got.source_ok }
    : null
  syncFormSource()
}

/** 把已選清單與表單收起來（見 viewJob 的方框）。已經收過一份就不再收 —— 點第二首歌時
 *  已選清單是空的，要保住的是第一次收起來的那份。 */
function stashPicked () {
  if (S.stash || !S.picked.length) return
  S.stash = { picked: S.picked, form: readForm(), touched: new Set(S.touched),
              defaultsFor: S.defaultsFor }
  S.picked = []
  S.touched = new Set()
  S.defaultsFor = null
  render()
}

/** 放回收起來的已選清單與表單。期間又選了新的項目就接在後面（不丟任何一邊）。 */
function restorePicked () {
  const st = S.stash
  if (!st) return
  S.stash = null
  const have = new Set(st.picked.map(p => p.path))
  S.picked = [...st.picked, ...S.picked.filter(p => !have.has(p.path))]
  S.touched = new Set([...st.touched, ...S.touched])
  S.defaultsFor = st.defaultsFor
  syncFormSource()
  applyForm(st.form, { force: true })     // 整張表單回到收起來那一刻（貼的歌詞也在）
  renderFormSource()
  toast('已放回剛才的已選清單與設定', 'ok')
}

/** 表單上方那一列：說清楚現在表單是誰的設定、送出後會換掉什麼。 */
function renderFormSource () {
  const box = $('#formSource')
  if (!box) return
  const labels = [...new Set([...S.touched]
    .filter(k => FORM_FIELDS[k]).map(k => FORM_FIELDS[k].label))]
  const changed = labels.length ? `你在這頁改過：<b>${labels.map(esc).join('、')}</b>。` : ''
  const src = S.formSource
  const doneN = S.picked.filter(p => p.existing).length
  let html = ''
  if (src) {
    const name = esc(src.artist ? `${src.artist} — ${src.title}` : src.title)
    const ov = Object.keys(src.spec?.theme_overrides ?? {}).length
    const ovNote = ov ? `這首在樣式設定頁另有 ${ov} 項調整，會原樣保留。` : ''
    if (src.song_id === S.defaultsFor) {
      html = `📋 〈${name}〉已改用<b>你的預設值</b>：送出後，這一頁的欄位會全部換成畫面上的值`
        + `（樣式設定頁與時間軸頁調的仍會保留）。`
    } else if (src.via === 'picked') {
      html = `📋 表單已帶入〈${name}〉上次的設定。送出後只換你改過的欄位，`
        + `其餘沿用它原本的值。${ovNote}${changed}`
    } else {
      // 來源還在就給按鈕；不在（本機檔案被搬走或刪了）就說清楚為什麼
      const how = src.sourceOk
        ? '要重做這首，按這一格裡的「🔄 重做這首」。'
        : src.sourceRef
          ? `原本的來源已經不在了（<code>${esc(src.sourceRef)}</code>），`
            + '要重做請重新選一次檔案或連結。'
          : '要重做這首，再選一次它的檔案或連結即可。'
      html = `📋 表單顯示的是右側預覽中〈${name}〉上次的設定。${ovNote}${how}${changed}`
    }
  } else if (doneN) {
    html = `已選清單裡有 <b>${doneN}</b> 首做過：送出後各自沿用原本的設定，`
      + `只換你在這頁改過的欄位。${changed || '（目前沒有改過任何欄位。）'}`
  }
  // 收起來的已選清單（見 viewJob）：講清楚東西還在、怎麼拿回來
  if (S.stash) {
    const names = S.stash.picked.map(p => p.meta?.title || sourceLabel(p.path) || p.name)
    const list = names.slice(0, 2).map(n => `〈${esc(n)}〉`).join('、')
      + (names.length > 2 ? ` 等 ${names.length} 個` : '')
    html += `<div class="fs-stash">📥 剛才已選清單裡的 ${list} 先收起來了`
      + '（貼的歌詞、改過的欄位都在），按「↩ 放回」就回到剛才的狀態。</div>'
  }
  box.classList.toggle('hidden', !html)
  $('#fsRestore')?.classList.toggle('hidden', !S.stash)
  if (!html) return
  $('#fsText').innerHTML = html
  // 「改用我的預設值」只對單一焦點歌曲有意義；已經改用了就不必再給
  $('#fsDefaults').classList.toggle('hidden', !src || src.song_id === S.defaultsFor)
  $('#fsDiscard').classList.toggle('hidden',
    !labels.length && !(src && src.song_id === S.defaultsFor))
  // 只有「在清單點了一首、而且來源還在」時才給重做鈕
  $('#fsReuse').classList.toggle('hidden',
    !(src && src.via === 'view' && src.sourceOk))
}

/** 把這首歌原本的來源加進已選清單，等同使用者自己選了那個檔案／連結。 */
function reuseSource () {
  const src = S.formSource
  if (!src?.sourceOk || !src.sourceRef) return
  const ref = src.sourceRef
  if (S.picked.some(x => x.path === ref)) { toast('這個來源已經在清單裡了'); return }
  if (src.sourceKind === 'url') {
    S.picked.push({ path: ref, name: ref, lyrics: null, isUrl: true })
  } else {
    // 檔名取最後一段；Windows 與 POSIX 的分隔符都要吃
    const name = ref.split(/[\/]/).pop() || ref
    S.picked.push({ path: ref, name, lyrics: null })
  }
  render()
  syncFormSource()   // 清單變了，表單要改成「帶入這首的設定」那一種
  probePending()
  toast('已加入清單 —— 確認設定後按「開始製作」')
}

// ── 送出 ──────────────────────────────────────────────────────────────
/* ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 送什麼就換什麼：只放「本頁看得到的欄位」★★（2026-09-25）          ║
 * ║                                                                      ║
 * ║ 已經有工作區的歌，伺服器只換這裡**送出的欄位**，其餘沿用那首歌原本的 ║
 * ║ 設定（models.merge_spec）。所以：                                    ║
 * ║   · 本頁沒有的欄位（樣式設定頁／時間軸頁調的 theme_overrides、淡入   ║
 * ║     淡出、字縫、倒數完再等、模糊範圍與框、停在預覽…）★絕對不可以在   ║
 * ║     這裡補送預設值★ —— 那等於要求把使用者調好的東西改回預設。        ║
 * ║   · 「跟隨檔位」「預設輸出資料夾」這類「不指定」的選擇維持**不送**：  ║
 * ║     新歌拿內建值，既有的歌沿用它原本選的。這兩區預設是收合的，使用者 ║
 * ║     多半根本沒打開，不能把「沒動」解讀成「改回預設」。               ║
 * ║   · 歌詞區在極速模式下是隱藏的 —— 隱藏就不送，切回完整 KTV 時原本的  ║
 * ║     歌詞設定還在。                                                   ║
 * ║ 反過來，本頁看得到、而且一律送出的欄位（模式、檔位、主題、特效開關、 ║
 * ║ 原片字幕、輸出格式…）就是以畫面為準。                                ║
 * ║ scripts/test_resubmit_spec.py 會檢查這裡沒有夾帶別頁的欄位。         ║
 * ╚══════════════════════════════════════════════════════════════════════╝ */
function buildPayload () {
  const extras = []
  if ($('#exLrc').checked) extras.push('lrc')
  if ($('#exAss').checked) extras.push('ass')
  if ($('#exMp3').checked) extras.push('mp3')

  const bg = S.background === 'custom' ? ($('#bgCustom').value.trim() || S.bgDefault) : S.background
  const payload = {
    inputs: S.picked.map(p => p.path),
    mode: S.mode,
    profile: S.profile,
    device: S.device,
    container: $('#container').value,
    // 兩條音軌誰在前（2026-09-24）。★一定要送★ 不送的話後端會退回偏好檔
    //   的值，而偏好檔要等 change 事件的 POST 回來才更新 —— 選完立刻按
    //   開始製作，拿到的可能是上一次的順序。
    track_order: $('#trackOrder').value,
    // 線上影片的下載畫質（2026-10-08）。★一律送★ 本機檔案用不到、送了無害；
    //   做過的連結只有「動過」時才會換（touched），換了只重抓影片、不重跑 AI
    download_quality: $('#dlQuality').value,
    // 下載影片或只要音樂（2026-10-08）。★一律送★ 做過的連結只有「動過」才換（touched）
    download_kind: S.downloadKind,
    resolution: $('#resolution').value,
    language: $('#language').value,
    theme: S.theme,
    countdown: $('#countdown').value,
    // 註：`countdown_lead_ms` 不在這裡送 —— 這一頁已經沒有那個欄位了
    //（2026-09-18 依使用者要求移除，改成只在樣式設定頁調）。
    // 新工作區會拿 JobSpec 的預設值 0，之後在樣式頁改；既有的歌沿用它自己的值。
    infocard: $('#infocard').checked,
    dual_line: $('#dualLine').checked,
    // 合唱歌曲自動標記聲部（2026-10-01）。★一律送★ 與 infocard 一樣是勾選框；
    //   做過的歌只在「動過」時才換（touched），模式一用不到但送了無害
    auto_singer: $('#autoSinger').checked,
    // 這首是合唱歌：依聲音判斷聲部（§6.4.15）。預設不勾 —— 每首多約 3.5 分鐘
    singer_from_audio: $('#singerFromAudio').checked,
    // 主唱／和聲再分離（§4.4.3）。★一律送★ 做過的歌只在「動過」時才換（touched）
    keep_backing: S.keepBacking === 'on',
    align_on_lead: $('#alignOnLead').checked,
    background: bg,
    // 要不要疊正方形的專輯封面（2026-10-04）。★一律送★ 與其他勾選框一樣，
    //   做過的歌只在「動過」時才換（touched）
    show_cover: $('#showCover').checked,
    // 背景配色（2026-10-04）。★一律送★ null ＝ 自動；做過的歌只在「動過」時才換（touched）
    bg_colors: S.bgColors,
    // 只送模式（三選一）。模糊範圍、強度、羽化與自訂框都在樣式設定頁，
    // 這裡不送 —— 既有的歌會沿用它調好的值（見上面的方框）
    hardsub: S.hardsub,
    extras,
    overwrite: $('#overwrite').checked,
  }
  if (S.mode === 'full') {
    payload.lyrics_source = S.lyricsSource
    if (S.lyricsSource === 'manual') {
      const text = $('#lyricsPaste').value.trim()
      if (text) payload.lyrics_text = text
      else if (S.lyricsFile) payload.lyrics_file = S.lyricsFile
    }
  }
  const out = $('#outputDir').value.trim()
  if (out) payload.output_dir = out
  const models = { separator_model: '#separatorModel', asr_model: '#asrModel',
                   aligner_model: '#alignerModel' }
  for (const [k, sel] of Object.entries(models)) {
    const v = $(sel)?.value
    if (v) payload[k] = v
  }
  return payload
}

/** 還在佇列裡（排隊中／製作中／正在停止）的票 —— 開始按鈕要知道「現在有沒有東西在做」。 */
function busyTickets () {
  return (S.tickets || []).filter(t => ['queued', 'running', 'cancelling'].includes(t.status))
}

/** 已選清單的指紋：送出時記下來，清單沒換就不讓同一批再送一次。 */
function pickedSig () {
  return S.picked.map(p => p.path ?? p.url ?? p.name ?? '').join('\n')
}

async function start () {
  $('#start').disabled = true
  // 做完要跳桌面通知 —— 權限只能在使用者按按鈕的當下問（瀏覽器規定），就是現在
  askPermissionOnStart()
  try {
    // 歌手／歌名在「1 輸入來源」的清單裡就確認好了（見 metaRow），
    // 這裡只是把它收成一張對應表 —— 送出前不再打斷使用者。
    const overrides = {}
    const batchLyrics = S.picked.length > 1 && S.mode === 'full' && S.lyricsSource === 'manual'
    for (const p of S.picked) {
      const ov = {}
      if (p.meta && (p.meta.title || p.meta.artist)) {
        Object.assign(ov, { title: p.meta.title, artist: p.meta.artist })
      }
      // ★批次每一首自己的歌詞★ 跟歌手／歌名放在一起（後端 routes/jobs.py 讀 lyrics_text）
      if (batchLyrics && lyricLineCount(p.lyricsText)) ov.lyrics_text = p.lyricsText.trim()
      if (Object.keys(ov).length) overrides[p.path] = ov
    }
    const payload = buildPayload()
    // 批次不送共用的貼上框（後端會擋「每一首套同一份」）—— 框在批次時本來就藏起來了
    if (batchLyrics) { delete payload.lyrics_text; delete payload.lyrics_file }
    // ★做過的歌只換你動過的欄位★（見 syncFormSource 上方的方框）
    //   按過「改用我的預設值」的那一首，等於這一頁的每個欄位都明確選過了。
    //   ★附在這裡、不放進 buildPayload★ 那個函式只放 JobSpec 欄位
    //   （scripts/test_resubmit_spec.py ⑪ 會檢查），touched 跟 meta_overrides
    //   一樣是「關於這次送出」的附帶資訊。
    const touched = S.formSource && S.formSource.song_id === S.defaultsFor
      ? Object.keys(FORM_FIELDS) : [...S.touched]
    // ★動過、但選的是「不指定」的欄位要送 null★ buildPayload 對這幾個欄位是
    //   「不指定就不送」—— 不補的話後端看不到它，做過的歌會沿用舊值：使用者
    //   明明把模型改回「跟隨檔位」、把輸出資料夾清空了，卻完全沒有效果。
    //   歌詞內容只在「完整 KTV ＋ 自備歌詞」時才算：其他情況歌詞區根本沒在用
    //   （極速模式甚至整區藏起來），藏起來的就不送，切回來時原本的歌詞還在。
    const lyricsOn = S.mode === 'full' && S.lyricsSource === 'manual' && !batchLyrics
    for (const f of touched) {
      if (f in payload) continue
      if (['separator_model', 'asr_model', 'aligner_model', 'output_dir'].includes(f)
          || (lyricsOn && (f === 'lyrics_text' || f === 'lyrics_file'))) {
        payload[f] = null
      }
    }
    const r = await api('/api/jobs',
                        { method: 'POST',
                          body: { ...payload, meta_overrides: overrides, touched } })
    S.tickets = r.tickets.map(t => ({ ...t, status: t.status || 'queued' }))
    S.ticket = S.tickets[0]
    S.sentSig = pickedSig()      // 這一批送出了：清單沒換之前，開始按鈕鎖住（見 render）
    toast(`已加入佇列：${r.tickets.length} 首`, 'ok')
    if (r.skipped?.length) {
      toast(`${r.skipped.length} 首被略過：${r.skipped[0]}`, 'err')
    }
    showProgress()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    render()                     // 按鈕的字與能不能按，由 render 依佇列狀態決定
  }
}

// ── 進度 ──────────────────────────────────────────────────────────────
function showProgress () {
  $('#progressEmpty').classList.add('hidden')
  $('#progressBox').classList.remove('hidden')
  setCancelVisible(true)
  $('#progTitle').textContent = sourceLabel(S.ticket?.input_ref)
  renderQueue()
  renderStageRows(null, S.mode)
}

/** 同一首歌只留最新的一張票（2026-10-11 使用者回報「〈蒲公英的約定〉應該只有一筆」）。
 *
 * ★一張票是「一次工作」，不是「一首歌」★ 停在預覽的歌按「產生成品」、做完再重壓，都是同一首歌
 *   的第二、第三張票；重新整理後 snapshot 會把這次開伺服器以來的票全部送來，同一首就出現好幾列
 *   （一列「完成」、一列「製作中」）。使用者要看的是「這首歌現在怎樣」—— 那就是最新那一張。
 *   還沒有 song_id 的票（S1 還沒跑完）各自算一首；保留原本的先後順序。
 */
export function latestPerSong (tickets) {
  const newest = new Map()
  for (const t of tickets) {
    const key = t.song_id ?? `ticket:${t.ticket_id}`
    const cur = newest.get(key)
    if (!cur || (t.created_at ?? 0) > (cur.created_at ?? 0)) newest.set(key, t)
  }
  const keep = new Set(newest.values())
  return tickets.filter(t => keep.has(t))
}

/** 畫出這一批的每一首與它的狀態。只有一首時不顯示（沒有資訊量）。 */
let queueSig = ''          // 佇列條上次畫出來的內容（沒變就不重建）

/** 進度條：寬度與 aria-valuenow 一起改（2026-10-17 harden：原本只有一條色塊，螢幕閱讀器讀不到百分比）。 */
function setProgBar (pct) {
  const v = Math.max(0, Math.min(100, Math.round(Number(pct) || 0)))
  $('#progBar').style.width = `${v}%`
  $('#progBarWrap')?.setAttribute('aria-valuenow', String(v))
}
function renderQueue () {
  const box = $('#queueStrip')
  if (!box) return
  const list = latestPerSong(S.tickets ?? [])
  box.classList.toggle('hidden', list.length < 2)
  if (list.length < 2) { box.innerHTML = ''; queueSig = ''; return }
  // ★畫出來的東西沒變就不重建★（2026-10-17，impeccable optimize）每一則進度訊息都會呼叫這裡，
  //   但這一條只顯示「第幾首、叫什麼、什麼狀態」—— 百分比不在上面。原本每則都整條重建，
  //   鍵盤焦點停在某一列時會被打掉。現在只有內容真的變了才重建，重建後焦點放回同一張票。
  const sig = JSON.stringify(list.map(t => [t.ticket_id, t.status, t.song_id ?? t.song ?? t.input_ref,
    t.status === 'failed' ? t.error : '', t.ticket_id === S.ticket?.ticket_id]))
  if (sig === queueSig) return
  queueSig = sig
  const focusTid = box.contains(document.activeElement) ? document.activeElement.dataset.tid : null
  const ICON = { queued: '·', running: '▶', done: '✓', failed: '✗', cancelled: '–' }
  const WORD = { queued: '排隊中', running: '製作中', done: '完成',
                 failed: '失敗', cancelled: '已取消' }
  box.innerHTML = ''
  list.forEach((t, i) => {
    const st = t.status ?? 'queued'
    const el = document.createElement('div')
    el.className = `q ${st}` + (t.ticket_id === S.ticket?.ticket_id ? ' sel' : '')
    // song_id 最好認（就是工作區的名字）；還沒有就退回檔名／網址
    const name = t.song_id ?? t.song ?? sourceLabel(t.input_ref) ?? ''
    // ★失敗原因要留在畫面上★ 那正是使用者最需要看到的東西。
    //   ★但不可以接在狀態詞後面★（2026-09-26 使用者回報）`.qs` 是
    //   `flex: none`（永不收縮），而「所有歌詞來源都查無…」那種一百多字
    //   的訊息會直接橫向衝出卡片 —— 而且被切掉的正是尾巴那句「可以怎麼
    //   辦」。改成自己一行、自動換行，完整看得見。
    const why = st === 'failed' && t.error ? String(t.error) : ''
    el.innerHTML = '<div class="qrow">'
      + `<span class="qi">${ICON[st] ?? ''}</span>`
      + `<span class="qn" title="${esc(name)}">${i + 1}. ${esc(name)}</span>`
      + `<span class="qs">${WORD[st] ?? st}</span>`
      + '</div>'
      // ★要跳脫★ 錯誤訊息裡帶著歌名，而歌名可能來自檔名或網址。
      + (why ? `<div class="qerr">${esc(why)}</div>` : '')
    // ★每一列都要能點★ 舊版只讓「有 song_id」的可點，而 song_id 是
    //   `Pipeline.run()` 回傳後才填的 —— 於是**正在製作中的那一首點不動**，
    //   使用者看完前一首就再也切不回去（實際回報）。
    el.setAttribute('role', 'button')
    // ★role=button 就要能用鍵盤按★（2026-10-16 impeccable audit）只寫 role 不寫
    //   tabindex，Tab 根本走不到這一列；Enter／空白鍵也要跟點擊一樣
    el.tabIndex = 0
    el.onclick = () => showTicket(t)
    el.onkeydown = e => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); showTicket(t) }
    }
    el.dataset.tid = t.ticket_id
    box.appendChild(el)
    if (t.ticket_id === focusTid) el.focus()
  })
}

/** 把右欄清回「還沒做任何東西」的狀態。
 *
 * ★要清的東西比想像中多★（2026-09-07 使用者回報）
 *   第一版的「製作下一首」只清了輸入區與進度條，於是按下去之後：
 *   預覽還播著上一首的畫面、警告訊息與歌手／歌名修正列都還掛著、
 *   「前往樣式設定／重新壓制」也還在 —— 看起來像沒反應。
 *   凡是綁在「某一首歌」上的顯示，這裡都要一起收掉。
 */
function clearResultView () {
  S.ticket = null
  S.tickets = []
  S.selectedJob = null
  subsFail(null)
  const strip = $('#queueStrip')
  if (strip) { strip.innerHTML = ''; strip.classList.add('hidden') }

  // 影片與兩條音軌：必須 removeAttribute + load()，只清 src 屬性
  // 瀏覽器仍會保留最後一幀畫面
  const video = $('#video')
  if (S.jassub) { S.jassub.destroy(); S.jassub = null }
  video.onerror = null
  S.audioOnly = false
  for (const el of [video, $('#audioInst'), $('#audioOrig')]) {
    if (!el) continue
    el.pause()
    el.removeAttribute('src')
    el.load()
  }
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 只清音軌的 controls，不可以連 video 的一起掃 ★★                    ║
  // ║                                    （2026-09-18 使用者回報）         ║
  // ║                                                                      ║
  // ║ 會「長出」controls 的只有純音訊退路 —— 它把 controls 動態加在伴奏     ║
  // ║ 那條音軌上（見 fallbackAudioOnly）。而 video 的 controls 是          ║
  // ║ index.html 寫死的**常駐屬性**，而且**沒有任何地方會再加回來**。       ║
  // ║                                                                      ║
  // ║ 原本這三個元素一起跑同一個迴圈，把 video 的也掃掉了，於是：           ║
  // ║   做完一首 →按「＋ 製作下一首」→ 再挑一首看預覽 → **沒有播放鍵**，    ║
  // ║   而且重新整理之前都不會回來（selectJob 只設 src，不管 controls）。   ║
  // ║                                                                      ║
  // ║ ★通則：清理迴圈只能清「這段流程自己加上去的東西」★ 把常駐屬性一起     ║
  // ║   掃掉，症狀會延遲到下一次操作才出現，回頭很難聯想到是清理做的。      ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  for (const el of [$('#audioInst'), $('#audioOrig')]) {
    if (el) el.removeAttribute('controls')
  }
  const ph = $('#stagePlaceholder')
  ph.classList.remove('hidden')
  renderEmptyStage()
  $('#trkInst').disabled = $('#trkOrig').disabled = true
  $('#syncHint').textContent = ''

  // 進度、警告、以及所有綁在該首歌上的按鈕
  $('#progressBox').classList.add('hidden')
  $('#progressEmpty').classList.remove('hidden')
  setProgBar(0)
  $('#progMsg').textContent = ''
  $('#progTitle').textContent = ''
  $('#progElapsed').textContent = ''
  $('#stageRows').innerHTML = ''
  $('#doneBox').classList.add('hidden')
  $('#reRenderHint').classList.add('hidden')
  $('#cancelBox').classList.add('hidden')
  $('#warnBox').innerHTML = ''
  $('#warnBox').classList.add('hidden')
  $('#metaFix').classList.add('hidden')
}

/** 製作中才顯示取消按鈕；每次顯示都把按鈕復原成可按的狀態。 */
function setCancelVisible (on) {
  const box = $('#cancelBox'), b = $('#cancelJob')
  box.classList.toggle('hidden', !on)
  if (on) { b.disabled = false; b.textContent = '取消製作' }
}

/** 畫出九個階段的狀態列。
 *
 * ★`mode` 一定要傳★ 極速雙音軌（模式一）根本不跑 S5／S6／S7，可是這三列
 *   在畫面上跟其他階段長得一模一樣 —— 使用者回報「看到它們打勾，以為這三步
 *   有跑過」（2026-09-15）。把模式傳進來之後，這三列從進度區第一次畫出來
 *   就標成 skipped 並附註原因，不必等 job.json 回來。
 *
 * 判斷刻意不只依賴 `stages`：送出製作的當下 `stages` 是 null（工作區還沒
 * 建立），那時唯一知道模式的只有前端自己。
 */
function renderStageRows (stages, mode = S.mode) {
  const box = $('#stageRows')
  box.innerHTML = ''
  for (const [key, label] of Object.entries(STAGE_LABELS)) {
    const skip = mode === 'fast' && FAST_MODE_SKIPPED.has(key)
    const st = skip ? 'skipped' : (stages?.[key]?.status ?? 'pending')
    const el = document.createElement('div')
    el.className = `stage-row ${st}`
    // ★所有 skipped 都要留記號★ markStageRunning 只看索引位置，靠這個避開。
    if (st === 'skipped') el.dataset.skipped = '1'
    const icon = { done: '✓', failed: '✗', running: '▶', skipped: '–' }[st] ?? ''
    const t = stages?.[key]?.elapsed_s
    // 附註只給模式一那三個階段 —— 其他來源的 skipped（例如已有成品而略過
    // 壓制）原因不同，套上「極速模式不執行」會變成錯的說明。
    // 跳過時的原因優先；沒跳過才顯示該階段本身的補充說明（目前只有 S9）。
    const info = STAGE_NOTES[key]
    const note = skip ? `<span class="skip-note">${SKIPPED_NOTE}</span>`
      : info ? `<span class="stage-note">（${info.short}）</span>` : ''
    if (!skip && info?.full) el.title = `${label}\n\n${info.full}`
    el.innerHTML = `<span class="dot">${icon}</span><span>${label}${note}</span>`
      + `<span class="hint">${t ? t.toFixed(0) + 's' : ''}</span>`
    box.appendChild(el)
  }
}

/** 重新整理之後，把「正在跑的那一張票」的即時狀態補回畫面。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 光有 showTicket 還不夠：F5 之後會變成「看得到、但停不掉」★★      ║
 * ║                                                                      ║
 * ║ showTicket 畫的是 **job.json**（磁碟上的紀錄）—— 有歌名、有階段表，  ║
 * ║ 但沒有進度條、沒有目前階段的高亮，也不會叫出「取消製作」。           ║
 * ║ 那顆按鈕平常是 `showProgress()` 在送出批次時開的，重新整理後沒人開， ║
 * ║ 於是正在跑的工作中止不了，只能等它跑完 —— 一首要 2～9 分鐘。         ║
 * ║                                                                      ║
 * ║ 這裡刻意複用 stage_progress 那條路的同兩個呼叫（markStageRunning／   ║
 * ║ setCancelVisible），不另寫一套，免得兩份實作各自演化。               ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function restoreLive (t) {
  const running = t.status === 'running'
  setCancelVisible(running)
  if (!running) return
  setProgBar(t.percent ?? 0)
  $('#progMsg').textContent =
    `${STAGE_LABELS[t.stage] ?? t.stage ?? ''}　${t.message ?? ''}`.trim()
  if (t.stage) markStageRunning(t.stage)
}

/** 進度區現在看的，是不是 S.ticket 那一首（2026-10-20）。不是的話，即時進度不能畫上來。
 *  還沒選任何一首（S1 之前只有網址）也算 —— 那時進度區本來就在看這張票。 */
function viewingLive () {
  return !!S.ticket && (!S.selectedJob || S.selectedJob.song_id === S.ticket.song_id)
}

/** 這則訊息屬於本批的哪一張票？不是本批的回 null。 */
function ticketOf (m) {
  const id = m.ticket_id ?? m.ticket?.ticket_id
  return (S.tickets ?? []).find(t => t.ticket_id === id) ?? null
}

/** 本批裡下一個「還沒結束」的，用來在一首做完後自動接手顯示。 */
function nextLive () {
  return (S.tickets ?? []).find(t => !['done', 'failed', 'cancelled'].includes(t.status))
}

/** 把進度區切到某一張票；有成品就一併換預覽。 */
async function showTicket (t) {
  S.ticket = t
  renderQueue()
  $('#progTitle').textContent =
    t.song_id ?? t.song ?? sourceLabel(t.input_ref) ?? ''
  if (!t.song_id) {               // 還沒建立工作區（S1 之前），只切標題
    S.selectedJob = null          // 進度區現在看的是這張票（viewingLive 靠它）
    return
  }

  let j = jobsCache.find(x => x.song_id === t.song_id)
  // ★找不到就重載再試一次★ jobsCache 是上一次 loadJobs 的快照，
  //   第二首剛做完時它還沒有那一筆 —— 舊版在這裡靜靜地什麼都不做，
  //   使用者按了沒反應、預覽還停在第一首（實際回報）。
  if (!j) {
    await loadJobs()
    j = jobsCache.find(x => x.song_id === t.song_id)
  }
  if (j) selectJob(j)
  else toast('這首的工作區已經不在了', 'err')
}

function onWsMessage (m) {
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 重新整理之後，正在跑的工作不可以從畫面上消失 ★★（2026-09-10）    ║
  // ║                                                                      ║
  // ║ WebSocket 一連上，伺服器就會送一份 `snapshot`（目前所有的票）——     ║
  // ║ 但前端只認得 started／stage_progress／finished，這則直接被丟掉。     ║
  // ║                                                                      ║
  // ║ 後果：F5 之後 `S.tickets` 是空的，進度區寫著「尚未製作」、佇列列也   ║
  // ║ 不出現 —— 而後端其實正在跑。使用者因此看到「工作區有一筆刪不掉、    ║
  // ║ 說它製作中，可是畫面上根本沒有任何東西在跑」（實際回報）。          ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  if (m.type === 'snapshot') {
    S.tickets = m.tickets ?? []
    const live = S.tickets.find(t => t.ticket_id === m.current)
      ?? S.tickets.find(t => ['running', 'queued'].includes(t.status))
    // ★要等 showTicket 做完才補即時狀態★ 它內部會 selectJob →
    //   renderStageRows(job.json 的階段表)，先補會被那一步蓋掉。
    if (live && !S.ticket) showTicket(live).then(() => restoreLive(live))
    renderQueue()
    loadJobs()          // 清單要跟著標出「製作中」那一筆
    render()            // 重新整理後：有歌在做，開始按鈕要變成「加入佇列」
    return
  }

  // ★先更新本批的狀態，再決定要不要動畫面★
  //   舊版直接用 `m.ticket_id === S.ticket.ticket_id` 當守衛，於是第 2 首
  //   之後的每一則事件都被丟掉 —— 它跑了 85 秒、在 S5 失敗，而畫面上
  //   什麼都沒發生（使用者回報「第二首好像沒有接著做」）。
  const t = ticketOf(m)
  if (t) {
    if (m.type === 'started') t.status = 'running'
    if (m.type === 'stage_progress') {
      t.status = 'running'
      // S1 跑完後伺服器才知道 song_id —— 補進來，列上就從一長串網址
      // 變成歌名，也才點得進去
      if (m.song_id && !t.song_id) t.song_id = m.song_id
      // ★記在票上★（2026-10-20）進度事件不帶整張票；不記的話，看別首時錯過的進度，
      //   點回製作中那首時 restoreLive 只能畫出舊的階段與百分比
      t.stage = m.stage ?? t.stage
      t.percent = m.percent ?? t.percent
      t.message = m.message ?? t.message
    }
    if (m.ticket) Object.assign(t, m.ticket)
    if (['finished', 'cancelled'].includes(m.type)) {
      // ★任何一首做完都要重拉工作區清單★
      //   舊版只在「結束的剛好是目前顯示那首」時才 loadJobs，
      //   於是第二首做完了、佇列上標著「完成」，
      //   下面的工作區却沒有它（使用者實際回報）。
      //   清單是「磁碟上有哪些工作區」，跟正在看哪一首無關。
      loadJobs()
      // 目前顯示的那首結束了 → 自動接手下一首，讓進度區不會停在原地
      //   ★使用者正在看別首時不接手★（2026-10-20）不然點開的那首會被 1.2 秒後換掉
      if (t.ticket_id === S.ticket?.ticket_id && viewingLive()) {
        const nxt = nextLive()
        if (nxt && nxt !== t) setTimeout(() => showTicket(nxt), 1200)
      }
    }
    renderQueue()
    // 開始按鈕的「製作中…／加入佇列／開始製作」跟著佇列狀態走
    if (['started', 'finished', 'cancelled'].includes(m.type)) render()
  }

  // ★只在進度區正看著這一首時才畫★（2026-10-20）製作中點了工作區的別首，標題換了、進度不能跟著畫上去
  if (m.type === 'stage_progress' && m.ticket_id === S.ticket?.ticket_id && viewingLive()) {
    setProgBar(m.percent)
    $('#progMsg').textContent = `${STAGE_LABELS[m.stage] ?? m.stage}　${m.message}`
    // ★進度事件只帶「目前這一階段」，沒有完整的階段表★
    //   要讓九宮格看得出走到哪，得自己推：排在目前階段之前的都算完成。
    //   （最終狀態會在 finished 時用伺服器的真實資料覆蓋掉）
    if (m.stage) markStageRunning(m.stage)
  }
  // 取消已受理但還在停 —— 讓按鈕變成停用中，避免使用者以為沒反應
  if (m.type === 'cancelling' && m.ticket?.ticket_id === S.ticket?.ticket_id) {
    const b = $('#cancelJob')
    b.disabled = true
    b.textContent = '正在停止…'
  }
  if (m.type === 'cancelled' && m.ticket?.ticket_id === S.ticket?.ticket_id && viewingLive()) {
    S.ticket = m.ticket
    setCancelVisible(false)
    $('#progMsg').textContent = '已取消'
  }
  // 正在看別首時，做完的那首不把進度區搶回去（工作區清單上面已經 loadJobs 更新了）
  if (m.type === 'finished' && m.ticket?.ticket_id === S.ticket?.ticket_id && viewingLive()) {
    S.ticket = m.ticket
    setCancelVisible(false)
    $('#progElapsed').textContent = m.ticket.elapsed_s ? fmtDuration(m.ticket.elapsed_s) : ''
    // 不論成功失敗都重抓 job —— 階段狀態與耗時以伺服器的 job.json 為準
    loadJobs().then(() => {
      const j = jobsCache.find(x => x.song_id === m.ticket.song_id)
      if (j) { S.selectedJob = j; renderStageRows(j.stages, j.mode); renderWarnings(j) }
      if (m.ticket.status === 'cancelled') {
        // ★取消不是失敗★ 不要用紅色錯誤樣式，那是使用者自己按的
        $('#progMsg').textContent = '已取消（已完成的階段會保留，可以續跑）'
        toast('已取消製作', 'ok')
      } else if (m.ticket.status === 'failed') {
        // 錯誤訊息可能帶著 yt-dlp 輸出或遠端資料 —— 一律跳脫（2026-10-22 安全檢查）
        $('#progMsg').innerHTML = `<span class="hint err">✗ ${esc(m.ticket.error ?? '失敗')}</span>`
        toast('製作失敗，詳見進度區', 'err')
      } else {
        setProgBar(100)
        $('#progMsg').textContent = '完成'
        toast('製作完成', 'ok')
        if (j) selectJob(j)
      }
    })
  }
}

const STAGE_KEYS = Object.keys(STAGE_LABELS)

function markStageRunning (stage) {
  const idx = STAGE_KEYS.indexOf(stage)
  if (idx < 0) return
  $$('#stageRows .stage-row').forEach((el, i) => {
    // ★跳過的階段不參與「排在前面的都算做完」★ 這個函式只看索引位置：
    //   模式一跑到 S8 時，排在它前面的 S5／S6／S7 會被一起掃成綠色打勾，
    //   看起來像是真的跑過（2026-09-15 使用者回報）。它們的狀態由
    //   renderStageRows 決定，這裡原樣留著不碰。
    if (el.dataset.skipped) return
    const st = i < idx ? 'done' : i === idx ? 'running' : 'pending'
    el.className = `stage-row ${st}`
    el.querySelector('.dot').textContent = { done: '✓', running: '▶' }[st] ?? ''
  })
}

// ── 工作區清單與預覽 ──────────────────────────────────────────────────
let jobsCache = []
// 每一首上一次的狀態：工作區清單的徽章「換狀態」時亮燈用（common.js 的 chipMotion，2026-10-17）
const chipMemo = new Map()

async function loadJobs () {
  const { jobs, unreadable } = await api('/api/jobs')
  jobsCache = jobs
  renderSourceCards()      // 表單帶入的那首是純音訊還是影片，要等清單回來才知道
  // ★放在提前 return 之前★ 下面「沒有任何工作區」那條路會直接 return，
  //   擺在函式結尾的話，工作區清空時暫存那一列就永遠不會更新 ——
  //   而「工作區空了但暫存還留著」正是最需要看到它的時候。
  loadStaging()
  // ★跟 loadStaging() 一樣要放在提前 return 之前★ 下面「沒有任何工作區」
  //   那條路會直接 return —— 而「一個都讀不出來」正是最需要看到它的時候。
  renderUnreadable($('#unreadableRow'), unreadable)
  const box = $('#jobList')
  box.innerHTML = ''
  if (!jobs.length) { box.innerHTML = '<p class="hint">還沒有任何工作區。</p>'; return }
  // ★同一首歌重複製作會各自建立工作區★（song_id 加 _2、_3 …避免覆蓋）
  //   但 meta 的 artist／title 完全相同，只印那兩個欄位的話，清單上會出現
  //   好幾筆一模一樣的列，使用者無從分辨哪個是哪個 —— 使用者實際回報過。
  //   所以把 song_id 的重複序號與最後更新時間一起印出來。
  for (const j of visibleJobs()) {
    const d = document.createElement('div')
    // ★失敗要在清單上就看得出來★ 原本不管成功、失敗、做到一半，class 一律
    //   是 'item'，三種長得一模一樣。重新整理後進度區回到「尚未製作」，
    //   使用者手上只剩這份清單，卻分不出哪一首爆掉了 —— 只能一首一首點
    //   進去找。實測回報過。
    const failed = Object.values(j.stages ?? {}).some(st => st.status === 'failed')
    d.className = 'item' + (failed ? ' failed' : '')
    const dup = /_(\d+)$/.exec(j.song_id)          // 「_3」→ 第 3 份
    const tag = dup ? ` <span class="hint">⟨${dup[1]}⟩</span>` : ''
    // 正在跑的那一筆要一眼看得出來 —— 它不能刪，也不該讓使用者白試一次
    // 製作中優先於失敗：重試中的那一筆，使用者要知道「現在正在跑」
    // ★沒在跑的列顯示「現在在哪一步」，不印百分比★（2026-10-12）原本每列都印「67%」，
    //   停在預覽後改過樣式的歌（其實只差按「產生成品」）看起來像卡在一半。判準是後端的
    //   phase（jobstore.phase_of），文字與批次佇列頁同一份（common.js 的 PHASES）；
    //   只有真的做到一半的才補上百分比。
    const ph = PHASES[j.phase]
    // 狀態真的變了才動（清單重畫不重播；做成「預覽好了／成品完成」時亮燈）
    const mo = chipMotion(chipMemo, j.song_id, j.running ? 'running' : j.phase)
    const badge = j.running
      ? `<span class="phase-chip running${mo.cls}"${mo.style}>● 製作中</span>`
      : ph
        ? `<span class="phase-chip ${ph.cls}${mo.cls}"${mo.style} title="${esc(ph.next)}">`
          + `${j.phase === 'awaiting_tap' ? '⏸ ' : ''}${ph.word}`
          + `${j.phase === 'partial' ? ` ${j.progress}%` : ''}</span>`
        : ''
    d.innerHTML = `<input type="checkbox" class="pick" title="選取以批次刪除"${j.running ? ' disabled' : ''}>`
      // ★歌名、歌手一定要跳脫★（2026-10-22 安全檢查）它們來自音檔標籤或線上影片資訊，
      //   標籤裡藏 <img onerror=…> 就會在這個本機網頁執行，而同源請求能呼叫所有本機 API
      + `<span class="name" title="${esc(j.song_id)}">`
      + `${j.artist ? esc(j.artist) + ' — ' : ''}${esc(j.title)}${tag}</span>`
      + badge
      + `<span class="lyr hint">${fmtWhen(j.updated_at)}</span>`
      // ★兩個資料夾按鈕的圖示要分得開★（2026-09-14 使用者要求）
      //   📁 專案工作區（中間產物：vocals.flac、lyrics.json、job.json…）
      //   🎬 KTV 成品（最終的 .mkv 所在的輸出資料夾）
      //   兩頁用同一套語彙，換頁不必重新認圖示。
      // ★開工作區對製作中的也要能用★ 它只是叫檔案總管、不動任何檔案 ——
      //   跑到一半想看看中間產物是很合理的需求。成品則要等做完才有。
      // ★兩顆資料夾按鈕加上字★（2026-10-12）只有圖示時要滑過去看 tooltip 才知道哪顆是哪顆
      + `<button class="act-reveal" title="開啟專案工作區資料夾（中間產物）">📁 工作區</button>`
      + `<button class="act-output"${j.output ? '' : ' disabled style="opacity:.3;cursor:not-allowed"'}`
      + ` title="${j.output ? '開啟 KTV 成品所在的資料夾' : '還沒有成品檔，做完才會有'}">🎬 成品</button>`
      + `<button class="act-del" title="${j.running ? '製作中，無法刪除' : '刪除這個工作區'}"`
      + `${j.running ? ' disabled style="opacity:.35;cursor:not-allowed"' : ''}>🗑</button>`
    d.style.cursor = 'pointer'
    // 點選＝預覽這首，左邊表單也換成它上次的設定（已選清單先收起來，見 viewJob）
    d.onclick = () => viewJob(j)
    // ★鍵盤也要能選這一列★（2026-10-16 impeccable audit）不加 role=button ——
    //   列裡還有核取方塊與按鈕，按鈕裡不能再包按鈕。只在焦點停在「整列」時處理，
    //   列內按鈕自己的 Enter 不受影響。
    d.tabIndex = 0
    d.onkeydown = e => {
      if (e.target === d && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); viewJob(j) }
    }
    // ★按鈕與核取方塊都要擋掉冒泡★ 否則按下去會同時觸發整列的「選取」，
    //   對話框開起來的同時右側預覽也換了一首，看起來像亂跳。
    //
    // ★用 class 選，不可以用 d.querySelector('button')★（2026-09-14）
    //   這一列現在有兩顆按鈕，`querySelector('button')` 會抓到第一顆（📁），
    //   刪除的處理器就會綁錯人 —— 按 🗑 沒反應、按 📁 反而跳出刪除確認。
    d.querySelector('.act-del').onclick = ev => {
      ev.stopPropagation()
      if (j.running) {           // 停用的按鈕點不動，這是雙保險
        toast('這首歌正在製作中，請先取消再刪除', 'err')
        return
      }
      askDelete([j])
    }
    // ★路徑一律由後端算★ 前端只給 song_id 與要開哪一個，見 /api/reveal
    const reveal = (what, label) => async ev => {
      ev.stopPropagation()
      try {
        await api('/api/reveal', { method: 'POST', body: { song_id: j.song_id, what } })
      } catch (e) { toast(`開啟${label}失敗：${e.message}`, 'err') }
    }
    d.querySelector('.act-reveal').onclick = reveal('workspace', '工作區')
    d.querySelector('.act-output').onclick = reveal('output', '成品資料夾')
    const cb = d.querySelector('.pick')
    cb.checked = S.chosen.has(j.song_id)
    d.classList.toggle('chosen', cb.checked)
    cb.onclick = ev => ev.stopPropagation()
    cb.onchange = () => {
      cb.checked ? S.chosen.add(j.song_id) : S.chosen.delete(j.song_id)
      d.classList.toggle('chosen', cb.checked)
      renderSelBar()
    }
    box.appendChild(d)
  }
  // ★截斷了就要說，而且要給得出展開的辦法★ 原本靜靜只畫前 12 筆，
  //   使用者完全不知道還有別的 —— 磁碟上明明有 24 個工作區。
  if (jobs.length > JOB_LIST_LIMIT) {
    const more = document.createElement('div')
    more.className = 'row'
    more.style.cssText = 'margin-top:8px;justify-content:space-between'
    const hidden = jobs.length - JOB_LIST_LIMIT
    more.innerHTML = `<span class="hint">${
      S.showAllJobs
        ? `已顯示全部 ${jobs.length} 個工作區。`
        : `只列出最近 ${JOB_LIST_LIMIT} 個，另外還有 ${hidden} 個沒顯示`
          + `（「全選」只會選到上面這 ${JOB_LIST_LIMIT} 個）。`
    }</span>`
    const btn = document.createElement('button')
    btn.className = 'btn tiny'
    btn.textContent = S.showAllJobs ? '收合' : `顯示全部（${jobs.length}）`
    btn.onclick = () => {
      S.showAllJobs = !S.showAllJobs
      // ★收合時要把看不見的取消選取★ 否則又回到「選了卻看不到」的狀態，
      //   而「刪除選取的」不會再問你那些是什麼。
      if (!S.showAllJobs) {
        const vis = new Set(visibleJobs().map(x => x.song_id))
        for (const id of [...S.chosen]) if (!vis.has(id)) S.chosen.delete(id)
      }
      loadJobs()
    }
    more.appendChild(btn)
    box.appendChild(more)
  }

  // 清單重畫後，已經不存在的工作區不該還留在選取集合裡
  for (const id of [...S.chosen]) {
    if (!jobs.some(j => j.song_id === id)) S.chosen.delete(id)
  }
  renderSelBar()
}

/** 選取列：沒選東西就整列收起來。全選鈕的狀態也在這裡一起更新。 */
function renderSelBar () {
  const bar = $('#selBar')
  if (!bar) return
  const n = S.chosen.size
  bar.classList.toggle('hidden', n === 0)
  if (n) $('#selInfo').textContent = `已選 ${n} 個工作區`

  // ★文字要反映「再按一次會發生什麼」★ 全選之後還顯示「全選」，
  //   使用者會以為沒按到而再按一次 —— 結果全部取消。
  const btn = $('#selAll')
  if (!btn) return
  const ids = visibleJobs().map(j => j.song_id)
  btn.disabled = ids.length === 0
  btn.textContent = (ids.length > 0 && ids.every(id => S.chosen.has(id)))
    ? '取消全選' : '全選'
}

// 工作區清單預設最多列幾筆（可用「顯示全部」展開）。
const JOB_LIST_LIMIT = 12

/** 清單目前實際會畫出來的那幾筆。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 渲染、全選範圍、提示文字一律走這一支 ★★                           ║
 * ║                                                                      ║
 * ║ 2026-09-16 加全選鈕時撞過一次：渲染用 `slice(0, 12)`、全選卻用整個   ║
 * ║ `jobsCache` —— 畫面 12 列、選起來 24 個，接著按「刪除選取的」就是    ║
 * ║ 刪掉使用者從沒看過的工作區。                                         ║
 * ║                                                                      ║
 * ║ 加上「顯示全部」之後範圍會動態改變，各寫一份只會更容易再錯一次。     ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
const visibleJobs = () =>
  S.showAllJobs ? jobsCache : jobsCache.slice(0, JOB_LIST_LIMIT)

/* ── 刪除工作區 ──────────────────────────────────────────────────────────
 * 對話框與刪除流程在 delete-dialog.js（2026-10-15 抽出，批次佇列頁共用）。
 * 這裡只放製作頁自己的事：刪的正好是預覽中的那首要先放掉預覽、刪完要更新表單。 */
function askDelete (jobs) {
  return askDeleteJobs(jobs, {
    // ★要刪的正好是預覽中的那首 → 先放掉預覽，再送刪除★（2026-10-03）
    //   預覽的伴奏一路串流，伺服器開著檔案時 Windows 不讓它進回收桶
    beforeDelete: list => {
      if (list.some(j => j.song_id === S.selectedJob?.song_id)) clearResultView()
    },
    afterDelete: async r => {
      for (const id of (r.results ?? []).filter(x => x.ok).map(x => x.song_id)) {
        S.chosen.delete(id)
        // 刪掉的正好是目前預覽中的那首 → 右欄要一起收乾淨
        if (S.selectedJob?.song_id === id) clearResultView()
      }
      // ★工作區刪了，那首就不再是「做過的歌」★（2026-09-25）表單若還帶著它的
      //   設定、已選清單還標著「做過」，送出後其實會建一個新的工作區 —— 說明
      //   與實際行為對不上。只處理真的刪掉的那幾個。
      const gone = new Set((r.results ?? []).filter(x => x.ok).map(x => x.song_id))
      if (gone.has(S.viewSong?.song_id)) S.viewSong = null
      for (const pk of S.picked) if (gone.has(pk.existing?.song_id)) pk.existing = null
      if (gone.has(S.defaultsFor)) S.defaultsFor = null
      await loadJobs()
      render()
      syncFormSource()
    },
  })
}

/** 更新「下載暫存」那一列。
 *
 * 線上來源會先下到 `_下載暫存/<影片雜湊>/`，因為工作區的目錄名要靠歌名決定、
 * 而歌名要下載完才知道。S1 是**複製**進工作區的，所以暫存那份是重複。
 * S9 成功時會自己清掉，這顆按鈕只是給「下載了但沒做完」的殘骸用的保險。
 */
/* ── 下載暫存（2026-10-13 改）──────────────────────────────────────────
 * ★分三類講，不要把「沒人用」叫成「仍在用」★ 使用者回報「工作區只有 13 個，卻顯示 33 個
 *   仍在用；清理按鈕按不下去」—— 那 33 個其實一個都沒有工作區在用（刪掉的歌、對齊評估
 *   的下載），舊版把「不是重複的」一律叫仍在用、也不讓清。判準在後端（download.scan_staging）。 */
let stagingInfo = null

async function loadStaging () {
  const row = $('#stagingRow')
  if (!row) return
  try {
    const d = stagingInfo = await api('/api/staging')
    const btn = $('#clearStaging')
    if (!d.count) {
      $('#stagingInfo').textContent = '下載暫存：空的'
      btn.disabled = true
      return
    }
    const parts = []
    if (d.dup_count) parts.push(`重複 ${d.dup_count} 個（工作區已有一份）`)
    if (d.orphan_count) parts.push(`沒有工作區在用 ${d.orphan_count} 個`)
    if (d.needed_count) parts.push(`還有工作要用 ${d.needed_count} 個（不會清）`)
    $('#stagingInfo').textContent = `下載暫存：${d.count} 個、${fmtMB(d.bytes)}　` + parts.join('、')
    $('#stagingInfo').title = ['線上影片下載後先放在這裡，製作時再複製進工作區。',
      '・重複：工作區裡已經有一份，直接刪',
      '・沒有工作區在用：歌的工作區刪掉了（或下載後沒做），清理時送到資源回收桶，之後要用會重新下載',
      '・還有工作要用：某首歌的工作區只剩這份來源，或排隊中／製作中的工作要用，不會清'].join('\n')
    btn.disabled = !d.safe_count
    btn.title = d.safe_count ? `可清理 ${d.safe_count} 個、${fmtMB(d.safe_bytes)}`
      : '沒有可以清理的：剩下的都還有工作要用'
  } catch { /* 拿不到就不顯示，不要因此讓整頁出錯 */ }
}

/** 這首歌「做完了」沒有 —— 決定完成後那一排按鈕出不出來。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 判準不可以是「有沒有成品」★★（2026-09-25 使用者回報）             ║
 * ║                                                                      ║
 * ║ 舊版寫的是 `!job.output`。在「停在預覽」流程出現之前那是對的 ——      ║
 * ║ 做完一定會出片，`output` 必有值。但 v3.29 把**單首製作的預設**改成   ║
 * ║ 停在預覽（prefs 的 single_stop_at_preview）之後，`output` 永遠是     ║
 * ║ null，於是整個 #doneBox 被藏起來：「＋ 製作下一首」「樣式設定」      ║
 * ║ 「字幕時間軸」「重新壓制」四顆一起消失。                               ║
 * ║                                                                      ║
 * ║ ★而那正好是最需要那兩顆按鈕的時候★ 停在預覽的整個用意就是「先去調   ║
 * ║   樣式與時間軸，再產生成品」——S8 自己的 notes 就是這樣寫的。        ║
 * ║   使用者只剩導覽列可走，而從那裡進去是沒指定歌曲的狀態，要再選一次。 ║
 * ║                                                                      ║
 * ║ 改看 S8 跑完了沒有：不管它產的是成品還是預覽底片，做完就是做完。     ║
 * ║ ★`has_preview` 要一起看★ 只看階段狀態的話，底片已被清掉的舊工作區   ║
 * ║   也會被當成「可以去調」，點進去卻沒有畫面可預覽。                   ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function isFinished (job) {
  if (!job) return false
  // ★有後端的 phase 就用它★（2026-10-15 使用者回報：〈夜曲〉停在預覽後改過樣式，製作頁的
  //   「樣式設定／字幕時間軸／產生成品」整排不見）—— 改過樣式會把 S7 之後標回待跑，下面只看
  //   S8 的舊判斷就以為「還沒做完」。phase_of 本來就把這種情況算成「預覽好了」。
  //   有成品的照舊算（例如重壓失敗：phase 是 failed，但舊成品還在，樣式設定與重壓都還要用得到）
  if (job.phase && !job.running) return ['preview', 'stale', 'done'].includes(job.phase) || !!job.output
  if (job.output) return true              // 有成品 ＝ 一定做完了
  // 停在預覽：S8 只產底片。skipped 是「已經有了、不必重做」，一樣算做完。
  const s8 = job.stages?.S8_render?.status
  return ['done', 'skipped'].includes(s8) && job.has_preview === true
}

/** 這首為什麼不能去樣式設定／字幕時間軸頁（沒有字幕可調）；可以去就回空字串。 */
function noLyricsReason (job) {
  if (!job) return ''
  if (job.mode === 'fast') return '這首是「極速雙音軌」做的：不燒字幕、沒有歌詞，沒有樣式或時間軸可以調。'
  if (job.has_lyrics === false) return '這首還沒有歌詞資料，做到歌詞取得之後才能調。'
  return ''
}

/** 「🎨 樣式設定」「⏱ 字幕時間軸」兩顆：沒有字幕可調時看起來是灰的，但★按得下去★ ——
 *  按了講原因（專案鐵則「停用的按鈕講不出原因」：用 .soft-disabled＋aria-disabled）。 */
/** 前往樣式設定／字幕時間軸頁的網址（帶著選中的那首）。三顆連結與點擊時共用這一份。 */
function editorHref (page, job, extra = '') {
  return `/${page}.html?song=${encodeURIComponent(job?.song_id ?? '')}${extra}`
}

/** 「🎨 樣式設定」「⏱ 字幕時間軸」（2026-10-18 起是 <a class="btn">，Vercel 介面準則審查）：
 *  ★是真的連結★ Ctrl＋點、滑鼠中鍵可以開新分頁，製作頁留著看進度。
 *  沒有字幕可調的歌：拿掉 href（中鍵、Ctrl＋點不會開出一頁空的），看起來是灰的、點了講原因。 */
function syncEditorButtons (job) {
  const why = noLyricsReason(job)
  for (const [id, page] of [['goEditor', 'editor'], ['goTimeline', 'timeline']]) {
    const b = $('#' + id)
    if (!b) continue
    b.classList.toggle('soft-disabled', !!why)
    b.setAttribute('aria-disabled', String(!!why))
    b.title = why
    if (why) b.removeAttribute('href')
    else b.setAttribute('href', editorHref(page, job))
  }
}

/** 這首是不是「做完了，但刻意停在預覽、還沒出成品」。 */
function isWaitingFinal (job) {
  if (job?.phase && !job.running) return job.phase === 'preview'   // 判準同 isFinished
  return isFinished(job) && job?.stop_at_preview === true && !job?.output
}

/** 這首是不是「選了 🎹 打點對齊，停在逐字對齊之前等使用者打點」（§6.4.18）。
 * ★判準交給後端★（`awaiting_tap`，jobstore.awaiting_tap）—— 它要同時看對齊器、
 *   「完成打點」按過沒、S5／S6 的狀態與預覽底片在不在，前端各頁自己湊一份，
 *   遲早會有一頁湊錯。 */
function isAwaitingTap (job) {
  return job?.awaiting_tap === true && !job?.running
}

async function selectJob (job) {
  S.selectedJob = job
  renderStageRows(job.stages, job.mode)
  $('#progressEmpty').classList.add('hidden')
  $('#progressBox').classList.remove('hidden')
  $('#progTitle').textContent = `${job.artist ? job.artist + ' — ' : ''}${job.title}`
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 進度區只顯示「這一首」的進度 ★★（2026-10-20 使用者回報）          ║
  // ║                                                                      ║
  // ║ 製作〈青花瓷〉時點工作區的另一首：標題換成那首，可是進度條、目前階段  ║
  // ║ 與「取消製作」還跟著〈青花瓷〉跑 —— 即時進度是照 S.ticket（正在做的那 ║
  // ║ 張票）畫的，不管畫面上看的是哪一首。「取消製作」掛在別首底下更危險： ║
  // ║ 按了取消的是〈青花瓷〉。                                             ║
  // ║   · 點的是正在做（或排隊中）的那首 → 接回它的票，恢復即時進度與取消鈕 ║
  // ║   · 點的是別首 → 顯示它自己的狀態，收起取消鈕；即時進度不畫上來       ║
  // ║     （見 viewingLive，onWsMessage 的 stage_progress／finished 都看它）║
  // ╚══════════════════════════════════════════════════════════════════════╝
  const live = (S.tickets ?? []).find(t => t.song_id === job.song_id && ['running', 'queued'].includes(t.status))
  if (live) {
    S.ticket = live
    renderQueue()
    restoreLive(live)
  } else {
    setCancelVisible(false)
    setProgBar(isFinished(job) ? 100 : (job.progress ?? 0))
    // 做完的那首（包含自己剛跑完、finished 那條路接著叫進來的）照舊寫「完成」與總耗時（各階段相加）
    $('#progMsg').textContent = isFinished(job) ? '完成' : ''
    const total = Object.values(job.stages ?? {}).reduce((s, st) => s + (st?.elapsed_s || 0), 0)
    $('#progElapsed').textContent = total > 0 ? fmtDuration(total) : ''
  }
  // 等待打點的歌還沒做完（S6 之後都還沒跑），但「去打點」這顆一定要看得到
  $('#doneBox').classList.toggle('hidden', !isFinished(job) && !isAwaitingTap(job))
  syncEditorButtons(job)
  setReRenderHint(job)

  renderWarnings(job)

  const video = $('#video'), ph = $('#stagePlaceholder')
  const id = encodeURIComponent(job.song_id)
  // 每次重新挑歌都回到「有畫面」的預設狀態，上一首的退回不能留著
  S.audioOnly = false
  $('#audioInst').removeAttribute('controls')
  $('#audioOrig').removeAttribute('controls')
  video.onerror = null
  // ★預設先靜音，之後由 setTrack 決定★ 模式二的預覽底片本來就沒有音訊軌
  //   （S8 的 `-an`）；模式一拿的是原片、自帶人聲，而**原始音軌就由它負責**
  //   （2026-09-21 起不再另掛 #audioOrig，見 attachAudio）——
  //   切到「純伴奏」時 setTrack 會把它靜音。
  video.muted = true
  S.origOnVideo = false

  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 正在製作中的那一首，一個媒體都不能掛 ★★（2026-09-15 使用者回報） ║
  // ║                                                                      ║
  // ║ 工作區裡的檔案這時正被管線改寫。瀏覽器只要對 instrumental.flac 開了  ║
  // ║ 一條讀取連線，S4 最後那步 `os.replace(tmp, instrumental.flac)` 就會  ║
  // ║ 被 Windows 擋下來 —— **PermissionError: [WinError 5] 存取被拒**，    ║
  // ║ 整首歌就停在 S4。                                                    ║
  // ║                                                                      ║
  // ║ 使用者的重現路徑是「製作中切到批次佇列頁、再切回製作頁」：切回來時   ║
  // ║ 這一頁重新載入，把正在跑的那首選回進度區，於是又去掛了一次音軌。     ║
  // ║                                                                      ║
  // ║ ★這是模式一改播原片之後才出現的★ 在那之前 `has_preview` 為假就直接  ║
  // ║   return，製作中根本不會掛任何東西 —— 等於那個 return 一直在擋著。   ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  if (job.running) {
    video.removeAttribute('src'); video.load()
    for (const a of tracks()) { a.pause(); a.removeAttribute('src'); a.load() }
    ph.classList.remove('hidden', 'ob')   // 不是空狀態：換主題時不可以被 renderEmptyStage 蓋掉
    ph.innerHTML = '這首正在製作中，還不能預覽。'
      + '<br>工作區的檔案正在被改寫，現在讀它會讓製作失敗。'
    $('#trkInst').disabled = $('#trkOrig').disabled = true
    return
  }

  if (job.has_preview) {
    // 模式二：預覽底片 ＋ 疊上字幕
    ph.classList.add('hidden')
    video.src = `/api/media/${id}/preview.mp4`
    attachAudio(job)
    setTrack('instrumental')
    $('#trkInst').disabled = $('#trkOrig').disabled = false
    attachSubs(job)
    return
  }

  // ── 以下是「沒有預覽底片」的路 ──────────────────────────────────
  // ★欄位缺席一律當作「檔案還在」★ 伺服器還沒重啟時，工作區摘要裡沒有
  //   這兩個欄位，`!undefined` 會是 true —— 直接寫 `!job.has_xxx` 會把
  //   每一首都誤判成「音訊已清理」，整個預覽區就空了。
  const hasInst = job.has_instrumental !== false
  const hasSrc = job.has_source_audio !== false

  if (!hasInst && !hasSrc) {
    // 進階清理連伴奏與原始來源都刪了，剩不下能播的東西
    video.removeAttribute('src'); video.load()
    ph.classList.remove('hidden', 'ob')   // 不是空狀態：換主題時不可以被 renderEmptyStage 蓋掉
    ph.innerHTML = '工作區的音訊檔已經清理掉了，沒有東西可以預覽。'
      + '<br>成品不受影響；要再預覽就重新製作一次。'
    $('#trkInst').disabled = $('#trkOrig').disabled = true
    return
  }

  // ★模式一：沒有預覽底片，就拿原片本身當畫面★（2026-09-15 使用者要求）
  //   runner 刻意不為模式一產 preview.mp4（沒有字幕要疊，且會拖慢極速檔），
  //   但 S8 的視訊是直通（-c:v copy）—— 成品的畫面就是原片的畫面，所以拿
  //   source 當預覽，看到的跟成品一模一樣，而且完全不必多花壓制時間。
  attachAudio(job, { origOnVideo: hasSrc })
  $('#trkInst').disabled = !hasInst
  $('#trkOrig').disabled = !hasSrc
  setTrack(hasInst ? 'instrumental' : 'original')

  if (hasSrc) {
    ph.classList.add('hidden')
    // ★容器播不播得動沒有保證★ mkv 能不能播要看裡面的編碼（實測這台的
    //   yt-dlp mkv 可以，但換個來源就未必）。播不動時退回「只放聲音」，
    //   而不是讓整個預覽區死在那裡。
    video.onerror = () => fallbackAudioOnly()
    video.src = `/api/media/${id}/audio/original`
    return
  }
  fallbackAudioOnly()   // 只剩伴奏（原始來源被清掉了）
}

/** 畫面播不動時的退路：黑畫面，改由音軌自己當播放器兼主時鐘。
 *
 * ★controls 加在哪條，哪條就是主時鐘★ 見 clock()。 */
function fallbackAudioOnly () {
  const video = $('#video'), ph = $('#stagePlaceholder')
  video.onerror = null
  video.removeAttribute('src'); video.load()
  S.audioOnly = true
  const [inst, orig] = tracks()
  const main = inst.getAttribute('src') ? inst : orig
  main.setAttribute('controls', '')
  ph.classList.remove('hidden', 'ob')
  ph.innerHTML = '這個來源的畫面瀏覽器播不動，這裡只放聲音。'
    + '<br>兩軌一樣可以切換；成品本身不受影響。'
}

/** 「重新壓制」會重跑哪幾個階段 —— 按下去之前就要講清楚。
 *
 * ★兩種模式跑的不一樣★ 重壓重設的是 S7 的下游（mark_render_only 用
 *   downstream_of('S7_ass')＝S7／S8／S9），但模式一的 S5–S7 本來就是
 *   skipped，實際只會跑 S8／S9 —— 對模式一的使用者說「會重跑 S7」是錯的。
 * ★重點放在「不會」重跑什麼★ 使用者真正想知道的是「會不會又等一次
 *   人聲分離」，而不是階段代號。
 */
function setReRenderHint (job) {
  const el = $('#reRenderHint')
  if (!el) return
  const tap = isAwaitingTap(job)
  const show = isFinished(job) || tap
  el.classList.toggle('hidden', !show)

  // ╔══════════════════════════════════════════════════════════════════╗
  // ║ ★★ 停在預覽時，這一顆就是「產生成品」★★（2026-09-25 使用者回報） ║
  // ║                                                                  ║
  // ║ 本頁**有預覽影片**。看完覺得樣式與時間軸都不用調，就該能當場出片；║
  // ║ 為了按一顆按鈕繞去樣式設定頁，是沒有理由的多餘步驟（使用者原話：  ║
  // ║ 「應該就要有按鈕讓我直接產生成品」）。                            ║
  // ║                                                                  ║
  // ║ ★不另外加一顆按鈕★ 與樣式設定頁的 syncApplyButton 同一個做法 ——  ║
  // ║   兩顆「會壓出東西」的按鈕擺在一起，使用者得停下來想該按哪一顆。  ║
  // ║                                                                  ║
  // ║ ★也不是把它留成「重新產生預覽」★ 那個動作在這一頁沒有用途：底片  ║
  // ║   是 854×480、不燒字幕、不套模糊，本頁能改的設定一個都影響不到它。║
  // ║                                                                  ║
  // ║ ★送 final:true★ 後端的 render 沒帶 final 就沿用這首目前的設定，  ║
  // ║   只會再產一次底片（見 main.py 的 render_only）。                 ║
  // ╚══════════════════════════════════════════════════════════════════╝
  const wait = isWaitingFinal(job)
  // 🎹 等待打點：這時唯一的下一步是「去打點」—— 還沒有逐字時間，沒有字幕可壓，
  //   所以「產生成品／重新壓制」整顆收起來（後端也會擋，見 render_only）
  const btn = $('#reRender')
  if (btn) {
    btn.textContent = wait ? '🎬 產生成品' : '重新壓制'
    btn.title = wait
      ? '用目前的字幕與樣式壓出可以播的成品（不重跑人聲分離等 AI 階段）。'
      : '只重跑字幕產生與壓制封裝，跳過人聲分離等 AI 階段'
    btn.classList.toggle('primary', wait && !tap)
    btn.classList.toggle('hidden', tap)
  }
  const goTap = $('#goTap')
  if (goTap) {
    goTap.classList.toggle('hidden', !tap)
    goTap.classList.toggle('primary', tap)
    goTap.setAttribute('href', editorHref('timeline', job, '&mode=tap'))
  }
  // 停在預覽時，出片才是主要動作 —— ★兩顆 primary 會互相打架★，
  // 所以「＋ 製作下一首」在這個狀態下降為一般按鈕。
  // （放在 if 外面：這兩顆的主從關係不該取決於另一顆找不找得到。）
  $('#newJob')?.classList.toggle('primary', !wait && !tap)

  if (!show) return
  if (tap) {
    el.innerHTML = '⏸ <b>等待打點</b>：按「🎹 去打點」，在每句開頭敲空白鍵；'
      + '打完按「✅ 完成打點」就會接著對齊與壓制。'
    return
  }
  // 停在預覽：這時該講的不是「重壓會跳過什麼」，而是「成品還沒出、怎麼出」
  if (wait) {
    el.innerHTML = '<ul class="hint tips">'
      + '<li>目前只有預覽，<b>還沒有成品</b>。</li>'
      + '<li>沒問題就按 <b>「🎬 產生成品」</b>（不重跑 AI）；要調字幕先去「🎨 樣式設定」或「⏱ 字幕時間軸」。</li>'
      + '</ul>'
    return
  }
  el.innerHTML = '改過設定後按「重新壓制」才會套用到成品；<b>不會重跑 AI</b>，也不會重新下載。'
}

/** 把字幕疊到預覽上。可以重複呼叫（重試用）。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 一次失敗就永久放棄，是這裡最大的問題 ★★（2026-09-07 使用者回報）  ║
 * ║                                                                      ║
 * ║ 舊版是「載入逾時 → 跳一則 toast → return」。使用者回報的情境是：      ║
 * ║ **第一首做完的當下，第二首正在下載＋跑 GPU 分離**，磁碟與 CPU 都被    ║
 * ║ 吃滿，10 秒的逾時就到了。toast 幾秒後消失，畫面上只剩一個沒有字幕     ║
 * ║ 的預覽 —— 使用者完全不知道發生過什麼事，也沒有任何補救手段。          ║
 * ║                                                                      ║
 * ║ 所以：逾時要重試（第二次給更長的時間），真的失敗要留下**常駐**提示    ║
 * ║ 與重試按鈕，不能用會自己消失的 toast。                                ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
async function attachSubs (job) {
  const video = $('#video')
  const id = encodeURIComponent(job.song_id)
  if (S.jassub) { S.jassub.destroy(); S.jassub = null }
  subsFail(null)
  if (!job.has_lyrics) return
  try {
    const ass = await api(`/api/jobs/${id}/subtitle.ass`, { raw: true })

    // ╔══════════════════════════════════════════════════════════════════╗
    // ║ ★★ JASSUB 必須等 video 的 metadata 載入才能建立 ★★               ║
    // ║                                                                  ║
    // ║ 它的建構式裡是這樣寫的（jassub.es.js）：                          ║
    // ║   e.videoWidth > 0 && this.resize(),                             ║
    // ║   new ResizeObserver(() => this.resize()).observe(e)             ║
    // ║                                                                  ║
    // ║ 兩條路都救不了「建立時 videoWidth 還是 0」：                       ║
    // ║   · 第一條直接跳過 resize()，canvas 維持 HTML 預設的 300×150、    ║
    // ║     而它的外框 div.JASSUB 高度是 0 —— 實際渲染尺寸 0×0            ║
    // ║   · ResizeObserver 看的是 video 的 **CSS 盒子**，那由樣式決定、    ║
    // ║     不會因為影片載入而改變，所以**永遠不會觸發**                   ║
    // ║   · 它也沒有拿 loadedmetadata 去補呼叫 resize                     ║
    // ║                                                                  ║
    // ║ 結果是字幕確實有在畫，但畫在一張 0×0 的畫布上 ——                  ║
    // ║ **畫面上什麼都沒有，而且不會有任何錯誤訊息**（使用者實際回報）。   ║
    // ╚══════════════════════════════════════════════════════════════════╝
    // ★逾時要重試★ 第一次 10 秒、第二次 25 秒。第二首歌正在跑
    //   GPU 時，伺服器與磁碟都很忙，第一次逾時不代表檔案有問題。
    let ready = await videoMetadataReady(video, 10000)
    if (!ready) ready = await videoMetadataReady(video, 25000)
    if (!ready) {
      subsFail('預覽底片載入逾時，字幕沒有疊上去。')
      return
    }
    if (S.selectedJob !== job) return   // 期間使用者已改選別首，這次作廢

    S.jassub = new JASSUB({
      video, ...JASSUB_URLS, subContent: ass,
      // ★不要用 `fonts` 陣列★ 它會**無條件**載入清單裡每個檔案，而
      //   Noto Sans CJK 每個字重都是 16 MB，三個就是 48 MB —— 實測光是
      //   `addFont` 一支就要塞住主執行緒 10 秒。改讓 availableFonts 按需
      //   載入（只抓 ASS 真的用到的那一個家族）。
      availableFonts: S.fonts?.availableFonts ?? {},
      fallbackFont: S.fonts?.fallbackFont ?? undefined,
    })
    // ★JASSUB 不會自己跟上尺寸變化★（2026-09-07 實測）
    //   它的 ResizeObserver 只在建構時掛上，實測把視窗從 104px 拉寬到
    //   822px，canvas 仍停在 104×58 —— 一旦初始尺寸不對就永遠不會修正。
    //   所以自己在這兩個時機補呼叫 resize()。
    const kick = () => { try { S.jassub?.resize() } catch { /* 已 destroy */ } }
    video.addEventListener('loadedmetadata', kick)
    addEventListener('resize', kick)
    S.jassubKick = kick
    kick()
  } catch (e) {
    subsFail(`字幕載入失敗：${e.message}`)
  }
}

/** 字幕失敗的常駐提示。傳 null 收起來。 */
function subsFail (msg) {
  const box = $('#subsFail')
  if (!box) return
  box.classList.toggle('hidden', !msg)
  if (msg) $('#subsFailMsg').textContent = msg
}


function renderWarnings (job) {
  const warn = $('#warnBox')
  warn.innerHTML = job.warnings?.length
    ? job.warnings.map(w => `<p class="hint warn">⚠ ${fmtWarning(w)}</p>`).join('') : ''
  warn.classList.toggle('hidden', !job.warnings?.length)

  // ★那則警告要有地方可以「確認」★（2026-09-06 使用者回報）
  //   S1 從檔名推測歌手／歌名時無法分辨欄位順序（`A_B` 可能是
  //   「歌手_歌名」也可能是「歌名_歌手」），會標低信心度並提示確認。
  //   但在此之前 Web UI 根本沒有可以確認的地方 —— 訊息指向一個不存在
  //   的功能。這裡把修正列展開，並預填目前的值。
  const needFix = !!job.needs_meta_confirm
  $('#metaFix').classList.toggle('hidden', !needFix)
  if (needFix) {
    $('#fixArtist').value = job.artist ?? ''
    $('#fixTitle').value = job.title ?? ''
  }
}

// ── 雙音軌（§7.2）──────────────────────────────────────────────────────
// preview.mp4 本身不含音訊軌，聲音來自另外掛的 <audio>。
//
// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 切軌不可以換 src ★★（2026-09-06 使用者回報）                      ║
// ║                                                                      ║
// ║ 舊版是單一 <audio> 換 src。那會**重新下載並解碼整個檔案** ——         ║
// ║ `instrumental.flac` 46 MB、原始音軌讀的是 `source.mp4` 38 MB，       ║
// ║ 切一次要卡好幾秒才回得來。而且 `audio.currentTime = video.currentTime` ║
// ║ 在剛設完 src 時 readyState 還是 0，**那一行是無效的**，音訊從 0 秒    ║
// ║ 開始播，再由 timeupdate 的 drift 修正硬拉回去 —— 聽起來就是「斷斷    ║
// ║ 續續幾秒才恢復正常」。                                                ║
// ║                                                                      ║
// ║ 改成兩條音軌各自一個元素、同時載入同時播放，切換只換 `muted`：        ║
// ║ 瞬間完成，且兩條天生都跟著 video 的時鐘，切過去不會不同步。            ║
// ╚══════════════════════════════════════════════════════════════════════╝
const tracks = () => [$('#audioInst'), $('#audioOrig')]

/** 選定工作區時把兩條音軌都掛上去（各自獨立下載，之後切換就不必再等）。 */
function attachAudio (job, { origOnVideo = false } = {}) {
  const id = encodeURIComponent(job.song_id)
  const [inst, orig] = tracks()
  // ★模式一：原始音軌就在 video 身上★（2026-09-21）
  //   video 載的是原片本身，與 `/audio/original` 是同一個檔案 ——
  //   再掛一條 #audioOrig 等於把 30 MB 下載與解碼各做兩次，
  //   而且兩者之間還要每 250ms 對一次時。
  S.origOnVideo = origOnVideo
  // ★檔案不在就不要設 src★ 進階清理過的工作區會 404，讓 <audio> 一直
  //   重試一個不存在的位址，主時鐘還會被它的 error 拖住。
  //   欄位缺席時當作「有」—— 舊的工作區摘要沒有這兩個欄位。
  for (const [el, ok, kind] of [[inst, job.has_instrumental !== false, 'instrumental'],
                                [orig, !origOnVideo && job.has_source_audio !== false,
                                 'original']]) {
    if (ok) el.src = `/api/media/${id}/audio/${kind}`
    else el.removeAttribute('src')
    el.currentTime = 0
    el.load()
  }
}

/** 把一個媒體元素接上同步邏輯。只有當下的主時鐘會帶頭，其他的自己不動。 */
function bindAsClock (el) {
  const others = () => tracks().filter(a => a !== el)
  const lead = fn => () => { if (el === clock()) fn() }
  el.addEventListener('play', lead(() => {
    // ★按播放時重設★（2026-10-12）停著的音軌重新起播比影片慢，排一次「一起播就對齊」
    //   （見 common.js 的 nudgeTrack；跳轉時下面的 seeked 本來就會重設）
    for (const a of others()) { resetTrackSync(a); a.play().catch(() => {}) }
  }))
  el.addEventListener('pause', lead(() => { for (const a of others()) a.pause() }))
  el.addEventListener('seeked', lead(() => {
    for (const a of others()) { a.currentTime = el.currentTime; resetTrackSync(a) }
  }))
  el.addEventListener('ratechange', lead(() => {
    for (const a of others()) a.playbackRate = el.playbackRate
  }))
  el.addEventListener('timeupdate', lead(() => {
    // 主時鐘自己就是音源時（純音訊退路）沒有「偏差」可言，不顯示
    const live = tracks().find(a => !a.muted && a.getAttribute('src'))
    $('#syncHint').textContent = live && live !== el
      ? `${S.audioOnly ? '雙軌' : '音畫'}偏差 `
        + `${(Math.abs(live.currentTime - el.currentTime) * 1000).toFixed(0)} ms`
      : ''
    // ╔══════════════════════════════════════════════════════════════╗
    // ║ ★★ 聽得到的那一條不可以用 currentTime 對時 ★★（2026-09-21）  ║
    // ║                                                              ║
    // ║ 使用者回報「切到純伴奏有一點點氣泡雜訊，同一個檔案在輸出目錄  ║
    // ║ 直接播卻正常」。比對過 PCM 的 MD5 —— 預覽播的 flac 與成品軌   ║
    // ║ 1 **逐位元相同**，所以不是資料問題，是播放路徑。              ║
    // ║                                                              ║
    // ║ ★設定 currentTime 會讓解碼器重新定位，輸出必然不連續★ ——     ║
    // ║ 那就是那個氣泡聲。使用者畫面上的「音畫偏差 58 ms」就在 80ms   ║
    // ║ 門檻邊緣，偏差在門檻附近來回時，這件事每 250ms 就發生一次。   ║
    // ║                                                              ║
    // ║ 改用音訊同步的標準做法：**小漂移用播放速率慢慢追上**，        ║
    // ║ 差太多才硬拉。±5% 的速率變化聽不出來，也不會產生不連續。      ║
    // ╚══════════════════════════════════════════════════════════════╝
    //
    // ★規則本身抽到 common.js 的 nudgeTrack()，三頁共用★（2026-09-24）
    //   樣式設定頁與時間軸頁原本自己另有一份「偏差 > 0.1 秒就硬跳」的舊寫法，
    //   使用者在那兩頁聽到斷斷續續 —— 同一件事兩份實作，只修到一邊。
    //   順帶補上兩處：硬拉後冷卻 3 秒（藍牙耳機這種延遲本來就超過門檻的裝置，
    //   不冷卻會每次 timeupdate 都拉），以及靜音的那條播放中不再硬對時。
    //
    // ★靜音的那條也走同一套★（2026-09-24 改）它原本「偏差 > 80ms 就硬對時」
    //   且沒有冷卻：在延遲高的輸出裝置上偏差是結構性的，等於每秒硬跳好幾次、
    //   每次都重新解多工（原始音軌是整支影片檔）。改用 nudgeTrack 之後主要靠
    //   速度追，兩條一直對齊，切軌時 setTrack 就不必再跳（見 nudgeTrack 的說明）。
    for (const a of others()) {
      if (a.getAttribute('src')) nudgeTrack(a, el)
    }
  }))
}

/**
 * 預覽播放速度（2026-10-02 補上 0.25×／0.5×；2026-10-08 改成按了彈出面板，
 * 滑軌＋／−、每格 0.05×，與字幕時間軸頁的打點區塊一致 —— 三頁共用 ratectl.js）。
 *
 * ★只改主時鐘★ 其他元素交給 bindAsClock 的 ratechange 跟上 —— 同一件事只寫一處。
 * ★defaultPlaybackRate 也要設★ 換一首歌（換 src）時瀏覽器會把速度重設成它，
 *   不設的話面板寫著 0.25× 播的卻是 1×。
 * ★原生 ⋮ 選單改了速度，按鈕也要跟著★ 面板以 0.05 一格顯示，原生的 1.75× 照樣顯示得出來。
 */
function wirePreviewSpeed () {
  const host = $('#speedCtl')
  if (!host) return
  const media = () => [$('#video'), ...tracks()]
  const ctl = mountRateControl(host, {
    getRate: () => clock().playbackRate,
    setRate: r => {
      for (const el of media()) el.defaultPlaybackRate = r
      clock().playbackRate = r
    },
  })
  for (const el of media()) {
    el.addEventListener('ratechange', () => {
      if (el === clock()) ctl.render(el.playbackRate)
    })
  }
}

/** 目前的主時鐘：有畫面時是 video，退回純音訊時是那條加了 controls 的音軌。 */
const clock = () => {
  if (!S.audioOnly) return $('#video')
  const [inst, orig] = tracks()
  return inst.hasAttribute('controls') ? inst : orig
}

function setTrack (track) {
  if (!S.selectedJob) return
  const c = clock()
  const [inst, orig] = tracks()
  // ★用 muted 而不是 pause★ 兩條都要繼續走，否則切回來時位置已經落後
  inst.muted = track !== 'instrumental'
  if (S.origOnVideo) {
    // 模式一：原始音軌就是 video 自己的音訊（見 attachAudio 的說明）
    $('#video').muted = track !== 'original'
    orig.muted = true
  } else {
    orig.muted = track !== 'original'
  }
  for (const a of tracks()) {
    if (a === c) continue                 // 主時鐘不跟自己對時
    // ★兩條平常就一直被 nudgeTrack 追著對齊★ 所以切軌通常不必再跳 ——
    //   只有真的差太多（例如剛載入還沒追上）才對位。對位就是換了位置，
    //   速度與「硬跳有沒有用」的判斷都要重新來過。
    if (Math.abs(a.currentTime - c.currentTime) > 0.08) {
      a.currentTime = c.currentTime
      a.playbackRate = c.playbackRate
      resetTrackSync(a)
    }
    if (!c.paused) a.play().catch(() => {})
  }
  S.track = track
  $('#trkInst').setAttribute('aria-pressed', String(track === 'instrumental'))
  $('#trkOrig').setAttribute('aria-pressed', String(track === 'original'))
}

/** 左欄的區塊編號，依「畫面上看得到的順序」重編。
 *
 * ★編號原本寫死在 HTML 裡★ 於是有兩種錯法（2026-09-15 使用者回報）：
 *   ① 模式一會把 `.mode-full` 那四塊藏起來，編號就從 3 直接跳到 9；
 *   ② 完整模式也是錯的 —— 「AI 模型（進階）」是摺疊區、擺在左欄最後面，
 *      編號卻沿用規格書 §7.2 的 4，於是「9 原片字幕」後面接著「4 AI 模型」。
 * 改成每次 render() 依實際可見順序重編，日後增減區塊也不會再對不上。
 *
 * ★沒有編號的區塊不佔號碼★ 例如最後那張只有「開始製作」按鈕的卡片。
 */
function renumberCards () {
  let i = 0
  for (const card of $$('.layout > .col:not(.sticky) .card')) {
    // section 的編號在 h2 裡、details（進階區）的在 summary 裡
    const n = card.querySelector(':scope > h2 > .n, :scope > summary > .n')
    if (!n || card.classList.contains('hidden')) continue
    n.textContent = String(++i)
  }
}

/** 「進階設定」收起來時，summary 那一行列出目前的值（2026-10-16 impeccable distill）。
 *
 * ★值一律從畫面上的控制項讀★ 不另外從 S 或 spec 推一份 —— 那會變成同一個值有兩個來源，
 * 帶入做過的歌、segSet、使用者手動改，三條路都只動控制項，這裡讀控制項就永遠對得上。
 * 只列「跟推薦值不同時才值得一看」的項目，但為了讓使用者知道「這裡管什麼」，主要幾項一律列出。
 */
function renderAdvSummary () {
  const box = $('#advSummary')
  if (!box) return
  const pressed = sel => srcText($(`${sel} button[aria-pressed="true"]`)).trim()
  const opt = sel => {
    const el = $(sel)
    return srcText(el?.selectedOptions?.[0]).trim()
  }
  // 選單文字常帶括號補充（「MKV（內建，推薦…）」「跟原片一樣（內建）」），摘要只取前半段
  const short = s => s.split(/[（(・｜|]/)[0].trim()
  const full = S.mode === 'full'
  const items = [
    `裝置：${short(pressed('#device'))}`,
    `伴奏：${short(pressed('#keepBacking'))}`,
    `人聲分離：${short(opt('#separatorModel')) || '—'}`,
  ]
  if (full) {
    items.push(`提示燈：${opt('#countdown')}`)
    if (!$('#infocard').checked) items.push('不顯示資訊卡')
    if (!$('#dualLine').checked) items.push('單行字幕')
    if ($('#alignOnLead').checked) items.push('對齊只聽主唱')
  }
  items.push(`${$('#container').value.toUpperCase()}・${short(opt('#resolution'))}`)
  const extras = [['exLrc', 'LRC'], ['exAss', 'ASS'], ['exMp3', 'MP3']].filter(([id]) => $('#' + id).checked)
  if (extras.length) items.push(`附加 ${extras.map(e => e[1]).join('／')}`)
  box.replaceChildren(...items.map(t => {
    const s = document.createElement('span')
    s.textContent = t
    return s
  }))
}

/** 還有沒送出的輸入嗎（2026-10-18，Vercel 介面準則審查）—— 關分頁、點導覽列、
 *  按「樣式設定／字幕時間軸」離開前要問一聲，不然選好的歌、貼好的歌詞全部沒了（製作頁不存草稿）。
 *  ★只算使用者親手放進來、還沒送出的★ 跟樣式頁「只擋歌詞」同樣的節制，不能每次離開都跳視窗：
 *    · 已選清單有歌，而且不是剛送出的那一批（pickedSig ≠ sentSig）—— 每首各自貼的歌詞在清單裡
 *    · 點了工作區的歌，已選清單被「收起來」了（S.stash）—— 那份也還沒送
 *    · 還沒選歌，但已經親手貼了歌詞（touched 有 lyrics_text、框裡有字）
 *  看舊歌時表單被帶入那首的設定（含歌詞），那不是 touched，不算。 */
function hasUnsentInput () {
  if (S.picked.length && pickedSig() !== S.sentSig) return true
  if (S.stash?.picked?.length) return true
  return !S.picked.length && S.touched.has('lyrics_text') && !!$('#lyricsPaste')?.value.trim()
}
function wireLeaveGuard () {
  window.addEventListener('beforeunload', ev => {
    if (!hasUnsentInput()) return
    ev.preventDefault()
    ev.returnValue = ''        // 舊版瀏覽器要這個才會跳確認（同 editor-save.js）
  })
}

/** 進階設定的展開狀態：記住上次（使用者 2026-10-16 選定）。localStorage 可能被封鎖，一律包 try。 */
function wireAdvGroup () {
  const g = $('#advGroup')
  if (!g) return
  const KEY = 'ktv-adv-open'
  try { g.open = localStorage.getItem(KEY) === '1' } catch { /* 讀不到就維持收合 */ }
  g.addEventListener('toggle', () => {
    try { localStorage.setItem(KEY, g.open ? '1' : '0') } catch { /* 存不了就算了，只是下次不記得 */ }
  })
  // 裡面任何控制項改了，摘要跟著更新（分段按鈕是 click、選單與勾選是 change）。
  //   ★等這一輪事件處理完再讀★ segment() 的 aria-pressed 是在同一個 click 裡改的
  for (const ev of ['change', 'click']) g.addEventListener(ev, () => setTimeout(renderAdvSummary))
}

/* ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★「背景」與「原片字幕」只在用得到時攤開 ★★（2026-10-12）               ║
 * ║                                                                          ║
 * ║ 左欄有 11 張卡片、約 3000px。背景只對純音訊有用、原片字幕只對影片有用，    ║
 * ║ 改版前不管選了什麼都整塊攤開（還沒選檔案時兩塊也都在）。                  ║
 * ║ ★收成一行、不是藏起來★ 寫明為什麼用不到，並給「仍要設定」—— 使用者可能   ║
 * ║   想先調好再選檔案，或一批裡音訊影片都有（那時兩塊都攤開）。               ║
 * ╚══════════════════════════════════════════════════════════════════════════╝ */
const AUDIO_EXT = /\.(mp3|flac|wav|m4a|aac|ogg|oga|opus|wma|ape|alac|aiff?)$/i
const VIDEO_EXT = /\.(mp4|mkv|webm|mov|avi|m4v|ts|m2ts|mts|flv|wmv|mpe?g|3gp)$/i

/** 已選的來源有哪幾種：{audio, video, known}。known＝false 表示還不知道（沒選檔案）。 */
function sourceKinds () {
  const out = { audio: false, video: false, known: false }
  for (const p of S.picked) {
    out.known = true
    if (p.isUrl) { S.downloadKind === 'audio' ? out.audio = true : out.video = true; continue }
    const name = String(p.path || p.name || '')
    if (AUDIO_EXT.test(name)) out.audio = true
    else if (VIDEO_EXT.test(name)) out.video = true
    else { out.audio = true; out.video = true }        // 認不出副檔名：兩塊都留著
  }
  // 表單帶入的是工作區裡的某一首（沒有已選清單）：看它的 S2 結果
  if (!S.picked.length && S.formSource?.song_id) {
    const j = jobsCache.find(x => x.song_id === S.formSource.song_id)
    if (j && j.audio_only != null) {
      out.known = true
      j.audio_only ? out.audio = true : out.video = true
    }
  }
  return out
}

const NA_CARDS = [
  // [卡片 id, 用得到的條件, 用不到時的說明]
  ['cardBackground', k => k.audio, '這批都是影片 —— 直接沿用原片畫面，用不到背景。'],
  ['cardHardsub', k => k.video, '這批都是純音訊 —— 畫面是合成的背景，沒有原片字幕要處理。'],
]
const naOpen = new Set()            // 使用者按過「仍要設定」的卡片

function renderSourceCards () {
  const k = sourceKinds()
  // ★還沒選檔時兩張併成一張★（2026-10-17 再評估 P2）原本兩張卡寫同一句「選了檔案才知道用不用得到」、
  //   各配一顆「先設定」，佔掉兩個編號卻沒有內容。還沒選檔、兩張都沒被打開時：
  //   第一張（背景）講兩件事，第二張（原片字幕）整張收起；按「先設定」兩張一起打開。
  const merged = !k.known && !NA_CARDS.some(([id]) => naOpen.has(id))
  for (const [i, [id, needed, why]] of NA_CARDS.entries()) {
    const card = $('#' + id)
    if (!card) continue
    let note = card.querySelector(':scope > .na-note')
    if (!note) {
      note = document.createElement('div')
      note.className = 'na-note'
      note.innerHTML = '<span class="hint"></span><button type="button" class="btn tiny"></button>'
      card.querySelector(':scope > h2').after(note)
      note.querySelector('button').onclick = () => {
        // 合併顯示時按的是「兩張一起」
        const ids = card.classList.contains('na-merged-head') ? NA_CARDS.map(([x]) => x) : [id]
        const opening = !naOpen.has(id)
        for (const x of ids) opening ? naOpen.add(x) : naOpen.delete(x)
        renderSourceCards()
      }
    }
    const na = !k.known || !needed(k)
    card.classList.toggle('na', na && !naOpen.has(id))
    card.classList.toggle('na-merged-head', merged && i === 0)
    // 合併時第一張的標題也講兩件事（標題文字是 h2 裡編號後面那個文字節點）
    if (i === 0) {
      const h2 = card.querySelector(':scope > h2')
      const t = [...h2.childNodes].find(nd => nd.nodeType === 3 && nd.textContent.trim())
      // 原標題取中文原文（英文模式讀 textContent 會讀到英文，寫回去就切不回中文）
      if (t) { h2.dataset.title ??= srcText(t); t.textContent = merged ? '背景與原片字幕' : h2.dataset.title }
    }
    card.classList.toggle('hidden', merged && i > 0)
    note.classList.toggle('hidden', !na)
    note.querySelector('.hint').textContent = merged
      ? '背景與原片字幕：選了檔案再自動決定 —— 純音訊才有背景、影片才有原片字幕。'
      : k.known ? why : '選了檔案才知道用不用得到（純音訊才有背景、影片才有原片字幕）。'
    note.querySelector('button').textContent = naOpen.has(id) ? '收起 ▴' : (k.known ? '仍要設定 ▾' : '先設定 ▾')
  }
}

// ── 繪製 ──────────────────────────────────────────────────────────────
/* ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★「這份歌詞看起來是台語」的提醒 ★★（2026-09-29 使用者回報〈夢中的情話〉）║
 * ║                                                                          ║
 * ║ 語言維持「自動偵測」時，台語歌會用國語發音去對齊 —— 實測第一句被吸到      ║
 * ║ 前奏 0:11；改成台語後回到 0:33.74、低信心字少一半。自動偵測認不出台語，  ║
 * ║ 使用者又不知道要手動選。                                                  ║
 * ║ ★只提醒、不自動切★ 把國語歌誤判成台語的代價更大（整首改用台羅對齊）。    ║
 * ║ ★判準在後端一份★（lang_guess.taigi_markers），S5 的警告用同一支。         ║
 * ╚══════════════════════════════════════════════════════════════════════════╝ */
function taigiHintOn () {
  return S.taigiMarks.length > 0 && $('#language')?.value === 'auto'
}

/* 粵語的同一套提醒（2026-10-11）。★只有寫了口語字（例如「嘅」）的歌才抓得到★ ——
 * 粵語流行歌多半是書面中文，看字分不出來；判準只在後端一份（lang_guess.yue_markers）。 */
function yueHintOn () {
  return !taigiHintOn() && (S.yueMarks?.length ?? 0) > 0 && $('#language')?.value === 'auto'
}

/** 邊打邊問太頻繁 —— 停手 400ms 才問；內容沒變就不再問。 */
const NO_SINGER_MARKS = { markers: 0, labels: [], duet: false, raw: [] }

/** 選定那首歌的歌手 —— 後端拿來認「譚：」這種名字標記（§6.4.14）。 */
/** 歌詞有幾行（去掉空行）—— 已選清單上「✓ 已有歌詞（N 行）」用，0 ＝ 沒有。 */
function lyricLineCount (text) {
  return (text || '').split(/\r?\n/).filter(l => l.trim()).length
}

/** 批次時，已選清單裡某一首自己的歌詞框（2026-10-17 使用者看示意後定案）。
 *
 * ★打字時只更新資料、不 render()★ 重畫會把 textarea 換掉、游標跳走（metaRow 同一個道理）；
 *   離開框（blur）時才重畫一次，更新那一列的「已有歌詞」與開始按鈕。
 * 🧹 與「選歌詞檔」跟單首的貼上框同一套（cleanLyricsText、nativePick），聲部標記也一樣問後端。 */
function itemLyricsBox (p) {
  const box = document.createElement('div')
  box.className = 'pl-lyr'
  box.innerHTML = '<div class="row"><b>這一首的歌詞</b><span class="spacer"></span>'
    + '<button type="button" class="btn tiny" data-a="clean" title="去掉每一行裡的空白與標點符號（聲部標記會保留）">🧹 去空白與標點</button>'
    // ↩ 復原：只在剛清過、還沒再改的時候出現（p.lyrUndo）。★批次框每次重畫都是新的 textarea★，
    //   瀏覽器的 Ctrl＋Z 紀錄跟著沒了，所以要自己留一份清之前的原文（2026-10-18）
    + `<button type="button" class="btn tiny${p.lyrUndo != null ? '' : ' hidden'}" data-a="undo" title="回到按 🧹 之前的歌詞">↩ 復原</button>`
    + '<button type="button" class="btn tiny" data-a="file">選歌詞檔…</button></div>'
    + '<textarea rows="7" spellcheck="false" placeholder="一行一句，直接貼上這一首的歌詞（也支援帶時間戳的 LRC）"></textarea>'
    + '<span class="hint pl-sing"></span>'
    + '<div class="row" style="justify-content:flex-end"><button type="button" class="btn tiny" data-a="close">收起</button></div>'
  const ta = box.querySelector('textarea')
  ta.value = p.lyricsText || ''
  ta.setAttribute('aria-label', `《${p.meta?.title || p.name}》的歌詞`)
  const hint = box.querySelector('.pl-sing')
  const artist = () => p.meta?.artist || ''
  // 這一首的提醒：聲部標記、台語、字型畫不出來的字（2026-10-17 補上後兩項，與單首貼上框同一套判準）
  const showSinger = async () => {
    const t = ta.value.trim()
    if (!t) { hint.textContent = ''; return }
    const r = await askLyricsHints(t, artist())
    if (ta.value.trim() !== t) return            // 等回應時又改了內容，丟掉舊答案
    const msgs = []
    let warn = false
    const sm = r?.singer
    if (sm?.markers) {
      const labels = (sm.labels || []).slice(0, 5).map(x => `「${x}」`).join('、')
      warn ||= !(sm.duet && $('#autoSinger').checked)
      msgs.push(!$('#autoSinger').checked
        ? `⚠ 有聲部標記（${labels}），但「合唱歌曲自動標記聲部」沒有勾：標記會原樣出現在字幕上。`
        : sm.duet ? `✓ 找到聲部標記（${labels}）：會照標記分色，並把標記從字幕移除。`
        : `⚠ 只有一種聲部標記（${labels}）：標記會移除，但不會自動分色。`)
    }
    if (r?.taigi?.length && $('#language').value === 'auto') {
      warn = true
      msgs.push(`⚠ 看起來是台語歌（出現「${r.taigi.slice(0, 4).join('、')}」）：記得把「語言」改成「台語」，不然會對不準。`)
    }
    if (r?.glyphs) { warn = true; msgs.push(glyphHintText(r.glyphs)) }
    hint.className = 'hint pl-sing' + (warn ? ' warn' : '')
    hint.textContent = msgs.join('\n')
  }
  // 自己又改了內容 → 「↩ 復原」就不該再出現（不然一按會把剛打的字也蓋掉）
  ta.oninput = () => {
    p.lyricsText = ta.value
    if (p.lyrUndo != null) { p.lyrUndo = null; box.querySelector('[data-a="undo"]')?.classList.add('hidden') }
  }
  ta.onblur = () => { render() }
  box.addEventListener('click', async e => {
    const a = e.target.closest('[data-a]')?.dataset.a
    if (a === 'close') { p.lyrOpen = false; render() }
    if (a === 'clean') {
      const before = ta.value
      if (!before.trim()) { toast('這一首還沒貼歌詞', 'err'); return }
      const r = await askLyricsHints(before, artist())
      if (ta.value !== before) return              // 等回應時使用者又改了內容
      // 換內容走 replaceTextUndoable（框還在時 Ctrl＋Z 也能用），它觸發的 input 會清掉舊的 lyrUndo；
      // 之後再記下這次的原文、亮出「↩ 復原」
      replaceTextUndoable(ta, cleanLyricsText(before, r?.singer?.raw || []))
      p.lyricsText = ta.value
      showSinger()
      if (ta.value !== before) {
        p.lyrUndo = before
        box.querySelector('[data-a="undo"]')?.classList.remove('hidden')
        flashDone(ta)                               // 清到東西了：框閃一下綠光
        toast(`已清掉 ${before.length - ta.value.length} 個空白與標點（清錯了按「↩ 復原」）`, 'ok')
      } else toast('沒有找到要清掉的字元', '')
    }
    if (a === 'undo' && p.lyrUndo != null) {
      ta.value = p.lyricsText = p.lyrUndo
      p.lyrUndo = null
      box.querySelector('[data-a="undo"]')?.classList.add('hidden')
      showSinger()
      flashDone(ta)
    }
    if (a === 'file') {
      try {
        const [f] = await nativePick('file', 'lyrics', S.cwd)
        if (!f) return
        const r = await api(`/api/lyrics-file?path=${encodeURIComponent(f)}`)
        ta.value = p.lyricsText = r.text ?? ''
        render()
      } catch (err) { toast(`讀不到歌詞檔：${err.message}`, 'err') }
    }
  })
  showSinger()
  return box
}

function pickedArtist () {
  return (S.picked.length === 1 && S.picked[0].meta?.artist) || ''
}

/** 問後端這份歌詞的提醒（台語、重複標記、聲部標記）。失敗回 null。 */
async function askLyricsHints (text, artist = pickedArtist()) {
  try {
    // theme：後端用這個主題的字型檢查「畫不出來的字」（2026-10-17）
    return await api('/api/lyrics/lang-guess',
      { method: 'POST', body: { text, artist, theme: S.theme } })
  } catch { return null }    // 問不到就不提醒 —— 這只是建議，不能擋住製作
}

function scheduleLangGuess (text) {
  const t = (text || '').trim()
  // ★快取鍵要含歌手★ 歌手名字會影響「譚：」這種標記認不認得
  // 主題也要在鍵裡：換了主題（字型）就要重新檢查缺字（2026-10-17）
  const key = t ? `${pickedArtist()}\u0000${S.theme}\u0000${t}` : ''
  if (key === S.langGuessText) return
  S.langGuessText = key
  clearTimeout(S.langGuessTimer)
  if (!t) {
    S.taigiMarks = []; S.yueMarks = []; S.repeatMarks = []; S.singerMarks = NO_SINGER_MARKS
    S.glyphMissing = ''
    return
  }
  S.langGuessTimer = setTimeout(async () => {
    const r = await askLyricsHints(t)
    // ★回應回來時內容已經又改了，就丟掉★ 否則舊答案會蓋掉新內容的判斷
    if (key !== S.langGuessText) return
    S.taigiMarks = r?.taigi || []
    S.yueMarks = r?.yue || []
    S.repeatMarks = r?.repeat || []
    S.singerMarks = r?.singer || NO_SINGER_MARKS
    S.glyphMissing = r?.glyphs || ''
    render()
  }, 400)
}

function renderLangHint () {
  const el = $('#langHint')
  if (!el) return
  el.classList.toggle('hidden', !taigiHintOn() && !yueHintOn())
  if (yueHintOn()) {
    el.innerHTML = `⚠ 這份歌詞看起來是<b>粵語</b>（出現「${esc(S.yueMarks.slice(0, 6).join('、'))}」）。`
      + '建議改成粵語（AI 聽寫會用粵語辨識，對齊也會多試一次粵拼）。 '
      + '<button class="btn tiny" type="button" id="langToYue">改成粵語</button>'
    $('#langToYue').onclick = () => { $('#language').value = 'yue'; touch('language'); render() }
    return
  }
  if (!taigiHintOn()) return
  el.innerHTML = `⚠ 這份歌詞看起來是<b>台語</b>（出現「${esc(S.taigiMarks.slice(0, 6).join('、'))}」）。`
    + '請改成台語，否則歌詞會對不準。 '
    + '<button class="btn tiny" type="button" id="langToNan">改成台語</button>'
  $('#langToNan').onclick = () => { $('#language').value = 'nan'; touch('language'); render() }
}

/** 貼上的歌詞裡有重複標記時的提醒（2026-09-30）。★只提醒、不自動展開★ ——
 *  「×2」是重複哪幾行、從哪裡開始只有使用者知道，猜錯會在畫面上多出沒唱的歌詞。 */
function renderRepeatHint () {
  const el = $('#repeatHint')
  if (!el) return
  const on = S.repeatMarks.length > 0 && !$('#pasteWrap').classList.contains('hidden')
  el.classList.toggle('hidden', !on)
  if (!on) return
  el.innerHTML = '⚠ 歌詞裡有<b>重複標記</b>（'
    + S.repeatMarks.slice(0, 3).map(m => `「${esc(m)}」`).join('、') + '）。'
    + '請把重複段落<b>照實際演唱寫完整</b>並刪掉標記，否則附近幾行會對不準。'
}

/** 貼上的歌詞裡有聲部標記時，講清楚會怎麼處理（2026-10-01，§6.4.14）。
 *  ★勾了就說「會怎麼做」，沒勾就提醒可以勾★ 判準在後端（singer_marks.summary）。 */
/** 貼上框的「字型畫不出來」提醒（2026-10-17）。文字與批次每首的框共用 glyphHintText。 */
function renderPasteGlyphHint () {
  const el = $('#pasteGlyphHint')
  if (!el) return
  const on = !!S.glyphMissing && !$('#pasteWrap').classList.contains('hidden')
  el.classList.toggle('hidden', !on)
  if (on) el.textContent = glyphHintText(S.glyphMissing)
}

/** 缺字提醒的句子：符號跟字分開講（符號多半是複製時帶進來的，該清掉；字才需要換字型）。 */
function glyphHintText (missing) {
  const chars = [...missing]
  const syms = chars.filter(c => !/[\p{L}\p{N}]/u.test(c))
  const words = chars.filter(c => /[\p{L}\p{N}]/u.test(c))
  const out = []
  if (syms.length) {
    out.push(`⚠ 有 ${syms.length} 個符號目前的字幕字型畫不出來：${syms.join(' ')}（字幕上會變成方框）。`
      + '多半是從網頁複製時帶進來的，按「🧹 去空白與標點」就會清掉。')
  }
  if (words.length) {
    out.push(`⚠ 有 ${words.length} 個字目前的字幕字型沒有：${words.slice(0, 12).join(' ')}`
      + '（會改用別的字型畫，看起來不一樣）。可以在「字幕樣式」換一個主題，或到樣式設定頁換字型。')
  }
  return out.join('\n')
}

function renderSingerHint () {
  const el = $('#singerHint')
  if (!el) return
  const sm = S.singerMarks
  const on = sm.markers > 0 && !$('#pasteWrap').classList.contains('hidden')
  el.classList.toggle('hidden', !on)
  if (!on) return
  const labels = sm.labels.slice(0, 5).map(x => `「${esc(x)}」`).join('、')
  const auto = $('#autoSinger').checked
  el.classList.toggle('warn', !auto || !sm.duet)
  if (!auto) {
    el.innerHTML = `⚠ 歌詞裡有<b>聲部標記</b>（${labels}），但「合唱歌曲自動標記聲部」沒有勾：`
      + '標記會原樣出現在字幕上。'
  } else if (!sm.duet) {
    el.innerHTML = `⚠ 歌詞裡只有一種聲部標記（${labels}），分不出其他句是誰唱的：`
      + '標記會從字幕移除，但不會自動分色。'
  } else {
    el.innerHTML = `✓ 找到聲部標記（${labels}）：會照標記把男聲、女聲、合唱分色，`
      + '並把標記從字幕移除。'
  }
}

function render () {
  // ★單首 ⇄ 批次切換時，歌詞跟著搬★（2026-10-17 全面檢查時發現）單首用卡片裡的大貼上框、批次用每一首
  //   自己的框。不搬的話：單首貼好歌詞再加第二首，原本那首變成「缺歌詞」；批次刪到剩一首，
  //   那首自己貼的歌詞反而不會被用。只在「完整 KTV＋自備歌詞」、而且目的地是空的時候搬，不覆蓋任何東西。
  const nowBatch = S.picked.length > 1
  if (S.mode === 'full' && S.lyricsSource === 'manual' && S.wasBatch !== undefined && nowBatch !== S.wasBatch) {
    const paste = $('#lyricsPaste')
    const first = S.picked[0]
    if (nowBatch && paste?.value.trim() && first && !lyricLineCount(first.lyricsText)) {
      first.lyricsText = paste.value
      paste.value = ''
      touch('lyrics_text')
    } else if (!nowBatch && first && lyricLineCount(first.lyricsText) && paste && !paste.value.trim()) {
      paste.value = first.lyricsText
      first.lyricsText = ''
      touch('lyrics_text')
    }
  }
  S.wasBatch = nowBatch

  // 已選檔案
  const box = $('#picked')
  box.innerHTML = ''
  for (const p of S.picked) {
    const d = document.createElement('div')
    d.className = 'item'
    const needLyrics = S.mode === 'full' && S.lyricsSource === 'manual'
    const batch = S.picked.length > 1
    const own = S.picked.length <= 1
      && ($('#lyricsPaste')?.value.trim() || S.lyricsFile)
    const lines = lyricLineCount(p.lyricsText)
    const lyr = !needLyrics ? ''
      : own ? `<span class="lyr" style="color:var(--ok)">已提供歌詞</span>`
      : batch && lines ? `<span class="lyr" style="color:var(--ok-ink)">✓ 已有歌詞（${lines} 行）</span>`
      : batch && p.isUrl ? `<span class="lyr" style="color:var(--err-ink)">⚠ 缺歌詞</span>`
      : p.isUrl ? `<span class="lyr" style="color:var(--err)">連結無法配歌詞檔</span>`
      : p.lyrics ? `<span class="lyr" style="color:var(--ok)">${p.lyrics}</span>`
                 : `<span class="lyr" style="color:var(--err)">缺歌詞檔</span>`
    // ★做過的歌標出來★（2026-09-25）一次選好幾首時表單只有一份，這個標記
    //   讓使用者知道哪幾首會沿用自己原本的設定（只換這頁改過的欄位）。
    const done = p.existing
      ? `<span class="done-chip" title="${esc(`已經做過（工作區：${p.existing.song_id}）`
          + '：送出後沿用它原本的設定，只換你在這頁改過的欄位')}">做過</span>`
      : ''
    d.innerHTML = `<span class="name" title="${esc(p.path)}">${p.isUrl ? '🔗 ' : ''}${esc(p.name)}</span>${done}${heightChip(p)}${lyr}`
    // ★批次時每一首各自貼歌詞★（2026-10-17 使用者要求）卡片裡那個共用的貼上框只給單首用
    if (needLyrics && batch) {
      const b = document.createElement('button')
      b.type = 'button'; b.className = 'lyr-toggle'
      b.textContent = p.lyrOpen ? '📝 收起歌詞' : (lines || p.lyrics ? '📝 改歌詞' : '📝 貼歌詞')
      // lyrJustOpened：只有剛按開的那一次播展開動畫（清單每次重畫都會重新插入這個框）
      b.onclick = () => { p.lyrOpen = !p.lyrOpen; p.lyrJustOpened = p.lyrOpen; render() }
      d.appendChild(b)
    }
    const x = document.createElement('button')
    x.textContent = '✕'; x.title = '移除'
    x.onclick = () => { S.picked = S.picked.filter(y => y !== p); render(); syncFormSource() }
    d.appendChild(x)
    d.insertAdjacentHTML('beforeend', metaRow(p))
    if (needLyrics && batch && p.lyrOpen) {
      const lb = itemLyricsBox(p)
      if (p.lyrJustOpened) { lb.classList.add('enter'); p.lyrJustOpened = false }
      d.appendChild(lb)
    }
    // ★輸入時只更新資料，絕對不要 render()★ 重繪會把 <input> 整個換掉，
    //   游標當場跳走 —— 打第二個字就得重新點一次。
    d.querySelectorAll('.meta-inline input').forEach(inp => {
      inp.oninput = () => { if (p.meta) p.meta[inp.dataset.k] = inp.value }
    })
    const swap = d.querySelector('.meta-inline button[data-swap]')
    if (swap) {
      swap.onclick = () => {
        const a = d.querySelector('input[data-k="artist"]')
        const t = d.querySelector('input[data-k="title"]')
        ;[a.value, t.value] = [t.value, a.value]
        if (p.meta) { p.meta.artist = a.value; p.meta.title = t.value }
      }
    }
    box.appendChild(d)
  }

  const n = S.picked.length
  const urls = S.picked.filter(p => p.isUrl).length
  const missing = S.picked.filter(p => !p.lyrics && !p.isUrl).length
  const manual = S.mode === 'full' && S.lyricsSource === 'manual'
  $('#pickedHint').textContent = n
    ? `已選 ${n} 個項目${urls ? `（含 ${urls} 個線上連結）` : ''}。`
    : '尚未選擇任何檔案。'
  // 下載畫質的說明看模式與解析度（模式一＋1080p 以上要警告），放在 render 裡
  //   切模式、帶入做過的歌的設定時都會跟著更新
  renderDlQualityHint()

  // 模式一時隱藏歌詞相關區塊（§7.2）
  document.querySelectorAll('.mode-full').forEach(el =>
    el.classList.toggle('hidden', S.mode !== 'full'))
  // ★藏完才能編號★ 順序反過來的話，剛被藏起來的區塊還會佔掉一個號碼。
  renumberCards()
  // 背景／原片字幕：依已選的來源收成一行或攤開（收起來的照樣有編號 —— 它還在）
  renderSourceCards()

  // ★AI 模型的後兩項只有模式二用得到★ 模式一不跑 S5–S7，「語音辨識」與
  //   「歌詞對齊」選了也不會生效。這一區搬到第 4 塊之後更顯眼，不停用的話
  //   很容易讓人以為調了有用（2026-09-15）。
  //   ★只停用、不清空★ 切回完整模式時，使用者原本挑的模型要還在。
  const lyricsOff = S.mode !== 'full'
  for (const field of $$('.lyrics-model')) {
    field.classList.toggle('off', lyricsOff)
    const sel = field.querySelector('select')
    if (sel) sel.disabled = lyricsOff
  }
  $('#fastModelNote')?.classList.toggle('hidden', !lyricsOff)

  // ── 原片字幕：說明隨選項變，並在模式一提醒速度代價 ──────────────
  //   ★這個提醒不能省★ 模式一的賣點是「⚡ 極速」，而它靠的是視訊直通
  //   （`-c:v copy`）。一旦要模糊原片字幕就必須重新編碼，實測從 1 秒
  //   變成 60 秒以上 —— 使用者有權在按下去之前就知道這件事。
  const HARDSUB_HINT = {
    keep: '原樣保留（原片沒有燒死的字時選這個）。',
    band: '只模糊底部字幕帶，<b>多數 MV 建議</b>。範圍與強度在「樣式設定」頁調。',
    full: '整格模糊，像傳統 KTV 的朦朧背景。',
    // ★這一頁沒有 region 的按鈕★（自訂框只在樣式設定頁拖）—— 但帶入做過的歌
    //   時可能就是它（2026-09-25）。三顆按鈕都沒按下去，要講清楚為什麼。
    region: '這首用的是<b>自訂模糊區域</b>（在「樣式設定」頁設定），不動就會沿用。',
  }
  const hint = $('#hardsubHint')
  if (hint) {
    const base = '遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。<br>'
    const slow = S.mode !== 'full' && S.hardsub !== 'keep'
      ? '<br>⚠️ 極速模式選了模糊要重新壓畫面，會從幾秒變成一分鐘以上。'
      : ''
    hint.innerHTML = base + (HARDSUB_HINT[S.hardsub] || '') + slow
  }

  // 檔位預估
  const info = PROFILE_INFO[S.profile]
  // ★「自動」在沒有顯示卡的電腦上就是用 CPU★（2026-12-21 筆電實測）原本照顯示卡的速度估，
  //   畫面寫 2 分鐘、實際要 19 分鐘。S.noGpu 由 /api/system 填（見 init）。
  const cpu = S.device === 'cpu' || (S.device === 'auto' && S.noGpu)
  const secs = info[S.mode] * Math.max(n, 1)
  // 直接把倍率乘上去，不要含糊帶過（倍率的來源見 PROFILE_INFO）
  $('#estimate').innerHTML = cpu
    ? `預估耗時 <b>約 ${fmtDuration(secs * info.cpuX)}</b>　顯示卡記憶體 <b>不使用</b>`
      + `　<span class="hint">（CPU，約 ${info.cpuX} 倍）</span>`
    : `預估耗時 <b>${fmtDuration(secs)}</b>　顯示卡記憶體 <b>最多 ${info.vram}</b>`
      + (n > 1 ? `　<span class="hint">（${n} 首合計）</span>` : '')

  // 三個模型攤開來寫 —— 檔位不是只換人聲分離
  // ★選了台語，這一區就不能再顯示 Whisper★ 台語會強制換掉語音辨識模型，
  //   但這件事原本只寫在**摺疊起來**的「4 AI 模型（進階）」裡。使用者選完
  //   台語回到檔位這一區，看到的還是「Whisper large-v3-turbo」—— 一個根本
  //   不會被用到的模型名，而畫面上沒有任何跡象說它會被換掉。
  const lang = $('#language')?.value ?? 'auto'
  const models = info.models.map(([k, v, warn]) =>
    (k === '語音辨識' && lang === 'nan' && S.nanAsr)
      ? [k, `${S.nanAsr}　（台語強制，不受檔位影響）`, true]
      : [k, v, warn])
  $('#profileModels').innerHTML = models.map(([k, v, warn]) =>
    `<tr><td>${k}</td><td class="${warn ? 'warn' : ''}">${v}</td></tr>`).join('')
  $('#profileHint').textContent = info.note
  $('#profileHint').className = S.profile === 'flagship' ? 'hint warn' : 'hint'

  const dh = $('#deviceHint')
  if (S.device === 'cpu') {
    // ★倍率是實測值、跟著檔位變★ 猜出來的數字會讓使用者放棄一個其實堪用的選項。
    dh.className = 'hint warn'
    dh.textContent = `不佔顯示卡，但約慢 ${info.cpuX} 倍。適合顯示卡記憶體不夠、或想同時用顯示卡做別的事。`
  } else if (S.device === 'cuda') {
    dh.className = 'hint'
    dh.textContent = '沒有 NVIDIA 顯示卡時直接報錯，不會改用 CPU。'
  } else if (cpu) {
    dh.className = 'hint'
    dh.textContent = `這台電腦沒有 NVIDIA 顯示卡，會用 CPU，約慢 ${info.cpuX} 倍。`
  } else {
    dh.className = 'hint'
    dh.textContent = '有 GPU 就用 GPU，沒有就用 CPU。'
  }

  // 歌詞來源提示
  $('#lyricsHint').className = 'hint'
  if (S.lyricsSource === 'auto') {
    $('#lyricsHint').textContent =
      '線上搜尋歌詞；查不到時改用 AI 聽寫。'
  } else if (S.lyricsSource === 'manual' && n > 1) {
    $('#lyricsHint').innerHTML =
      '<b>批次：每一首在上面的清單裡各自貼歌詞</b>（按那一首的「📝 貼歌詞」）；'
      + '本機檔案有同名歌詞檔的會自動配好。全部都有歌詞才能開始。'
  } else if (S.lyricsSource === 'manual') {
    $('#lyricsHint').innerHTML =
      '歌詞檔與媒體檔<b>同名、同資料夾</b>就會自動配對；<b>.lrc 最準</b>（.lrc ▸ .srt ▸ .txt）。'
  } else {
    $('#lyricsHint').textContent =
      'AI 聽寫人聲產生歌詞；約每十行錯一個字，可到時間軸頁修正。'
  }

  // 貼上區只在「自備歌詞檔」時出現，且只對單首有意義 ——
  // 批次時每首各有各的歌詞，一個共用的框只會讓人誤以為可以整批套用
  const pasteOK = manual && n <= 1
  $('#pasteWrap').classList.toggle('hidden', !pasteOK)
  const pasted = pasteOK && $('#lyricsPaste').value.trim().length > 0
  // 台語提醒：只看貼上框（其他歌詞來源在製作前看不到，由 S5 跑完後的警告補上）。
  // ★要排在 pasteHint 之前★ 框被清空時它會當場清掉舊的判斷，下面那行指路才不會殘留
  scheduleLangGuess(pasteOK ? $('#lyricsPaste').value : '')
  renderLangHint()
  renderRepeatHint()
  renderSingerHint()
  renderPasteGlyphHint()
  // ★AI 聽寫時也要留著★（2026-10-01）它的歌詞不會有「男：」標記，但「這首是
  //   合唱歌：依聲音判斷」照樣適用 —— 原本整塊收起來，那個子選項就找不到了。
  //   子選項跟著總開關：總開關關掉時它沒有作用，鎖起來免得誤以為還會跑
  $('#singerFromAudio').disabled = !$('#autoSinger').checked
  if (pasteOK) {
    $('#pasteHint').innerHTML = (S.lyricsFile
      ? `已選歌詞檔：<b>${S.lyricsFile.split(/[\\/]/).pop()}</b>。貼了內容則以貼上的為準。`
      : '留空則使用<b>同名歌詞檔</b>。貼了內容就以貼上的為準。')
      // 語言區在另一欄，貼歌詞的當下不一定看得到 —— 這裡指一下路
      + (taigiHintOn() ? '<br><span class="hint warn">⚠ 看起來是台語歌 —— 見「語言」區的提醒。</span>' : '')
  }

  // 執行按鈕
  const isBatch = n > 1
  // 批次：每一首要嘛自己貼了歌詞、要嘛配到同名歌詞檔（線上連結只能貼）
  const lackItems = isBatch && manual
    ? S.picked.filter(p => !lyricLineCount(p.lyricsText) && !p.lyrics) : []
  const urlBlocked = manual && !isBatch && urls > 0 && !pasted
  // 貼了歌詞或手選了檔案，就不需要同名歌詞檔
  const haveLyrics = pasted || !!S.lyricsFile
  const blocked = isBatch ? lackItems.length > 0
    : manual && !haveLyrics && (missing > 0 || urlBlocked)
  // ★已經送出的那一批，不能再按一次★（2026-10-16 使用者回報）送出後已選清單照樣留著（看得到在做哪幾首），
  //   按鈕卻又亮成「開始製作」—— 看起來像還沒開始，按下去會把同一首再送一次。
  //   清單跟送出時一樣、而且佇列裡還有在跑或排隊的 → 鎖住並講清楚；換了歌就變成「加入佇列」。
  const busy = busyTickets().length > 0
  const sent = n > 0 && busy && S.sentSig === pickedSig()
  $('#start').disabled = !n || blocked || sent
  $('#start').textContent = sent ? '製作中…'
    : busy ? (n > 1 ? `加入佇列（${n} 首）` : '加入佇列')
    : (n > 1 ? `批次製作（${n} 首）` : '開始製作')
  // ★正在看某一首做過的歌、又還沒選新歌時，不顯示「開始製作」★（2026-10-17，impeccable critique P1）
  //   原本同一個畫面同時有停用的「開始製作（請先選擇至少一個檔案）」和進度區可以按的「產生成品」，
  //   新手不知道該按哪一顆。這時這首歌的下一步在進度區（產生成品／重壓…），「開始製作」是做新歌用的 ——
  //   收起來，只留一行講清楚兩條路。一選了新歌就回來。
  const viewing = !n && S.formSource && S.formSource.via !== 'picked'
  $('#start').classList.toggle('hidden', !!viewing)
  $('#startHint').className = blocked ? 'hint err' : 'hint'
  $('#startHint').textContent = viewing
    ? `現在看的是〈${S.formSource.title || S.formSource.song_id}〉：它的下一步在下面的「進度」。要做別首歌，在左邊選檔案或貼連結。`
    : !n ? (busy ? '要再排一首：在左邊選歌，選好按「加入佇列」，會排在目前這首之後。' : '請先選擇至少一個檔案。')
    : lackItems.length ? `還有 ${lackItems.length} 首缺歌詞：`
        + lackItems.slice(0, 3).map(p => `《${p.meta?.title || p.name}》`).join('、')
        + (lackItems.length > 3 ? ' 等' : '') + '。按那一首的「📝 貼歌詞」。'
    : urlBlocked ? `有 ${urls} 個線上連結 —— 連結沒有同名歌詞檔可配，請貼上歌詞，或改用「自動線上搜尋」／「AI 聽寫」。`
    : missing ? `有 ${missing} 個檔案找不到同名歌詞檔。請補上，或改用「自動線上搜尋」／「AI 聽寫」。`
    : sent ? '這幾首已經送出，正在製作。要再排一首：按進度區的「＋ 再排一首」。'
    : busy ? '目前有歌在製作，按下去會排在它後面。'
    : ''

  // 表單上方「目前是誰的設定」那一列（已選清單的「做過」數字也在這裡更新）
  renderFormSource()
  // 進階設定收起來時的那一行摘要（帶入做過的歌、切模式都會走到這裡）
  renderAdvSummary()
  // 預覽區空狀態：極速雙音軌不畫字幕示範（只在空狀態顯示著時重畫）
  renderEmptyStage({ onlyIfShown: true })
}

// ── AI 模型選單（§7.2 第 4 區塊）──────────────────────────────────────
/* ★三類模型都讓使用者自由搭配★ 但選單裡要把該知道的都標出來，不然
 * 「自由選擇」等於「隨便亂猜」：
 *   · 哪個是哪個檔位的預設（＝推薦）
 *   · 實測耗時與 SDR（有的話）
 *   · **尚未實作的會自動降級** —— 不標的話使用者選了 MFA，跑完才發現
 *     用的是別的對齊器，會以為工具騙人 */

function fillModelSelect (sel, rows, kind) {
  const el = $(sel)
  if (!el) return
  el.innerHTML = '<option value="">跟隨檔位（推薦）</option>'
  for (const m of rows) {
    const o = document.createElement('option')
    o.value = m.id
    const bits = []
    if (m.profiles?.length) {
      bits.push(m.profiles.map(p => PROFILE_LABEL[p] ?? p).join('／') + '檔預設')
    }
    // 設定頁「＋ 新增模型」加進來的：沒有本專案的實測數據，標出來讓人知道
    if (m.user) bits.push('自訂')
    if (m.sdr) bits.push(`SDR ${m.sdr}`)
    const t = m.measured?.separate_s ?? m.measured?.align_s
    if (t) bits.push(`實測 ${Math.round(t)} 秒`)
    if (!m.implemented) bits.push('尚未實作，會自動降級')
    // ★沒下載的要標出來★ 選了照樣能跑（執行時會自動下載），但那是幾 GB
    //   的等待夾在製作過程中間，使用者有權先知道（2026-09-11 回報：
    //   「模型還沒下載，為何這裡可以選？」）。
    // ★沒裝好的可選對齊器★（navi0105）權重要另外跑腳本下載，
    //   不會「首次使用時自動下載」—— 選了會在 S6 降級回 ctc，所以要先講。
    if (m.unavailable) bits.push('⚠ 還沒安裝，會改用 ctc')
    else if (m.downloadable && !m.installed) bits.push('⬇ 尚未下載，首次使用時會自動下載')
    o.textContent = m.display_name + (bits.length ? `　—　${bits.join('・')}` : '')
    o.disabled = false          // 未實作的仍可選，只是會降級並提示
    if (!m.implemented || m.unavailable || (m.downloadable && !m.installed)) {
      o.style.color = 'var(--muted)'
    }
    el.appendChild(o)
  }
  el.onchange = () => {
    const m = rows.find(x => x.id === el.value)
    const hint = $(`${sel}Hint`)
    if (!hint) return
    if (!m) { hint.textContent = ''; hint.className = 'hint'; return }
    // ★🎹 打點對齊不是另一個模型，是另一種流程★（§6.4.18）
    //   人聲分離、取得歌詞之後，做好預覽底片就**停在逐字對齊之前**（批次也一樣），
    //   等使用者去打點；按「完成打點」才由 AI 依打點對齊、產生字幕。
    //   這些都要在按下「開始製作」之前講清楚。
    if (kind === 'aligner' && m.id === 'tap') {
      hint.className = 'hint'
      hint.innerHTML = '🎹 做好預覽後會<b>停下來等你打點</b>（在「字幕時間軸」頁）：'
        + '<ul class="hint tips">'
        + '<li><b>逐句</b>：每句開頭敲一下，字交給 AI 對齊</li>'
        + '<li><b>逐字</b>：每個字都敲，直接用你打的時間</li>'
        + '<li>第一次用先按「🎯 校準」</li>'
        + '</ul>'
      return
    }
    if (!m.implemented) {
      hint.className = 'hint warn'
      hint.textContent = `${m.display_name} 尚未實作，執行時會自動降級為同類可用的模型並提示。`
    } else if (m.unavailable) {
      hint.className = 'hint warn'
      hint.textContent = `${m.display_name} 目前無法使用：${m.unavailable}。` +
        '照樣可以選，執行時會改用 ctc 並提示。'
    } else if (m.languages?.length === 1 && m.languages[0] === 'zh') {
      hint.className = 'hint'
      hint.textContent = '只用在國語歌：台語或其他語言的歌會自動改用 ctc（台語走台羅）。' +
        (m.license ? `授權：${m.license}` : '')
    } else {
      hint.className = 'hint'
      hint.textContent = m.license ? `授權：${m.license}` : ''
    }
  }
}

/** 「伴奏」那一排的說明：講清楚選的是什麼；選了保留但模型還沒下載時當場講。 */
function renderKeepBackingHint () {
  const h = $('#keepBackingHint')
  if (!h) return
  const on = S.keepBacking === 'on'
  h.classList.toggle('warn', on && S.backingModelMissing)
  h.textContent = !on
    ? '伴奏裡沒有任何人聲（與以前相同）'
    : S.backingModelMissing
      ? '⚠ 模型還沒下載：請先到「設定」頁「主唱／和聲分離」下載（約 900 MB），否則這次照不保留做'
      : '只拿掉主唱、留著和聲；模型偶爾會把主唱也分進和聲（多人合唱、疊唱），製作時會警告'
}

async function loadModels () {
  try {
    const m = await api('/api/models')
    fillModelSelect('#separatorModel', m.separator, 'separator')
    fillModelSelect('#asrModel', m.asr, 'asr')
    fillModelSelect('#alignerModel', m.aligner, 'aligner')
    // ★「這首是合唱歌」要的兩個模型還沒下載時，當場講★（§6.4.15）
    //   不講的話要做完一首、在警告裡才知道這次沒分色。判斷依據是後端登錄表，
    //   這裡只看 installed，不另抄一份模型清單
    const voice = m.voice ?? []
    const missing = voice.filter(x => !x.installed).length
    const vh = $('#singerFromAudioHint')
    if (vh && voice.length && missing) {
      vh.classList.add('warn')
      vh.textContent = `⚠ 模型還沒下載：請先到「設定」頁「聲部判斷」下載（約 1 GB）`
    }
    // ★主唱／和聲分離模型還沒下載時，兩個勾選框旁當場講★（同上，只看 installed）
    const bv = m.backing ?? []
    if (bv.length && bv.some(x => !x.installed)) {
      S.backingModelMissing = true
      renderKeepBackingHint()
      for (const id of ['#alignOnLeadHint']) {
        const h = $(id)
        if (!h) continue
        h.classList.add('warn')
        h.textContent = '⚠ 模型還沒下載：請先到「設定」頁「主唱／和聲分離」下載（約 900 MB）'
      }
    }
    const nan = m.language_overrides?.nan?.asr
    if (nan) {
      // ★給使用者看的是名字，不是設定檔的 key★ `breeze_asr_26` 夾在
      //   「Mel-Band RoFormer」「ctc-forced-aligner」中間會很突兀。
      //   display_name 的括號裡是給模型清單用的補充說明，這裡只取前半段。
      const info = m.asr?.find(x => x.key === nan)
      S.nanAsr = info?.display_name?.split('（')[0] || nan
      const h = $('#asrModelHint')
      if (h) h.textContent = `語言選「台語」時一律強制使用 ${S.nanAsr}，不受此選單影響。`
      render()   // 模型清單是非同步載入的，拿到之後檔位那一區要重畫一次
    }
  } catch (e) { toast(`模型清單載入失敗：${e.message}`, 'err') }
}

// ── 啟動 ──────────────────────────────────────────────────────────────
async function init () {
  initTheme()
  initIconLabels()   // 只有圖示的按鈕補上無障礙名稱（取自 title）
  initJobWatch()
  // 伺服器重開前沒做完的歌：問要不要接著做（見 common.js）。不 await —— 不擋住頁面載入
  initRestoreBanner()
  // 環境缺了擋住製作的東西（ffmpeg、字幕預覽元件）才出一行提示。不 await
  initEnvLine($('#envLine'))
  setupStageFullscreen()   // 預覽舞台的全螢幕（連同全螢幕時的音軌切換列）
  wireAdvGroup()           // 進階設定：記住展開狀態、改了就更新摘要
  wireLeaveGuard()         // 有沒送出的歌或歌詞時，離開前問一聲
  // ★分段按鈕的回呼只在使用者點擊時觸發★ 程式帶入設定走 segSet()，
  //   不經過這裡 —— 所以在這裡記 touch 就等於「使用者親手改的」。
  segment('#mode', v => { S.mode = v; touch('mode'); render() })
  segment('#profile', v => { S.profile = v; touch('profile'); render() })
  segment('#lyricsSource', v => { S.lyricsSource = v; touch('lyrics_source'); render() })
  segment('#device', v => { S.device = v; touch('device'); render() })
  segment('#keepBacking', v => { S.keepBacking = v; touch('keep_backing'); renderKeepBackingHint() })
  renderKeepBackingHint()
  segment('#hardsub', v => { S.hardsub = v; touch('hardsub'); render() })
  segment('#background', v => {
    S.background = v
    touch('background')
    $('#bgCustomWrap').classList.toggle('hidden', v !== 'custom')
    renderBgCoverHint()
    renderBgSummary()
  })
  $('#showCover').addEventListener('change', () => {
    touch('show_cover')
    refreshBgThumbs()
  })
  // ★語言原本沒有綁任何事件★ 只在送出時讀 .value，所以切到台語時畫面
  //   完全沒反應 —— 連「語音辨識會被換掉」都看不出來。
  $('#language').onchange = () => { touch('language'); render() }
  // 其餘的下拉選單與勾選框：只記「動過」，本來的行為（例如音軌順序記進偏好、
  // 模型選單的提示）各自掛在 onchange 屬性上，互不干擾。
  // ★change 事件只在使用者操作時觸發★ 程式設 .value／.checked 不會觸發。
  const watch = (sel, field, ev = 'change') => $(sel)?.addEventListener(ev, () => touch(field))
  watch('#countdown', 'countdown')
  watch('#infocard', 'infocard')
  watch('#autoSinger', 'auto_singer')
  watch('#singerFromAudio', 'singer_from_audio')
  watch('#alignOnLead', 'align_on_lead')
  $('#autoSinger').addEventListener('change', () => { renderSingerHint(); render() })
  watch('#dualLine', 'dual_line')
  watch('#container', 'container')
  watch('#trackOrder', 'track_order')
  watch('#dlQuality', 'download_quality')
  segment('#dlKind', v => { S.downloadKind = v; touch('download_kind'); render() })
  $('#dlQuality').addEventListener('change', () => { renderDlQualityHint(); render() })
  watch('#resolution', 'resolution')
  $('#resolution').addEventListener('change', renderDlQualityHint)
  watch('#separatorModel', 'separator_model')
  watch('#asrModel', 'asr_model')
  watch('#alignerModel', 'aligner_model')
  watch('#outputDir', 'output_dir', 'input')
  for (const sel of ['#exLrc', '#exAss', '#exMp3']) watch(sel, 'extras')
  $('#fsDefaults').onclick = () => {
    // ★改用我的預設值：只對「這一首」生效★ 記在 defaultsFor 而不是把每個
    //   欄位都標成動過 —— 後者會讓之後選的每一首做過的歌都帶不進自己的設定，
    //   一路被這一頁的預設值蓋掉。
    if (!S.formSource) return
    S.defaultsFor = S.formSource.song_id
    S.touched.clear()
    applyForm(S.formDefaults, { force: true })
  }
  $('#fsDiscard').onclick = () => {
    S.touched.clear()
    S.defaultsFor = null
    const src = S.formSource
    applyForm(src ? specToForm(src.spec) : S.formDefaults, { force: true })
  }
  $('#fsReuse').onclick = reuseSource
  $('#fsRestore').onclick = restorePicked
  const prefsReady = Promise.all([wireTrackOrder(), wireDownloadQuality()])

  // 原生對話框（#2 #4 #6）
  $('#pickFiles').onclick = () => pickNativeFiles('files')
  $('#pickFolder').onclick = () => pickNativeFiles('dir')
  $('#pickBg').onclick = async () => {
    try {
      const [p] = await nativePick('file', 'background')
      if (p) { $('#bgCustom').value = p; touch('background'); renderBgSummary(); toast('已選擇背景檔案', 'ok') }
    } catch (e) { toast(`開啟選擇視窗失敗：${e.message}`, 'err') }
  }
  $('#pickOut').onclick = async () => {
    try {
      const [p] = await nativePick('dir', 'any', $('#outputDir').value)
      if (p) { $('#outputDir').value = p; touch('output_dir'); toast('已選擇輸出資料夾', 'ok') }
    } catch (e) { toast(`開啟選擇視窗失敗：${e.message}`, 'err') }
  }
  // 貼上歌詞：邊打邊更新提示與按鈕狀態
  $('#lyricsPaste').oninput = () => { touch('lyrics_text'); render() }
  $('#cleanLyrics').onclick = async () => {
    const ta = $('#lyricsPaste')
    if (!ta?.value.trim()) { toast('貼上框是空的，沒有東西可以整理', 'err'); return }
    const before = ta.value
    // ★聲部標記要保住★（2026-10-01）「男：」「(女)」的冒號與括號都是標點，
    //   不保護就會變成「男」黏在歌詞前面，認不出是標記。哪些是標記由後端判斷，
    //   這裡只照它回的原文保護；問不到就照舊全部清（與改版前相同）。
    const r = await askLyricsHints(before)
    if (ta.value !== before) return          // 等回應時使用者又改了內容
    // ★清錯了要救得回來★（2026-10-18）用 replaceTextUndoable 換內容，Ctrl＋Z 一次回到原文；
    //   它會觸發 input 事件 → 上面的 oninput 已經做了 touch＋render
    const undoable = replaceTextUndoable(ta, cleanLyricsText(before, r?.singer?.raw || []))
    const n = before.length - ta.value.length
    if (n > 0) flashDone(ta)                  // 清到東西了：框閃一下綠光
    toast(n > 0 ? `已清掉 ${n} 個空白與標點${undoable ? '（清錯了按 Ctrl＋Z 復原）' : ''}` : '沒有找到要清掉的字元',
      n > 0 ? 'ok' : '')
  }

  $('#pickLyricsFile').onclick = async () => {
    try {
      const [f] = await nativePick('file', 'lyrics', S.cwd)
      if (!f) return                                   // 使用者按了取消
      const ta = $('#lyricsPaste')

      // ★選了檔就把內容帶進貼上框★（2026-09-18 使用者要求）
      //   原本只顯示檔名，看不到裡面是什麼 —— 而歌詞檔常有多餘的空行、
      //   標題行，或根本選錯檔。帶進來之後，送出前就能確認與修改。
      //   ★.lrc 的時間戳不會因此丟掉★ 後端 ManualProvider 收 raw_text 時
      //   仍會看內容開頭有沒有 `[`，有就照 LRC 解析（見 manual.py）。
      if (ta?.value.trim()
          && !confirm(tr('貼上框裡已經有內容，要用這份歌詞檔覆蓋嗎？'))) {
        return
      }

      S.lyricsFile = f
      touch('lyrics_file')
      try {
        const r = await api(`/api/lyrics-file?path=${encodeURIComponent(f)}`)
        if (ta) ta.value = r.text
        const n = r.text.split('\n').filter(l => l.trim()).length
        toast(`已載入「${r.name}」（${n} 行），可以直接在下面修改`, 'ok')
      } catch (e) {
        // 讀不出來不該擋住流程 —— 檔案仍然選上了，送出時後端會再讀一次
        toast(`已選「${f.split(/[\\/]/).pop()}」，但讀不出內容：${e.message}`, 'err')
      }
      render()
    } catch (e) { toast(`開啟選擇視窗失敗：${e.message}`, 'err') }
  }

  // 線上影片連結（#1）
  $('#urlAdd').onclick = () => addUrl($('#urlInput').value)
  $('#urlInput').onkeydown = e => { if (e.key === 'Enter') addUrl(e.target.value) }

  // （內建檔案瀏覽器的 ↑／整個資料夾／貼路徑 三組事件已隨區塊一起移除）
  $('#start').onclick = start
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ 「🎬 成品資料夾」——★路徑一律由後端決定★（2026-09-18 使用者要求）    ║
  // ║                                                                      ║
  // ║ 有做過歌就帶那首的 song_id，開它**實際**壓到的地方（涵蓋使用者把     ║
  // ║ 輸出改到 `D:/Downloads/555` 這種情況）；沒有就讓後端開預設     ║
  // ║ 輸出區。**不可以把 `#outDir` 的值傳過去** —— 那是輸入框的暫存字串，  ║
  // ║ 收下它這支端點就等於「叫本機開啟任意路徑」（見 /api/reveal）。       ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  // ★開哪一首＝畫面上正在看的那一首★（2026-09-18 使用者回報）
  //   第一版寫成「jobsCache 的第一筆」，於是製作頁明明顯示《夢中的情話》，
  //   按下去卻開了《傷心酒店》的工作區 —— 與前一輪 `slice(0,12)` 對上
  //   `jobsCache` 是同一類錯：**畫面顯示的是一首，程式抓的是另一首**。
  //   ★通則：凡是「對目前這個東西做事」的按鈕，都要從畫面的選取狀態取，
  //   不可以自己去清單裡挑一筆★
  const revealFolder = (what, root) => async () => {
    const id = S.selectedJob?.song_id ?? S.ticket?.song_id ?? null
    const j = id ? jobsCache.find(x => x.song_id === id) : null
    // 🎬 還要那首真的有成品才開得了。沒有就退回預設輸出區 ——
    //    ★絕不可以改開「別首」的成品★ 那正是這個 bug 原本的樣子。
    const usable = j && (what !== 'output' || j.output)
    const body = usable ? { song_id: j.song_id, what } : { what: root }
    try {
      await api('/api/reveal', { method: 'POST', body })
    } catch (e) { toast(`開啟失敗：${e.message}`, 'err') }
  }
  // 📁 工作區（中間產物）　🎬 KTV 成品 —— 都以「目前這首」為準
  $('#openWorkDir').onclick = revealFolder('work', 'workspace_root')
  $('#openOutDir').onclick = revealFolder('output', 'output_root')
  // 「對調」是這個情境最常見的修正 —— 檔名寫成「歌名_歌手」時一鍵換回來
  $('#fixSwap').onclick = () => {
    const a = $('#fixArtist'), t = $('#fixTitle')
    ;[a.value, t.value] = [t.value, a.value]
  }
  $('#fixSave').onclick = async () => {
    const id = S.selectedJob?.song_id
    if (!id) { toast('請先在下方工作區選一首', 'err'); return }
    const btn = $('#fixSave')
    btn.disabled = true
    try {
      const r = await api(`/api/jobs/${encodeURIComponent(id)}/meta`, {
        method: 'POST',
        body: { artist: $('#fixArtist').value, title: $('#fixTitle').value },
      })
      $('#metaFix').classList.add('hidden')
      toast(r.reset_stages?.length
        ? `已更新，需重壓才會套用（將重跑：${r.reset_stages.join('、')}）`
        : '已更新', 'ok')
      await loadJobs()
      const j = jobsCache.find(x => x.song_id === id)
      if (j) { S.selectedJob = j; renderWarnings(j); renderStageRows(j.stages, j.mode) }
    } catch (e) {
      toast(e.message, 'err')
    } finally {
      btn.disabled = false
    }
  }
  // 做完一首之後要開下一首，原本只能一個個按 ✕ 把已選項目移掉。
  // 這顆按鈕把輸入區清乾淨並捲回頂端；**只清輸入，不動任何設定** ——
  // 檔位、主題、輸出資料夾多半是連續好幾首共用的。
  // ★製作中也能再排一首★（2026-10-16 使用者回報）「＋ 製作下一首」只在做完後出現；
  //   製作中按這顆：只清左邊的輸入、★不動右邊的進度★（那首還在跑），選好下一首按「加入佇列」。
  $('#queueNext').onclick = () => {
    S.picked = []
    S.stash = null
    S.lyricsFile = null
    const paste = $('#lyricsPaste')
    if (paste) paste.value = ''
    render()
    syncFormSource()
    window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
    toast('選好下一首後按「加入佇列」，會排在目前這首之後', 'ok')
  }
  $('#newJob').onclick = () => {
    S.picked = []
    S.stash = null          // 「製作下一首」＝明確要清空輸入，收起來的那份也一起清
    S.lyricsFile = null
    const paste = $('#lyricsPaste')
    if (paste) paste.value = ''
    clearResultView()
    // 右側預覽清空了，表單也不再是「預覽中那首」的設定。你改過的欄位照樣留著。
    S.viewSong = null
    render()
    syncFormSource()
    window.scrollTo({ top: 0, behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
    toast('已清空，可以選下一首了', 'ok')
  }
  $('#cancelJob').onclick = async () => {
    const id = S.ticket?.ticket_id
    if (!id) return
    const b = $('#cancelJob')
    b.disabled = true; b.textContent = '正在停止…'
    try {
      const r = await api(`/api/tickets/${encodeURIComponent(id)}/cancel`,
                          { method: 'POST' })
      toast(r.message ?? '已送出取消', 'ok')
    } catch (e) {
      toast(e.message, 'err')
      b.disabled = false; b.textContent = '取消製作'
    }
  }
  $('#trkInst').onclick = () => setTrack('instrumental')
  $('#trkOrig').onclick = () => setTrack('original')
  // 微調字幕拆成兩頁（樣式／時間軸），兩顆按鈕都帶著目前選中的歌過去
  // ★三顆都是 <a>，由瀏覽器自己跳頁★（2026-10-18）—— Ctrl＋點、中鍵開新分頁才會照常。
  //   點擊時只做兩件事：網址換成「現在選中的那首」（保險，平常 syncEditorButtons 已經同步過），
  //   以及沒有字幕可調時擋下來、講原因。
  const gotoEditor = page => ev => {
    // ★沒有字幕可調的歌不跳頁、講原因★（2026-10-15 使用者回報：極速雙音軌的〈看看世界有多大〉
    //   按「樣式設定」沒有任何提示就跳到選歌清單）—— 按鈕本身也已經是灰的（syncEditorButtons）
    const why = noLyricsReason(S.selectedJob)
    if (why) { ev.preventDefault(); toast(why, 'err'); return }
    ev.currentTarget.setAttribute('href', editorHref(page, S.selectedJob))
  }
  $('#goEditor').onclick = gotoEditor('editor')
  $('#goTimeline').onclick = gotoEditor('timeline')
  // 🎹 直接進時間軸頁的打點模式（timeline.html 認 ?mode=tap）
  $('#goTap').onclick = ev => {
    ev.currentTarget.setAttribute('href', editorHref('timeline', S.selectedJob, '&mode=tap'))
  }
  $('#clearStaging').onclick = async ev => {
    const btn = ev.currentTarget
    // ★先講清楚會清掉什麼★（2026-10-13）「沒有工作區在用」的那些是唯一的一份，送回收桶前要問
    const d = stagingInfo
    if (d?.orphan_count && !confirm([
      '要清理下載暫存嗎？', '',
      ...(d.dup_count ? [`・重複 ${d.dup_count} 個（${fmtMB(d.dup_bytes)}）：工作區已有一份，直接刪除`] : []),
      `・沒有工作區在用 ${d.orphan_count} 個（${fmtMB(d.orphan_bytes)}）：送到資源回收桶，之後要做這些歌會重新下載`,
      ...(d.needed_count ? [`・還有工作要用的 ${d.needed_count} 個不會動`] : []),
    ].map(tr).join('\n'))) return                  // 原生對話框 DOM 翻不到，逐行翻（web/i18n.js）
    btn.disabled = true
    try {
      const r = await api('/api/staging', { method: 'DELETE' })
      const done = []
      if (r.removed) done.push(`刪除重複 ${r.removed} 個（${r.freed_mb} MB）`)
      if (r.trashed) done.push(`${r.trashed} 個送到資源回收桶（${r.orphan_mb} MB）`)
      if (r.permanent) done.push(`${r.permanent} 個已永久刪除（這個環境沒有資源回收桶可用）`)
      toast(done.length ? done.join('、') : '沒有清掉任何東西', done.length ? 'ok' : '')
      if (r.failed?.length) toast(`有 ${r.failed.length} 個沒清掉：${r.failed[0]}`, 'err')
    } catch (e) { toast(`清理失敗：${e.message}`, 'err') }
    loadStaging()
  }
  $('#selDelete').onclick = () => {
    const jobs = jobsCache.filter(j => S.chosen.has(j.song_id))
    if (jobs.length) askDelete(jobs)
  }
  // ★切換式★ 已經全選了就整個取消 —— 一顆按鈕做完一件事的來回，
  //   不必為了取消再去找另一顆（selBar 的「取消選取」仍然保留，
  //   那是「選了幾個想清掉」時用的）。
  // ★製作中的那一首照樣選得起來★ 後端的 batch-delete 本來就會跳過它並
  //   逐首回報，在這裡先排除反而會讓使用者以為「全選」沒選全。
  $('#selAll').onclick = () => {
    // ★範圍必須跟眼睛看到的一致★ 見 visibleJobs() 的說明。
    const ids = visibleJobs().map(j => j.song_id)
    const isAll = ids.length > 0 && ids.every(id => S.chosen.has(id))
    S.chosen.clear()
    if (!isAll) ids.forEach(id => S.chosen.add(id))
    loadJobs()
  }
  $('#selNone').onclick = () => { S.chosen.clear(); loadJobs() }
  $('#retrySubs').onclick = () => {
    if (S.selectedJob) attachSubs(S.selectedJob)
  }
  $('#reRender').onclick = async () => {
    try {
      // ★停在預覽時要帶 final★ 不帶的話後端沿用這首目前的設定，
      //   只會再產一次預覽底片 —— 按鈕寫著「產生成品」卻不出成品。
      const final = isWaitingFinal(S.selectedJob)
      const r = await api(`/api/jobs/${encodeURIComponent(S.selectedJob.song_id)}/render`,
                          { method: 'POST', body: { final } })
      // ★重壓也要同步 S.tickets★ 否則 `ticketOf()` 認不得這張票，
      //   佇列列與「一首做完接下一首」那套邏輯就全都繞過去了。
      S.tickets = [{ ...r.ticket, status: 'queued' }]
      S.ticket = S.tickets[0]
      showProgress()
      toast(final ? '已加入佇列：產生成品' : '已加入重壓佇列', 'ok')
    } catch (e) { toast(e.message, 'err') }
  }

  // 主時鐘帶著其他人跑，偏差 > 80ms 重新對齊（§7.2）。
  // ★三個元素都要綁★ 平常主時鐘是 video，但畫面播不動時會退回音軌，
  //   那時帶頭的是加了 controls 的那一條 —— 見 clock()。
  // ★兩條都要同步★ 只同步有聲的那條，切過去時另一條已經飄掉了。
  for (const el of [$('#video'), ...tracks()]) bindAsClock(el)
  wirePreviewSpeed()

  // 系統資訊、字型、主題
  try {
    const [sys, fonts, themes, bgs] = await Promise.all([
      api('/api/system'), api('/api/fonts'), api('/api/themes'), api('/api/backgrounds')])
    loadBackgrounds(bgs)
    S.fonts = fonts
    // ★頁首只留「還剩多少」★（2026-10-16 polish）顯示卡型號對一般使用者是雜訊，移到滑鼠提示；
    //   可用記憶體留著 —— 製作失敗（記憶體不夠）時，這是第一個要看的數字
    const free = sys.vram_free_mb
    S.noGpu = !sys.gpu_name            // 預估耗時要知道「自動」實際會用哪一個（見 render）
    $('#sysinfo').textContent = sys.gpu_name
      ? `顯示卡記憶體可用 ${free != null ? (free / 1024).toFixed(1) + ' GB' : '?'}`
      : '偵測不到顯示卡（會用 CPU，較慢）'
    $('#sysinfo').title = sys.gpu_name ? `${sys.gpu_name}：目前可用 ${free ?? '?'} MB` : ''
    // 後端說了算：使用者還沒選過主題時，用它給的預設
    S.theme = S.theme ?? themes.default
    S.themes = themes.themes           // 預覽區空狀態的字幕示範要用（renderEmptyStage）
    const tb = $('#themes')
    tb.innerHTML = ''
    for (const t of themes.themes) {
      const b = document.createElement('button')
      b.type = 'button'; b.dataset.v = t.id
      b.setAttribute('aria-pressed', String(t.id === S.theme))
      b.innerHTML = `<span class="swatch" style="${themeSwatch(t)}">歌詞範例</span>`
        + `<span>${esc(t.display_name)}</span>`
      b.onclick = () => { setThemeCard(t.id); touch('theme') }
      tb.appendChild(b)
    }
    renderEmptyStage({ onlyIfShown: true })
  } catch (e) { toast(`初始化失敗：${e.message}`, 'err') }

  await loadModels()
  // ★這一頁的預設值要等偏好（音軌順序）與模型選單都就緒才記★ 早一步記，
  //   記下的會是 HTML 的內建值而不是這台電腦記住的那個。
  await prefsReady
  S.formDefaults = readForm()
  await loadJobs()
  render()
  syncFormSource()        // 載入期間就選了檔案的話，探測結果可能已經先回來了

  // WebSocket：斷線自動重連（§7.1）
  const connect = () => {
    const ws = new WebSocket(`ws://${location.host}/ws/queue`)
    ws.onmessage = e => onWsMessage(JSON.parse(e.data))
    ws.onclose = () => setTimeout(connect, 3000)
  }
  connect()
  maybeAutoTour('index')     // 第一次打開才跑；看過或按略過就不再出現
}

init()
