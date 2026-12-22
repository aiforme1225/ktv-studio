/* 區塊 B：即時預覽（JASSUB 字幕、雙音軌、播放控制）與「改了就重生 ASS」的即時預覽
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import JASSUB from '/static/vendor/jassub/jassub.es.js'
import { $, JASSUB_URLS, api, nudgeTrack, resetTrackSync, toast, videoMetadataReady } from '/static/common.js'
import { mountRateControl } from '/static/ratectl.js'
import { updateBgPreview } from '/static/editor-background.js'
import { regionActiveAt, renderHardsubApprox, renderRegionBoxes } from '/static/editor-hardsub.js'
import { stopAudition } from '/static/editor-keys.js'
import { escapeHtml, fmtMs, onApplyRender, updateActiveLine } from '/static/editor-lines.js'
import { IC_LINES, collectInfocardFromPanel, parseInfocardGeom, renderIcRows } from '/static/editor-presets.js'
import { S } from '/static/editor-state.js'
import { currentThemeValues, loadFontWeights } from '/static/editor-style.js'
import { setPreviewRate, syncTapTrackButtons } from '/static/editor-tap.js'
import { centerTimelineOn } from '/static/editor-timeline.js'

let previewTimer = null


// ── 區塊 B：即時預覽（JASSUB ＋ 雙音軌）──────────────────────────────
async function setupPreview () {
  const video = $('#video')
  video.src = `/api/media/${encodeURIComponent(S.songId)}/preview.mp4`
  attachAudio()
  let ready = await videoMetadataReady(video, 10000)
  if (!ready) ready = await videoMetadataReady(video, 25000)
  if (!ready) {
    $('#stagePlaceholder').classList.remove('hidden')
    $('#stagePlaceholder').textContent = '預覽底片載入逾時。'
    return
  }
  $('#stagePlaceholder').classList.add('hidden')
  if (S.jassub) { S.jassub.destroy(); S.jassub = null }
  let ass = ''
  try {
    ass = await api(`/api/jobs/${encodeURIComponent(S.songId)}/subtitle.ass`, { raw: true })
  } catch { /* 還沒有 subtitle.ass 也不擋預覽——時間軸區照樣可以編輯 */ }
  // ★這張表交給 JASSUB 之後就固定了★ 留一份快照，讓 loadFontWeights()
  //   分得出「JASSUB 自己會載的」與「建立之後才匯入、得自己補的」。
  S.jassubFonts = S.fonts?.availableFonts ?? {}
  S.jassub = new JASSUB({
    video, ...JASSUB_URLS, subContent: ass,
    availableFonts: S.jassubFonts,
    fallbackFont: S.fonts?.fallbackFont ?? undefined,
  })
  // 拖曳框的座標來源（見 parseInfocardGeom）。★這裡也要解析一次★
  //   頁面剛載入時走的是工作區既有的 subtitle.ass，還沒經過 preview-ass，
  //   不補這一下，一進來就勾「拖曳資訊卡位置」會看到一片空白。
  S.icGeom = parseInfocardGeom(ass)
  const kick = () => { try { S.jassub?.resize() } catch { /* 已 destroy */ } }
  video.addEventListener('loadedmetadata', kick)
  addEventListener('resize', kick)
  kick()
  // 目前這個 family 的所有字重都要進 libass，粗體開關才有意義
  S.loadedFontUrls.clear()
  loadFontWeights(currentThemeValues().font)
  setTrack('instrumental')
  // ★背景即時預覽要等底片載好才能換★ initBgSection 是非同步、不擋載入的，
  //   它先跑完的話換上的 src 會被上面那行 preview.mp4 蓋掉 —— 所以兩邊都呼叫，
  //   誰後到誰負責（見 updateBgPreview 開頭的檢查）。
  S.bgLiveShown = null
  S.previewReady = true
  updateBgPreview()
}


// 雙音軌：兩條音軌各自一個元素、同時載入、切換只換 muted（見 index.js 的
// 同名機制與 handoff.md 的說明——換 src 會卡好幾秒）。
// ★第三條「純人聲」只有打點模式選了才載入★（2026-10-02）它不是每次都要用，
//   而且壓出成品後可能已被清掉 —— 沒載入（沒有 src）就不算在 tracks() 裡，
//   播放、對時、變速都不會去碰它。
function tracks () {
  const v = $('#audioVocal')
  return [$('#audioInst'), $('#audioOrig'), ...(v?.getAttribute('src') ? [v] : [])]
}


function attachAudio () {
  const id = encodeURIComponent(S.songId)
  const [inst, orig] = tracks()
  inst.src = `/api/media/${id}/audio/instrumental`
  orig.src = `/api/media/${id}/audio/original`
  for (const a of [inst, orig]) { a.currentTime = 0; a.load() }
}


function setTrack (track) {
  if (track === 'vocals' && !ensureVocalTrack()) track = 'original'
  const inst = $('#audioInst'), orig = $('#audioOrig'), voc = $('#audioVocal')
  inst.muted = track !== 'instrumental'
  orig.muted = track !== 'original'
  if (voc) voc.muted = track !== 'vocals'
  // 切軌是「一定要對齊」的時機，用 force（校正門檻統一由 syncTracks 管）
  syncTracks({ force: true })
  S.track = track
  $('#trkInst').setAttribute('aria-pressed', String(track === 'instrumental'))
  $('#trkOrig').setAttribute('aria-pressed', String(track === 'original'))
  syncTapTrackButtons()
}


/** 純人聲軌：第一次選它才載入。回傳 false＝這頁沒有那個元素。
 *
 * ★載不到要退回原始音軌，而且要講★ 純人聲是人聲分離的中間檔，使用者可能從設定頁
 *   的硬碟清理把它刪了 —— 那時伺服器回 404，不講的話使用者會以為打點模式沒聲音。
 */
function ensureVocalTrack () {
  const voc = $('#audioVocal')
  if (!voc) return false
  if (voc.getAttribute('src')) return true
  voc.onerror = () => {
    voc.removeAttribute('src')
    voc.load()
    toast('這首的純人聲（vocals.flac）已經被清掉了，改聽原始音軌', 'warn')
    if (S.track === 'vocals') setTrack('original')
  }
  voc.src = `/api/media/${encodeURIComponent(S.songId)}/audio/vocals`
  voc.load()
  // ★load() 之後才設★ load() 會把播放位置與速度重設回預設值
  voc.currentTime = $('#video').currentTime
  voc.playbackRate = $('#video').playbackRate
  return true
}


/** 把兩條音軌對回影片的時間。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 預覽是「無聲影片 ＋ 兩條獨立音軌」，三個時鐘會各走各的 ★★        ║
 * ║                                    （2026-09-14 使用者回報）         ║
 * ║                                                                      ║
 * ║ 字幕跟著 `<video>` 走（JASSUB 讀它的 currentTime），聲音則來自兩個   ║
 * ║ `<audio>`。它們是彼此獨立的媒體元素，解碼與緩衝的時機都不一樣 ——    ║
 * ║ 播放中會慢慢偏離，每 seek 一次又各自重新起跑、再累積一點。          ║
 * ║ 使用者實測：seekbar 來回點幾次之後，字幕與人聲明顯對不上。           ║
 * ║                                                                      ║
 * ║ ★同一份成品用本機播放器看卻是準的★ 因為成品是**單一檔案**，音視訊   ║
 * ║   由同一個容器的時間戳驅動，不存在「兩個時鐘」的問題。所以這是預覽  ║
 * ║   播放器的缺陷，不是字幕資料錯了 —— 使用者的判斷完全正確。          ║
 * ║                                                                      ║
 * ║ 舊版只在「切換音軌」（setTrack）與「seek 當下」校正一次，播放過程中  ║
 * ║ 完全沒有持續校正，所以漂移只會愈積愈多。                             ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 *
 * `force` 用在 seek／切軌這種「一定要對齊」的時機；平時（timeupdate）交給
 * 共用的 `nudgeTrack()`：小偏差用播放速度追，**不硬跳**。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 平時不可以用硬跳對時 ★★（2026-09-24 使用者回報「預覽斷斷續續，   ║
 * ║                               成品 MKV 卻很順」）                   ║
 * ║                                                                      ║
 * ║ 這裡原本是「偏差 > 0.1 秒就把 currentTime 設回去」＋ 1.5 秒冷卻。     ║
 * ║ 設 currentTime 本身就會讓聲音斷一下；而在輸出延遲高的裝置上（藍牙     ║
 * ║ 耳機 150–300ms），偏差**永遠**超過 0.1 秒，於是每 1.6 秒硬跳一次 ——  ║
 * ║ 模擬 200ms 延遲實測 30 秒內斷了 19 次。成品是單一檔案、播放器自己    ║
 * ║ 對時，所以沒事；預覽播的伴奏與成品那一軌解碼後逐位元相同，確定不是   ║
 * ║ 聲音資料的問題。                                                      ║
 * ║                                                                      ║
 * ║ 製作頁 2026-09-21 早就為了「氣泡雜訊」改成用速度追，這一頁沒跟上 ——  ║
 * ║ 所以抽成 common.js 的 `nudgeTrack()`，三頁共用同一份。               ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function syncTracks ({ force = false } = {}) {
  const video = $('#video')
  if (!video) return

  for (const a of tracks()) {
    if (force) {
      // seek／切軌：使用者明確的動作。★只有真的差太多才對位★ —— 切軌時兩條
      // 平常就被 nudgeTrack 追著對齊，不必再跳（跳了反而要重新起播，原始音軌
      // 讀的是整支 source.mkv，起播慢）；seek 之後差的是好幾秒，一定會對位。
      if (Math.abs(a.currentTime - video.currentTime) > 0.08) {
        a.currentTime = video.currentTime
        a.playbackRate = video.playbackRate
      }
      // ★每次都重設★（2026-10-12）就算沒差到要對位，跳轉之後音軌也可能還在緩衝、
      //   起播慢半拍 —— 重設會排一次「音軌一起播就對齊」（見 common.js 的 nudgeTrack）。
      //   舊版只在差 > 0.08 秒時重設，連續跳轉時常常漏掉，落後的那條只能用 5% 慢慢追
      resetTrackSync(a)
      // ★play() 只在 force 時呼叫★（2026-09-14 使用者回報切到原始音軌會
      //   一直 lag、斷斷續續）。它原本在每次 timeupdate 都執行 —— 音訊正在
      //   緩衝時 `paused` 就是 true，等於對著緩衝中的音軌連續呼叫 play()，
      //   把它的緩衝一再打斷。真正需要補 play() 的只有「seek／切軌之後音軌
      //   停住」這一種情況，而那兩個時機都是 force。
      if (!video.paused && a.paused) a.play().catch(() => {})
    } else {
      // ★靜音的那條也一起追★（2026-09-24）主要靠速度追、沒有成本也聽不到；
      //   兩條一直對齊，切軌時就不必再跳。硬跳有冷卻與「無效就停」兩道保護，
      //   不會像 2026-09-14 那樣對著 source.mkv 連續 seek（見 nudgeTrack）。
      nudgeTrack(a, video)
    }
  }
}


function seekToMs (ms) {
  const video = $('#video')
  video.currentTime = Math.max(0, ms / 1000)
  syncTracks({ force: true })
}


/** 快速拖曳／點擊跳轉時間軸（區塊 B，跟下方逐字微調用的大時間軸是兩回事）。
 *
 * ★用 seeking 旗標擋掉 timeupdate 的回寫★ 拖曳中途 video.currentTime
 *   還沒真正跳過去，這時 timeupdate 若把 slider 的 value 蓋回舊位置，
 *   使用者會覺得「拖不動」——手指還按著，滑桿卻一直被拉回原地。
 */
function wireSeekBar () {
  const video = $('#video')
  const bar = $('#seekBar')
  let seeking = false

  const updateLabel = () => {
    $('#seekTime').textContent = `${fmtMs(video.currentTime * 1000)} / ${fmtMs((video.duration || 0) * 1000)}`
  }
  video.addEventListener('loadedmetadata', () => { bar.max = video.duration || 0; updateLabel() })
  video.addEventListener('timeupdate', () => {
    if (!seeking) bar.value = video.currentTime
    updateLabel()
  })
  bar.addEventListener('input', () => {
    seeking = true
    seekToMs(Number(bar.value) * 1000)
    updateLabel()
  })
  bar.addEventListener('change', () => { seeking = false })
}


/** 視窗大小一變，影片的實際尺寸就變了，JASSUB 的字幕畫布必須重算。
 *
 * ★滿版工作台版面之後才需要這段★ 以前影片高度只跟著欄寬走（改變視窗
 *   寬度才會動），現在連**視窗高度**都會改變影片大小 —— 拉一下視窗高度
 *   就會看到字幕大小與畫面對不上。`resize()` 內部會重新量 video 的盒子，
 *   正是我們要的。節流 150ms，拖曳視窗邊框時不必每一幀都重算。
 */
function wireSubsResize () {
  let t = null
  window.addEventListener('resize', () => {
    clearTimeout(t)
    t = setTimeout(repaintSubs, 150)
  })
}


function wirePlaybackControls () {
  wireSubsResize()
  const video = $('#video')
  wireSeekBar()
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 同步一律掛在 video 的事件上，不可以寫在按鈕的 onclick 裡 ★★       ║
  // ║                                    （2026-09-18 使用者回報）         ║
  // ║                                                                      ║
  // ║ 這頁平常用的是舞台下方那排自訂按鈕，但**全螢幕時會多出原生控制列**    ║
  // ║ （見 common.js 的 setupStageFullscreen —— 自訂那排進不了全螢幕，      ║
  // ║ 所以進去時動態補上 controls）。原生控制列不會經過這些 onclick。       ║
  // ║                                                                      ║
  // ║ 原本「帶動兩條音軌」寫在 #playPause 的 onclick 裡，於是在全螢幕下用   ║
  // ║ 原生控制列點時間軸或按播放，**影片動了、聲音沒出來** —— 要按一下      ║
  // ║ 右上角的音軌切換（它會走 setTrack → syncTracks(force)）才補得回來。   ║
  // ║                                                                      ║
  // ║ 製作頁沒這個問題，因為它的同步本來就掛在媒體元素的事件上             ║
  // ║ （index.js 的 bindAsClock）。                                        ║
  // ║                                                                      ║
  // ║ ★通則：同一個行為有多個觸發入口時，邏輯要掛在「共同的終點」★         ║
  // ║   ——這裡的共同終點是 video 的事件，不是某一顆按鈕。                  ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  $('#playPause').onclick = () => {
    // 正在試聽時按播放＝改成正常播放，計時器不該再把它切掉
    stopAudition()
    if (video.paused) video.play(); else video.pause()
  }
  video.addEventListener('play', () => {
    $('#playPause').textContent = '⏸ 暫停'
    // ★兩條都要播，靜音的那條也是★（2026-09-24）原本只播聽得到的那一條，
    //   靜音那條一直停在原地 —— 切過去時得從停住的狀態重新起播，原始音軌
    //   讀的是整支 source.mkv，起播慢，實測切軌後落後 500ms 以上、要 10 秒
    //   才追回來。製作頁一直是兩條一起播（切換只換 muted），兩頁改成一致。
    // ★按播放也重設★（2026-10-12）停著的音軌重新起播比影片慢，排一次「一起播就對齊」
    for (const a of tracks()) { resetTrackSync(a); a.play().catch(() => {}) }
  })
  video.addEventListener('pause', () => {
    $('#playPause').textContent = '▶ 播放'
    for (const a of tracks()) a.pause()
    // 使用者中途自己按暫停時，試聽的計時器要一起收掉；
    // 試聽正常結束時是「先清計時器再 pause」，所以這裡不會重複清。
    stopAudition()
  })
  // ★seek 完成後要再對一次★ 賦值當下讀到的 currentTime 不一定是最終落點
  video.addEventListener('seeked', () => syncTracks({ force: true }))
  // ★播放速度也要跟上★ 原生控制列的「播放速度」同樣不經過控制列的速度面板，
  //   漏掉的話影片變速、兩條音軌還是原速，音畫會整個散掉。
  video.addEventListener('ratechange', () => {
    for (const a of tracks()) a.playbackRate = video.playbackRate
    // 控制列的速度按鈕／面板跟上實際速度（打點面板、原生控制列改的也算）
    S.rateCtl?.render(video.playbackRate)
  })
  video.addEventListener('timeupdate', updateActiveLine)
  // ★有時段的模糊框跟著時間亮暗★（2026-10-09）只在「生效的框」換了才重畫，
  //   timeupdate 一秒好幾次，每次都重建 DOM 會讓拖曳中的框抖動
  let hsActiveSig = ''
  const hsTick = () => {
    const list = S.style?.hardsub_regions || []
    if (!list.some(r => (r.start ?? null) !== null || (r.end ?? null) !== null)) return
    const t = video.currentTime
    const sig = list.map(r => (regionActiveAt(r, t) ? 1 : 0)).join('')
    if (sig === hsActiveSig) return
    hsActiveSig = sig
    renderRegionBoxes()
    renderHardsubApprox()
  }
  video.addEventListener('timeupdate', hsTick)
  video.addEventListener('seeked', hsTick)
  // ★播放中要持續校正★ 三個媒體元素的時鐘會漂移（見 syncTracks）
  video.addEventListener('timeupdate', () => syncTracks())

  $('#seekBack').onclick = () => seekToMs(video.currentTime * 1000 - 5000)
  $('#seekFwd').onclick = () => seekToMs(video.currentTime * 1000 + 5000)
  // 預覽播放速度：按了彈出面板（2026-10-08，web/ratectl.js）。
  //   只設 video，兩條音軌交給上面的 ratechange 處理 —— 同一件事只寫一處
  S.rateCtl = mountRateControl($('#speedCtl'), {
    getRate: () => video.playbackRate,
    setRate: r => setPreviewRate(r),
  })
  $('#prevLine').onclick = () => jumpLine(-1)
  $('#nextLine').onclick = () => jumpLine(1)
  $('#trkInst').onclick = () => setTrack('instrumental')
  $('#trkOrig').onclick = () => setTrack('original')
  $('#applyRender').onclick = onApplyRender
}


function jumpLine (dir) {
  const t = $('#video').currentTime * 1000
  const lines = S.doc.lines
  let idx = -1
  if (dir > 0) idx = lines.findIndex(l => l.start_ms > t + 50)
  else for (let i = lines.length - 1; i >= 0; i--) if (lines[i].start_ms < t - 50) { idx = i; break }
  if (idx >= 0) seekToLine(idx)
}


function seekToLine (idx) {
  const line = S.doc.lines[idx]
  if (!line) return
  seekToMs(line.start_ms)
  centerTimelineOn(line.start_ms)
  updateActiveLine()
}


// ── 即時預覽（樣式或時間軸改動都走這裡，後端重生 ASS，§7.3）──────────
function schedulePreview () {
  clearTimeout(previewTimer)
  previewTimer = setTimeout(fetchPreviewAss, 200)
}


async function fetchPreviewAss () {
  if (!S.jassub || !S.doc) return
  try {
    const ass = await api(`/api/jobs/${encodeURIComponent(S.songId)}/preview-ass`, {
      method: 'POST', raw: true, body: { lyrics: S.doc, ...S.style },
    })
    // 換字型時要先把新 family 的字重補進 libass，否則新樣式會退回後備字型。
    // ★資訊卡三行也可以各自換字型★（2026-09-18）只載歌詞那一支的話，
    //   使用者替歌名選了別的字型，預覽會安靜地退回後備字型 —— 看起來像
    //   「設了沒反應」，但成品壓出來又是對的，最難查的那種不一致。
    const ic = $('#icAlign') ? collectInfocardFromPanel() : {}
    const fonts = new Set([
      S.style.theme_overrides?.font ?? currentThemeValues().font,
      ic.infocard_font,
      ...IC_LINES.map(l => ic[`infocard_${l.key}_font`]),
    ])
    for (const f of fonts) if (f) loadFontWeights(f)
    S.jassub.setTrack(ass)
    refreshGlyphHint()          // 換了字型或改了字，缺字提醒跟著更新
    // 資訊卡拖曳框的座標直接取自這份 ASS（見 parseInfocardGeom 的說明）
    S.icGeom = parseInfocardGeom(ass)
    renderIcRows()
    repaintSubs()
  } catch (e) { console.warn('預覽產生失敗', e) }
}


/**
 * 這首歌的缺字提醒（2026-10-09）：選的字型裡沒有的字，畫面上會被換成別的字型畫
 * （台語用字最常見）。與預覽同一份內容送給後端檢查（app/core/glyphcheck.py）。
 * ★只在 `字型/` 資料夾裡的字型才查得到★ 系統字型查不到就不提醒（不知道≠缺字）。
 */
let glyphSeq = 0

async function refreshGlyphHint () {
  const el = $('#glyphHint')
  if (!el || !S.doc) return
  const seq = ++glyphSeq
  try {
    const r = await api(`/api/jobs/${encodeURIComponent(S.songId)}/glyph-check`, {
      method: 'POST', body: { lyrics: S.doc, ...S.style },
    })
    if (seq !== glyphSeq) return              // 已經有更新的一次在路上
    const rows = r?.report || []
    el.classList.toggle('hidden', rows.length === 0)
    el.innerHTML = rows.map(x => {
      const miss = [...x.missing]
      const shown = miss.slice(0, 10).join('、') + (miss.length > 10 ? '…' : '')
      return `<li><b>${escapeHtml(x.what)}</b>有 ${miss.length} 個字「${escapeHtml(x.font)}」沒有：`
        + `${escapeHtml(shown)} —— 會改用別的字型畫，看起來不一樣</li>`
    }).join('')
  } catch (e) { console.warn('缺字檢查失敗', e) }
}


/** 強制 JASSUB 重畫目前這一幀。
 *
 * ★影片暫停時 setTrack() 不會自己重畫★（2026-09-09 使用者回報）
 *   症狀是「調字級／顏色要等按下播放才看得到變化，暫停時怎麼調都沒反應」。
 *   JASSUB 的畫面更新是由 video 的 timeupdate／rVFC 驅動的，暫停時沒有
 *   任何一個會再觸發。它的 `resize()` 內部有一條專門處理這件事的路徑：
 *   最後一個參數預設就是 `this._video?.paused`，為真時會送出
 *   `force: true` 要求 worker 立刻重算當前時間點的畫面。
 */
function repaintSubs () {
  if (!S.jassub) return
  try { S.jassub.resize() } catch { /* 已 destroy */ }
}

export { schedulePreview, seekToLine, seekToMs, setTrack, setupPreview, tracks, videoMetadataReady,
         wirePlaybackControls }
