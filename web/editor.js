/* 頁面二、三：樣式設定頁與字幕時間軸頁的行為（規格書 §7.3）
 *
 * 原生 ES 模組，狀態集中在 `S`。跟 index.js 一樣不引入前端框架、
 * 不需要建置步驟。波形與逐字色塊用 <canvas> 自繪（不掛 wavesurfer.js），
 * 換來的是拖曳互動（整字平移／調邊界／鎖定／信心度標示）完全照我們
 * 自己的語意走。
 *
 * ★2026-10-11 拆檔★ 原本 7000 行都在這一支；現在依區段分成 editor-*.js，
 * 本檔只剩進場（init／loadSong）、波形、preview.mp4 自動重生。程式本體逐字未改，
 * 只是搬位置。各檔的分工見檔頭；兩頁仍只載入這一支（它會匯入其餘的）。
 */
import { $, $$, STAGE_LABELS, api, initTheme, initIconLabels, setupStageFullscreen, toast } from '/static/common.js'
// 製作進度寫在分頁標題、做完跳通知（2026-10-12，五頁共用）
import { initJobWatch } from '/static/notify.js'
import { initBgSection } from '/static/editor-background.js'
import { renderSelInfo, wireCanvasEvents } from '/static/editor-edit.js'
import { renderHardsubApprox, renderStylePanel } from '/static/editor-hardsub.js'
import { wireBackingDialog, wireIssueNav, wireKeyboard } from '/static/editor-keys.js'
import { renderLineList, retokenizeUntimed, syncApplyButton } from '/static/editor-lines.js'
import { renderInfocardTexts, setupPairedInputs, wireIcDrag, wireInfocardTexts,
         wireStylePanelEvents } from '/static/editor-presets.js'
import { setupPreview, wirePlaybackControls } from '/static/editor-preview.js'
import { checkDraftOnEntry, wireLeaveGuard } from '/static/editor-save.js'
import { S, isStyle, isTimeline } from '/static/editor-state.js'
import { renderFontOptions } from '/static/editor-style.js'
import { setTapMode, wireTapMode } from '/static/editor-tap.js'
import { wireQuickCheck } from '/static/editor-review.js'
import { initSecNav } from '/static/editor-secnav.js'
import { maybeAutoTour } from '/static/tour.js'   // 初次使用導覽（2026-10-23）
import { initSongBar, renderPickList, resolveLastSong, restorePlayhead } from '/static/editor-songbar.js'
import { drawPlayhead, drawTimeline, sizeCanvases, watchDpr } from '/static/editor-timeline.js'


// ── 進場 ──────────────────────────────────────────────────────────────
/** 「🎬 成品資料夾」——樣式設定頁與字幕時間軸頁共用（兩頁都載入 editor.js）。
 *
 * ★路徑一律由後端算★ 前端只給 song_id 與要開哪一個 —— 讓前端指定路徑，
 *   這支端點就等於「叫本機開啟任意路徑」（見 /api/reveal 的說明）。
 */
function refreshOutputButton () {
  const btn = $('#openOutput')
  if (!btn) return
  const has = Boolean(S.job?.output)
  btn.disabled = !has
  btn.title = has ? '在檔案總管開啟成品所在的資料夾'
                  : '這首還沒有成品檔 —— 壓好之後才打得開'
}


function wireOpenOutput () {
  const btn = $('#openOutput')
  if (!btn) return          // 兩頁共用同一支 JS，沒有這顆按鈕的頁面直接跳過
  btn.onclick = async () => {
    if (btn.disabled || !S.songId) return
    try {
      await api('/api/reveal',
                { method: 'POST', body: { song_id: S.songId, what: 'output' } })
    } catch (e) { toast(`開啟失敗：${e.message}`, 'err') }
  }
  refreshOutputButton()
}


async function init () {
  initTheme()
  initIconLabels()   // 只有圖示的按鈕補上無障礙名稱（取自 title）
  initJobWatch()
  setupStageFullscreen()   // 預覽舞台的全螢幕（連同全螢幕時的音軌切換列）
  wireOpenOutput()
  const params = new URLSearchParams(location.search)
  // 從導覽列點進來（網址沒指定哪首歌）：直接開上次那首（2026-10-12，歌曲工作台）；
  //   第一次用、或上次那首被刪了，才顯示選歌清單
  const songId = params.get('song') || await resolveLastSong()
  if (!songId) { await showPickView(); return }
  // ★已經選了歌，pickView 卻還是可見的★ 因為選歌是整頁導向（location.href
  //   帶 ?song=），新頁面重新載入時 pickView 預設就顯示著，要等下面
  //   loadSong() 的所有請求都回來才會切到 editView。這段空檔如果沿用
  //   HTML 預設的「請選擇一首已經有歌詞資料的歌」，會讓使用者誤以為剛剛
  //   點的歌沒選到（2026-09-15 使用者回報）。改顯示歌名＋載入中；
  //   不 await——查歌名不該拖慢後面真正的 loadSong()。
  showLoadingHint(songId)
  try {
    await loadSong(songId)
  } catch (e) {
    // ★講清楚為什麼進不來★（2026-10-15 使用者回報：從製作頁按「樣式設定」，沒有任何提示
    //   就變成選歌清單）—— 最常見的是極速雙音軌做的歌：不燒字幕、沒有歌詞，這兩頁沒東西可調。
    //   toast 幾秒就消失，所以原因寫在清單上方、一直留著
    const why = await whyNotEditable(songId)
    if (!why) toast(`載入失敗：${e.message}`, 'err')
    await showPickView(why)
    return
  }
  $('#pickView').classList.add('hidden')
  $('#editView').classList.remove('hidden')
  // 這首若停在預覽，按鈕要講「產生成品」（見 syncApplyButton）
  syncApplyButton()
  renderHardsubApprox()
  // ★歌載入完才跑導覽★ 選歌清單畫面沒有那些按鈕可以介紹（兩頁共用 editor.js，用 data-page 分）
  maybeAutoTour(isTimeline ? 'timeline' : 'style')
}


/** 把 pickView 的提示文字從「請選擇」改成「載入中」（見 init() 的說明）。
 *  歌名要另外查 /api/jobs 清單才有——查不到（例如直接貼網址進來、清單
 *  裡還沒有這首）就留著通用文字，不影響 loadSong() 本身的載入與錯誤處理。
 */
function showLoadingHint (songId) {
  $('#pickHint').textContent = '歌曲資料載入中…'
  api('/api/jobs').then(({ jobs }) => {
    const row = jobs.find(j => j.song_id === songId)
    if (!row) return
    const name = row.artist ? `${row.artist} - ${row.title}` : row.title
    $('#pickHint').textContent = `《${name}》資料載入中…`
  }).catch(() => {})
}


/** 沒有 ?song= 或載入失敗時，列出所有有歌詞資料的工作區讓使用者選。
 *  `note`：為什麼剛剛那首進不來（whyNotEditable 的結果），寫在清單上方。 */
async function showPickView (note = '') {
  $('#editView').classList.add('hidden')
  $('#pickView').classList.remove('hidden')
  try {
    // ★清單帶狀態、待確認數、更新時間，首數多時有搜尋★（2026-10-12）原本只有歌名，
    //   看不出哪首預覽好了、哪首還有一堆待確認。點了留在目前這一頁（見 editor-songbar.js）
    const { jobs } = await api('/api/jobs')
    await renderPickList(jobs)
  } catch (e) { toast(`載入工作區清單失敗：${e.message}`, 'err') }
  let box = $('#pickNote')
  if (note && !box) {
    box = document.createElement('p')
    box.id = 'pickNote'
    box.className = 'hint warn'
    $('#pickHint').before(box)
  }
  if (box) { box.textContent = note; box.classList.toggle('hidden', !note) }
}


/** 這首為什麼不能在樣式設定／字幕時間軸頁調：回一句給人看的原因；查不出來回空字串。 */
async function whyNotEditable (songId) {
  try {
    const { jobs } = await api('/api/jobs')
    const j = jobs.find(x => x.song_id === songId)
    if (!j) return `找不到「${songId}」這首（工作區可能已經刪掉了）。`
    const name = `〈${j.title}〉`
    if (j.mode === 'fast') return `${name}是用「極速雙音軌」做的：不燒字幕、沒有歌詞，所以沒有樣式或時間軸可以調。`
    if (!j.has_lyrics) return `${name}還沒有歌詞資料（還沒做到歌詞取得），做完之後才能調。`
  } catch { /* 查不到就照舊顯示錯誤訊息 */ }
  return ''
}


async function fetchLyrics (songId) {
  const r = await fetch(`/api/jobs/${encodeURIComponent(songId)}/lyrics`)
  if (!r.ok) throw new Error(`${r.status} ${r.statusText}`)
  return { doc: await r.json(), etag: r.headers.get('ETag') }
}


async function loadSong (songId) {
  S.songId = songId
  const [jobsResp, job, lyricsResp, fonts, themesResp,
         cdPresetResp, icPresetResp] = await Promise.all([
    api('/api/jobs'),
    api(`/api/jobs/${encodeURIComponent(songId)}`),
    fetchLyrics(songId),
    api('/api/fonts'),
    api('/api/themes'),
    // ★使用者預設要跟主題一起載★ 面板要顯示「主題值疊上預設」之後的結果，
    //   少了它，面板顯示的會跟預覽裡看到的對不起來。
    api('/api/countdown-preset').catch(() => ({ preset: null })),
    api('/api/infocard-preset').catch(() => ({ preset: null })),
  ])
  S.row = jobsResp.jobs.find(j => j.song_id === songId) ?? null
  initSongBar(jobsResp.jobs)  // 頁首的換歌選單＋記下「上次那首」
  S.job = job
  S.doc = lyricsResp.doc
  S.etag = lyricsResp.etag
  S.fonts = fonts
  S.themeDefs = Object.fromEntries(themesResp.themes.map(t => [t.id, t]))
  S.defaultTheme = themesResp.default          // 刪除自訂主題時的退路
  S.countdownPreset = cdPresetResp?.preset ?? null
  S.infocardPreset = icPresetResp?.preset ?? null
  S.style = {
    theme: job.spec.theme,
    dual_line: job.spec.dual_line,
    theme_overrides: job.spec.theme_overrides || null,
    karaoke_tag: job.spec.karaoke_tag || 'kf',
    // 提示燈樣式（dots／number／off）。★與製作頁改的是同一個 spec 欄位★
    //   2026-09-18 起樣式也能在這一頁調 —— 符號、顏色、位置全在這個區塊，
    //   樣式卻要跑回製作頁改是很怪的動線。
    countdown: job.spec.countdown || 'dots',
    // 前奏資訊卡的顯示開關（與製作頁第 8 區同一個欄位）
    infocard: job.spec.infocard !== false,
    // 原片硬字幕的模糊（§4.3.5）。★屬於 S8 重壓，不是字幕本身★
    //   null ＝ 沒指定、沿用 config 的全域值。
    hardsub: job.spec.hardsub || 'keep',
    hardsub_band_ratio: job.spec.hardsub_band_ratio ?? null,
    hardsub_blur_sigma: job.spec.hardsub_blur_sigma ?? null,
    hardsub_feather_ratio: job.spec.hardsub_feather_ratio ?? null,
    // region 模式的矩形清單。★一定要複製一份★ 直接拿 job.spec 的陣列會讓
    //   拖框時改到 S.doc 底下那份，存檔比對就看不出有變更（改了卻沒存）。
    hardsub_regions: (job.spec.hardsub_regions || []).map(r => ({ ...r })),
    fade_in_ms: job.spec.fade_in_ms ?? 300,
    fade_out_ms: job.spec.fade_out_ms ?? 300,
    // 字縫接起來的門檻（2026-09-23）。後端的 JobSpec 一定會帶這個欄位
    // （舊 job.json 讀進來就是預設 200），所以這裡不抄第二份預設值。
    // ╔══════════════════════════════════════════════════════════════════╗
    // ║ ★★ 讀不到就留 undefined，不要補 0 ★★                            ║
    // ║ 只有「伺服器還沒重開、跑的是舊後端」才會讀不到。補成 0 的話：     ║
    // ║ 使用者之後重開伺服器、**沒重新整理頁面**就去調別的樣式，自動儲存 ║
    // ║ 會把這個 0 一起送出去 —— 新後端照單全收，那首歌的接縫就被悄悄    ║
    // ║ 關掉了。undefined 在 JSON 裡會被略過，後端就維持自己的值。        ║
    // ║ 時間軸那邊 `|| 0` 當成不畫連接條（舊後端本來就不接縫）。          ║
    // ╚══════════════════════════════════════════════════════════════════╝
    word_bridge_ms: job.spec.word_bridge_ms,
    // 倒數完再等多久才進歌（ms）。0 = 數完就唱，見 index.html 的說明
    countdown_lead_ms: job.spec.countdown_lead_ms ?? 0,
    // 要不要疊正方形的專輯封面（2026-10-04）。★讀不到就留 undefined★ 理由同
    //   word_bridge_ms 那段：舊後端不認得這個欄位，補值反而會被當成「改過」。
    // ★background 刻意不放進來★ 這首若用的是自訂圖片，路徑原樣送回去會被
    //   /style 擋下（那支端點只收內建樣式）；只有在背景區點了卡片才加進來。
    show_cover: job.spec.show_cover,
  }
  // ★這首歌是不是「做到可預覽就停」★（2026-09-19）決定兩件事：
  //   ① 按鈕要講「產生成品」而不是「套用並重壓」
  //   ② 預覽底片不含原片字幕的模糊，要用 CSS 即時近似補上
  S.stopAtPreview = job.spec.stop_at_preview === true
  S.awaitingTap = S.row?.awaiting_tap === true
  retokenizeUntimed(S.doc)

  $('#songTitle').textContent = S.row?.title || songId
  $('#songArtist').textContent = S.row?.artist || ''

  applySongToLinks()          // 導覽列與跨頁連結都要帶著 ?song=
  refreshOutputButton()       // 這時才知道這首有沒有成品檔
  wireLeaveGuard()
  if (isStyle) {
    renderFontOptions()
    renderStylePanel()
    wireStylePanelEvents()
    setupPairedInputs()
    initBgSection()           // 背景樣式（純音訊來源才顯示；非同步，不擋載入）
    // ★資訊卡文字要在 renderStylePanel 之後★ 它讀的是 S.doc 不是主題，
    //   兩者資料來源不同，混進 renderStylePanel 會讓「換主題」把歌名清掉。
    renderInfocardTexts()
    wireInfocardTexts()
    wireIcDrag()
    initSecNav()              // 表單頂端的區塊目錄（2026-10-12）
  }
  if (isTimeline) {
    wireCanvasEvents()
    wireTapMode()
    wireIssueNav()
    wireQuickCheck()          // 快速檢查模式（2026-10-17，editor-review.js）
    wireBackingDialog()
  }
  wireKeyboard()              // 空白鍵播放／暫停兩頁都要
  wirePlaybackControls()

  if (isTimeline) {
    await loadWaveform()      // 波形只有時間軸頁畫得出來，樣式頁不必抓
    sizeCanvases()
    watchDpr()
    drawTimeline()
    renderLineList()
    renderSelInfo()
  }

  if (!S.row?.has_preview) {
    await regeneratePreview()
  } else {
    await setupPreview()
  }
  restorePlayhead()           // 從另一頁切過來（&t=）就接著同一個位置

  checkDraftOnEntry()
  if (isTimeline) drawPlayhead()
  // ★從「去打點」連過來的直接進打點模式★（製作頁、批次佇列的按鈕帶 ?mode=tap）
  //   ★等待打點的歌不管從哪裡進來都是★ 這時時間軸上還沒有任何字的時間，唯一能做的就是打點
  const wantTap = new URLSearchParams(location.search).get('mode') === 'tap'
  if (isTimeline && (wantTap || S.awaitingTap)) setTapMode(true)
  // 「第一次用字幕時間軸？」的提示卡 2026-10-23 拿掉：跟初次使用導覽重疊（兩套引導同時講話），
  //   那三步驟（點字方塊 → ◀ ▶ 或拖曳 → 試聽）寫進導覽的「時間軸」那一步（web/tour.js）
}

/** 把目前的 ?song= 接到所有跨頁連結上。
 *
 * ★沒有這一步，換頁就等於換歌★ 兩頁的網址契約都是 `?song=<song_id>`，
 *   導覽列若是寫死的 `/timeline.html`，點過去就沒有 song 參數，
 *   直接掉回「選擇要調整時間軸的歌」的選單。
 */
function applySongToLinks () {
  if (!S.songId) return
  const qs = `?song=${encodeURIComponent(S.songId)}`
  for (const a of $$('a[data-keep-song]')) a.href = a.dataset.keepSong + qs
}


// ── 波形 ──────────────────────────────────────────────────────────────
async function loadWaveform () {
  try {
    const wf = await api(`/api/media/${encodeURIComponent(S.songId)}/waveform.json`)
    S.peaks = wf.peaks
    S.peaksPps = wf.sample_rate
  } catch (e) {
    S.peaks = null
    console.warn('波形載入失敗', e)
  }
}


// ── preview.mp4 自動重生（規格書 §7.3）────────────────────────────────
async function regeneratePreview () {
  $('#stagePlaceholder').classList.add('hidden')
  $('#regenBox').classList.remove('hidden')
  try {
    const r = await api(`/api/jobs/${encodeURIComponent(S.songId)}/render`, { method: 'POST' })
    await new Promise(resolve => {
      const ws = new WebSocket(`ws://${location.host}/ws/jobs/${r.ticket.ticket_id}`)
      ws.onmessage = ev => {
        const m = JSON.parse(ev.data)
        if (m.type === 'stage_progress') {
          $('#regenBar').style.width = `${m.percent}%`
          $('#regenMsg').textContent = `${STAGE_LABELS[m.stage] ?? m.stage}：${m.message}`
        }
        if (m.type === 'finished') { ws.close(); resolve() }
      }
      ws.onerror = () => resolve()
    })
  } catch (e) {
    toast(`預覽重生失敗：${e.message}`, 'err')
  }
  $('#regenBox').classList.add('hidden')
  await setupPreview()
}


export { refreshOutputButton }

init()
