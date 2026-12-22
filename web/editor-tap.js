/* 🎹 鍵盤打點模式（逐句／逐字、播放速度、延遲校準）
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, api, fmtTime, toast } from '/static/common.js'
import { ACTIONS, comboFromEvent, formatCombo, matchCombo } from '/static/shortcuts.js'
import { CALIBRATION, LATENCY_LIMITS, NEXT_LINE_DELAY_MS, TAP_DEVIATION_MS, TapSession,
         clampLatency, computeLatency, fmtRate, isPlayable, snapRate, stepRate } from '/static/tapper.js'
import { pushUndo, undo } from '/static/editor-edit.js'
import { KB, applyKbdTitle, stopAudition } from '/static/editor-keys.js'
import { escapeHtml, renderLineList } from '/static/editor-lines.js'
import { schedulePreview, seekToMs, setTrack, tracks } from '/static/editor-preview.js'
import { draftKey, markDirty, putLyrics, saveTimer, scheduleAutosave } from '/static/editor-save.js'
import { S } from '/static/editor-state.js'
import { drawPlayhead, drawTimeline, sizeCanvases } from '/static/editor-timeline.js'


// ── 🎹 打點模式（2026-10-02 使用者要求，規格書 §6.4.18）────────────────────
// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 不另開一頁，做成時間軸區的另一個模式 ★★（使用者確認）                ║
// ║                                                                          ║
// ║ 影片預覽、行清單、草稿自動存檔、復原全部共用；只有下方的時間軸區換成    ║
// ║ 「打點面板」。打完點通常會馬上想微調，同一頁一鍵就切得回去。            ║
// ║ 打點的邏輯在 web/tapper.js（純邏輯、node 測得到），這裡只管畫面與播放器。║
// ╚══════════════════════════════════════════════════════════════════════════╝

/** 打點用的時間：播放中以「聽得到的那條音軌」為準。
 *
 * ★不能直接讀 video★ 聲音來自另外的 <audio>，它跟著影片追、但隨時可能差幾十
 *   毫秒（見 syncTracks）—— 打點要對的是「耳朵聽到的」那一條。
 */
function audibleMs () {
  const video = $('#video')
  const a = tracks().find(x => !x.muted)
  const t = (a && !video.paused && !a.paused && a.readyState >= 2) ? a.currentTime : video.currentTime
  return t * 1000
}


/** 目前的 TapSession。★每次都重新接上 S.doc.lines★ 復原、草稿復原、衝突重載
 *  都會把整份 doc 換掉，TapSession 手上握的會是舊的那份。 */
function tapSession () {
  if (!S.tap) {
    S.tap = new TapSession(S.doc.lines, { mode: S.tapPrefs.mode, latencyMs: S.tapPrefs.latency })
  }
  S.tap.lines = S.doc.lines
  // 播放速度：延遲補償要跟著縮放（見 TapSession.tapTime）；ratechange 也會更新
  S.tap.setRate($('#video').playbackRate)
  return S.tap
}


/** 讀這台電腦的打點偏好（使用者偏好.yaml）。 */
function applyTapPrefs (p) {
  if (!p) return
  S.tapPrefs = {
    latency: clampLatency(p.tap_latency_ms ?? 0),
    calibrated: p.tap_latency_calibrated === true,
    mode: p.tap_mode === 'word' ? 'word' : 'line',
    track: p.tap_track === 'vocals' ? 'vocals' : 'original',
  }
  if (S.tap) { S.tap.setLatency(S.tapPrefs.latency) }
  renderTapPanel()
}


/** 存一兩個打點偏好。★失敗只講一聲，不擋打點★ 偏好只是方便。 */
async function saveTapPrefs (vals) {
  try {
    const p = await api('/api/prefs', { method: 'POST', body: vals })
    // ★伺服器是舊版時存不進去★ 回傳裡不會有這些欄位（同快捷鍵的處理）
    if (!p || !('tap_latency_ms' in p)) {
      toast('伺服器還是舊版、打點設定存不進去：請關掉「ktv-studio.bat」的視窗再重新開一次', 'warn')
    }
  } catch (e) { toast(`打點設定儲存失敗：${e.message}`, 'warn') }
}


/** 這一句第一個有時間的字從哪裡開始（沒有就 null）。 */
function tapFirstStart (l) {
  return l.words.find(w => w.end_ms > w.start_ms)?.start_ms ?? null
}


/** 記下「這一句以這個打點、這個首字位置對過了」。 */
function markTapAligned (l) {
  S.tapAligned.set(l.index, { tap: l.tap_start_ms, fs: tapFirstStart(l) })
}


/** 重新整理之後，哪些打點算「已經送去對齊過」。
 *
 * ★已對齊的狀態只記在頁面上★（S.tapAligned）。重新整理後拿「句首跟打點差多少」
 *   判斷：差不到 TAP_DEVIATION_MS 的，後端本來就不會動它（偏差模式），算已處理；
 *   其餘算還沒對齊 —— 按下去頂多是重做一次後端也會做的事，不會錯。
 */
function initTapAligned () {
  S.tapAligned.clear()
  for (const l of S.doc.lines || []) {
    if (l.tap_start_ms == null || !isPlayable(l)) continue
    const fs = tapFirstStart(l)
    if (fs != null && Math.abs(fs - l.tap_start_ms) <= TAP_DEVIATION_MS) markTapAligned(l)
  }
}


/** 要送去對齊的句子（line.index）：有逐句打點、還沒整句鎖定、還沒送過。
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★「送過」要連首字的位置一起比 ★★（2026-10-02 瀏覽器實測抓到）           ║
 * ║                                                                          ║
 * ║ 第一版只記打點時間：Ctrl＋Z 復原掉一次對齊之後，打點還在、字卻回到 AI 的 ║
 * ║ 位置 —— 紀錄說「這個打點送過了」，按鈕停在（0）、再也送不出去。          ║
 * ║ 改成在復原時依資料重算，又變成另一個錯：撤掉多按的兩下之後，其他三句     ║
 * ║ 剛打、還沒送的點也被當成「送過了」（它們跟 AI 只差幾十 ms）。            ║
 * ║ 現在記「打點＋送完當下的首字位置」：復原掉對齊 → 首字變了 → 又是待送；   ║
 * ║ 撤掉別句的打點 → 這一句什麼都沒變 → 維持原狀。不必在復原時做任何事。     ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */
function tapPendingIndices () {
  return (S.doc.lines || []).filter(l => {
    if (!isPlayable(l) || l.tap_start_ms == null || l.words.every(w => w.locked)) return false
    const a = S.tapAligned.get(l.index)
    return !a || a.tap !== l.tap_start_ms || a.fs !== tapFirstStart(l)
  }).map(l => l.index)
}


function wireTapMode () {
  if (!$('#tapPanel')) return
  $('#modeTimeline').onclick = () => setTapMode(false)
  $('#modeTap').onclick = () => setTapMode(true)
  // ★大按鈕要支援按住★（滑鼠、觸控）—— 逐字模式的句末字是「按住到唱完」
  const hit = $('#tapHit')
  hit.addEventListener('pointerdown', e => { e.preventDefault(); tapDown() })
  for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) {
    hit.addEventListener(ev, () => { if (S.tap?.keyDown) tapUp() })
  }
  $('#tapRedo').onclick = () => { tapRedo(); $('#tapRedo').blur() }
  $('#tapPrev').onclick = () => { tapGoto(-1); $('#tapPrev').blur() }
  $('#tapNext').onclick = () => { tapGoto(1); $('#tapNext').blur() }
  $('#tapBack').onclick = () => { seekToMs(audibleMs() - 5000); $('#tapBack').blur() }
  for (const b of $$('#tapModeSeg button')) {
    b.onclick = () => { setTapGranularity(b.dataset.mode); b.blur() }
  }
  for (const b of $$('#tapTrackSeg button')) {
    b.onclick = () => {
      setTrack(b.dataset.track)
      S.tapPrefs.track = S.track === 'vocals' ? 'vocals' : 'original'
      saveTapPrefs({ tap_track: S.tapPrefs.track })
      b.blur()
    }
  }
  wireTapRate()
  $('#video').addEventListener('ratechange', () => {
    const r = $('#video').playbackRate
    renderTapRate(r)
    // ★放慢播放時，延遲補償要跟著縮★（見 TapSession.setRate）
    S.tap?.setRate(r)
  })
  $('#tapLatency').onchange = e => {
    setTapLatency(e.target.value, { calibrated: S.tapPrefs.calibrated })
    e.target.blur()
  }
  $('#tapCalibrate').onclick = openCalibration
  $('#tapAlign').onclick = () => { tapPrimaryAction(); $('#tapAlign').blur() }
  // 舞台上的字：點一下從那個字開始打（逐字模式）。用委派，面板每次重畫都不必重綁
  $('#tapWords').onclick = e => {
    const el = e.target.closest('.tap-char')
    if (!el || !S.tap) return
    const i = Number(el.dataset.wi)
    const w = S.doc.lines[S.tap.lineIdx]?.words?.[i]
    S.tap.gotoWord(i)
    if (w && w.end_ms > w.start_ms) seekToMs(Math.max(0, w.start_ms - 1500))
    renderTapPanel()
  }
  // ★視窗失焦時當成放開★ 按住句末字時切到別的視窗，keyup 就收不到了 ——
  //   不處理的話那個字會一直「按住中」（同 KTV_Maker 的保護）
  const release = () => { if (S.tap?.keyDown) tapUp() }
  window.addEventListener('blur', release)
  document.addEventListener('visibilitychange', () => { if (document.hidden) release() })
  wireCalibration()
}


function setTapMode (on) {
  if (!$('#tapPanel') || on === S.tapMode) return
  S.tapMode = on
  $('#tlTools').classList.toggle('hidden', on)
  $('#tlSolo').classList.toggle('hidden', on)
  $('#tapPanel').classList.toggle('hidden', !on)
  $('#modeTimeline').setAttribute('aria-pressed', String(!on))
  $('#modeTap').setAttribute('aria-pressed', String(on))
  if (on) {
    stopAudition()
    initTapAligned()
    const ses = tapSession()
    // ★從播放頭所在的那一句開始★ 使用者通常是看到哪句不對才切過來
    const t = $('#video').currentTime * 1000
    const lines = S.doc.lines
    // ★等待打點：從第一句還沒打的開始★（接著上次打到的地方）
    let k = S.awaitingTap
      ? lines.findIndex(l => isPlayable(l) && l.tap_start_ms == null && !l.words.every(w => w.locked))
      : lines.findIndex(l => isPlayable(l) && l.end_ms > l.start_ms && l.end_ms >= t)
    if (k < 0) k = lines.findIndex(l => isPlayable(l) && !(l.end_ms > l.start_ms))
    ses.gotoLine(k < 0 ? 0 : k)
    S.trackBeforeTap = S.track
    setTrack(S.tapPrefs.track)
    renderTapPanel()
  } else {
    clearTimeout(S.tapAdvanceTimer)
    if (S.tap) { if (S.tap.keyDown) tapUp(); S.tap.settleLine() }
    if (S.trackBeforeTap) setTrack(S.trackBeforeTap)
    // 時間軸剛才是隱藏的，尺寸要重算一次才畫得對
    requestAnimationFrame(() => { sizeCanvases(); drawTimeline(); drawPlayhead() })
    renderLineList()
  }
}


function setTapGranularity (mode) {
  const ses = tapSession()
  clearTimeout(S.tapAdvanceTimer)
  ses.setMode(mode)
  S.tapPrefs.mode = ses.mode
  saveTapPrefs({ tap_mode: ses.mode })
  renderTapPanel()
}


function setTapLatency (v, { calibrated = false } = {}) {
  const ms = clampLatency(v)
  S.tapPrefs.latency = ms
  S.tapPrefs.calibrated = calibrated
  tapSession().setLatency(ms)
  saveTapPrefs({ tap_latency_ms: ms, tap_latency_calibrated: calibrated })
  renderTapPanel()
}


function syncTapTrackButtons () {
  for (const b of $$('#tapTrackSeg button')) {
    b.setAttribute('aria-pressed', String(b.dataset.track === S.track))
  }
}


/** 按下打點鍵（鍵盤、滑鼠、觸控共用）。 */
function tapDown ({ repeat = false } = {}) {
  const ses = tapSession()
  clearTimeout(S.tapAdvanceTimer)
  S.tapAdvanceTimer = null
  const video = $('#video')
  // ★還沒播就從現在開始播★ 按下第一下就是「開始」，不必先去按播放
  if (video.paused) video.play().catch(() => {})
  // ★一句一個復原步驟★ 打到一半按 Ctrl＋Z 回到這一句打之前的樣子
  if (!repeat && !ses.keyDown && ses.startsLine()) pushUndo()
  const ev = ses.down(audibleMs(), { repeat })
  if (!ev) return
  if (ev.kind === 'end') { toast('已經打到最後一句了', ''); renderTapPanel(); return }
  S.tapPop = { li: ev.li, wi: ev.wi ?? null }
  flashTapStage()
  afterTapChange()
  // ★「重打這一句」的那一下：馬上用模型把這一句重新對一次★（使用者選定的做法）
  //   ★只限 AI 已經對齊過的歌★ 等待打點的歌還沒有整首的對齊結果，重打就只是
  //   換一個打點，等「完成打點」時整首一起對（後端這時也會擋，見 align_taps）
  if (ev.kind === 'line' && ev.redo && !S.awaitingTap) {
    alignTapped({ force: true, indices: [S.doc.lines[ev.li].index] })
  }
}


function tapUp () {
  const ses = S.tap
  if (!ses) return
  const ev = ses.up(audibleMs())
  if (ev?.kind === 'line-done') {
    afterTapChange()
    clearTimeout(S.tapAdvanceTimer)
    S.tapAdvanceTimer = setTimeout(() => {
      S.tapAdvanceTimer = null
      ses.advance()
      renderTapPanel()
    }, NEXT_LINE_DELAY_MS)
  }
}


/** 打點改到了資料：面板、行清單、預覽、自動存檔。時間軸是隱藏的，離開時才重畫。 */
function afterTapChange () {
  renderTapPanel()
  renderLineList()
  schedulePreview()
  scheduleAutosave()
}


function tapRedo () {
  const ses = tapSession()
  clearTimeout(S.tapAdvanceTimer)
  const ms = ses.redoLine()
  if (ms != null) seekToMs(ms)
  const video = $('#video')
  if (video.paused) video.play().catch(() => {})
  renderTapPanel()
}


/** 換到上一句／下一句，並跳到那一句前面一點（沒播就不自動播）。 */
function tapGoto (dir) {
  const ses = tapSession()
  clearTimeout(S.tapAdvanceTimer)
  if (dir < 0) ses.prevLine(); else ses.nextLine()
  seekBeforeLine(ses.lineIdx)
  renderTapPanel()
}


function tapGotoLine (pos) {
  const ses = tapSession()
  clearTimeout(S.tapAdvanceTimer)
  ses.gotoLine(pos)
  seekBeforeLine(ses.lineIdx)
  renderTapPanel()
}


/* ── 打點的播放速度：比照 YouTube 的滑軌＋／−（2026-10-05 使用者要求）──────────
 *
 * 原本是 0.25／0.5／0.75… 的下拉選單，一格就差 0.25 倍 —— 打點時想要「再慢一點點」
 * 調不到。改成每格 0.05×（與 YouTube 相同）：滑軌拖、＋／− 一格一格調、常用值一按就到。
 * 計算（對齊 0.05、夾在範圍內）在 tapper.js，node 測得到。
 *
 * ★動完就把焦點還給打點鍵★ 焦點停在滑軌（INPUT）上時，onTapKeydown 會整個讓開 ——
 *   空白鍵／Enter 打不了點，而使用者完全看不出為什麼。按鈕也一樣 blur，
 *   免得下一下空白鍵變成「再按一次 ＋」。
 */
function wireTapRate () {
  const slider = $('#tapRate')
  if (!slider) return
  const set = r => setPreviewRate(snapRate(r))
  slider.oninput = () => set(slider.value)
  // change 在放開滑鼠（或鍵盤調完）時才發 —— 那時把焦點還回去
  slider.onchange = () => slider.blur()
  $('#tapRateDown').onclick = e => { set(stepRate($('#video').playbackRate, -1)); e.currentTarget.blur() }
  $('#tapRateUp').onclick = e => { set(stepRate($('#video').playbackRate, 1)); e.currentTarget.blur() }
  for (const b of $$('#tapRatePresets button')) {
    b.onclick = () => { set(Number(b.dataset.rate)); b.blur() }
  }
  renderTapRate($('#video').playbackRate)
}


/** 打點面板的速度顯示跟上實際的播放速度（控制列、原生控制列改的也算）。 */
function renderTapRate (r) {
  const slider = $('#tapRate')
  if (!slider) return
  const v = snapRate(r)
  // ★拖曳中不回寫滑軌★ 回寫會讓拇指在游標底下跳動
  if (document.activeElement !== slider) slider.value = String(v)
  $('#tapRateVal').textContent = fmtRate(v)
  $('#tapRateDown').disabled = v <= Number(slider.min)
  $('#tapRateUp').disabled = v >= Number(slider.max)
  for (const b of $$('#tapRatePresets button')) {
    b.setAttribute('aria-pressed', String(Math.abs(Number(b.dataset.rate) - v) < 1e-6))
  }
}


/**
 * 設定預覽播放速度（樣式設定頁與字幕時間軸頁控制列的速度面板、打點面板的滑軌與按鈕共用）。
 * ★defaultPlaybackRate 也要設★ 換 src 時（產生成品後換上新的預覽底片、切純人聲）
 *   瀏覽器會把速度重設成它 —— 不設的話選單寫著 0.25× 播的卻是 1×。
 *   兩條音軌的實際速度仍交給 video 的 ratechange 跟上。
 */
function setPreviewRate (r) {
  const video = $('#video')
  for (const el of [video, ...tracks()]) el.defaultPlaybackRate = r
  video.playbackRate = r
}


function seekBeforeLine (k) {
  const line = S.doc.lines[k]
  if (!line) return
  const start = line.tap_start_ms ?? (line.end_ms > line.start_ms ? line.start_ms : null)
  if (start != null) { seekToMs(Math.max(0, start - 2000)); return }
  // ★還沒有時間的句子★（等待打點時，歌詞都還沒有逐字時間）：從上一句的打點或
  //   開頭播起 —— 聽完上一句，正好接著打這一句。一句都還沒打就不跳（維持現在的位置）
  for (let j = k - 1; j >= 0; j--) {
    const p = S.doc.lines[j]
    const ps = p.tap_start_ms ?? (p.end_ms > p.start_ms ? p.start_ms : null)
    if (ps != null) { seekToMs(Math.max(0, ps - 500)); return }
  }
}


/** 毫秒 → 00:35.1（打點的時間要看得到十分之一秒） */
// 打點的「01:05.4」（實作在 common.fmtTime）
function fmtMsTenth (ms) { return fmtTime(ms, { digits: 1, padMin: true }) }


const TAP_SINGER_LABEL = { M: '👨 男聲', F: '👩 女聲', MF: '👥 合唱' }


/** 控制列按鈕上的 <kbd>：目前的快捷鍵（跟著 ⌨ 快捷鍵設定改，沒設定就不顯示）。 */
function renderTapKbds () {
  for (const el of $$('#tapPanel [data-kbd-show]')) {
    el.textContent = el.dataset.kbdShow.split(/\s+/)
      .map(id => KB.bindings.byAction[id]).filter(Boolean).map(formatCombo).join(' / ')
  }
}


/** 每打一下舞台閃一下邊框 —— 眼睛盯著歌詞時，餘光就知道「有記到」。 */
function flashTapStage () {
  const st = $('#tapStage')
  if (!st) return
  st.classList.remove('flash')
  void st.offsetWidth          // 讓同一個動畫可以連續重播
  st.classList.add('flash')
}


/** 打點面板（2026-10-02 重新設計，參考 KTV_Maker 的逐字打點）。
 *
 * ★上半是固定深色的「舞台」★ 逐字模式一個字一格：打過的亮起來、下一個要打的有
 *   呼吸的光圈、還沒打的淡淡排在後面；逐句模式顯示剛打的上一句（帶時間）、
 *   這一句（大字）與下一句預告。★下半是控制列★ 按鈕直接標出目前的快捷鍵。
 */
function renderTapPanel () {
  if (!S.tapMode || !$('#tapPanel') || !S.doc) return
  const ses = tapSession()
  const lines = S.doc.lines
  const playable = lines.filter(isPlayable)
  const line = lines[ses.lineIdx]
  const done = ses.lineIdx >= lines.length || !line
  const tapped = playable.filter(l => l.tap_start_ms != null).length
  const redo = ses.redoLi != null && ses.redoLi === ses.lineIdx
  const wait = S.awaitingTap === true
  const pop = S.tapPop
  S.tapPop = null

  // ── 舞台標頭 ──
  $('#tapPos').textContent = done
    ? '全部打完' : `第 ${playable.indexOf(line) + 1} ／ ${playable.length} 句`
  $('#tapModeChip').textContent = ses.mode === 'word' ? '逐字' : '逐句'
  const sg = $('#tapSinger')
  const singer = done ? null : line.singer
  sg.className = 'tap-chip singer' + (singer ? ` ${singer}` : ' hidden')
  sg.textContent = singer ? (TAP_SINGER_LABEL[singer] ?? singer) : ''
  // ★「全部打完」要看打點數，不是看游標★（2026-10-06 使用者回報）原本只有游標走到最後
  //   一句之後才說「全部打完了」；回頭點過某一句（游標停在第 6 句），26 句明明都打完了，
  //   畫面上卻還寫「等待打點」、完成打點那顆也沒任何提醒 —— 使用者不知道下一步是什麼。
  const allTapped = playable.length > 0 && tapped === playable.length
  const chip = $('#tapWaitChip')
  chip.classList.toggle('hidden', !wait)
  chip.classList.toggle('ready', wait && allTapped)
  chip.textContent = wait && allTapped ? '✓ 全部打完了 → 按右下角「完成打點」' : '⏸ 等待打點'
  $('#tapMeta').textContent = `已打點 ${tapped}／${playable.length} 句`
    + (redo ? (wait ? '　↺ 重打這一句' : '　↺ 重打：在這一句開頭按一下，會用模型重新對這一句') : '')
  const calHint = $('#tapCalHint')
  // ★沒校準要明講★ 基準模擬：沒校準的打點反而讓國語變差（§6.4.18）
  calHint.textContent = S.tapPrefs.calibrated
    ? `✓ 延遲補償 ${S.tapPrefs.latency} 毫秒`
    : '⚠ 還沒校準延遲：打點會偏晚，建議先按「🎯 校準」'
  calHint.className = 'tap-cal' + (S.tapPrefs.calibrated ? '' : ' warn')

  // ── 舞台：這一句 ──
  const box = $('#tapWords')
  box.classList.toggle('line-mode', ses.mode === 'line' && !done)
  let progress = 0
  if (done) {
    box.innerHTML = `<span class="tap-done">✓ 全部打完了 —— ${
      wait ? '按右下角「✅ 完成打點」，接著做逐字對齊'
        : ses.mode === 'line' ? '按右下角「🤖 對齊已打點的句子」' : '可以切回時間軸檢查'}</span>`
    progress = 1
  } else if (ses.mode === 'line') {
    // 剛打的上一句（帶時間，亮著）＋這一句（大字）
    const pi = ses.prevPlayable(ses.lineIdx - 1)
    const prev = pi >= 0 ? lines[pi] : null
    const timeChip = l => l.tap_start_ms != null
      ? `<span class="tap-time">🎹 ${fmtMsTenth(l.tap_start_ms)}</span>`
      : '<span class="tap-time empty">尚未打點</span>'
    box.innerHTML = (prev
      ? `<div class="tap-prev${pop && pop.li === pi ? ' pop' : ''}">${timeChip(prev)}`
        + `<span>${escapeHtml(prev.text)}</span></div>`
      : '')
      + `<div class="tap-cur-line"><span class="tap-line${line.tap_start_ms != null ? ' tapped' : ''}`
      + `${pop && pop.li === ses.lineIdx ? ' pop' : ''}">${escapeHtml(line.text)}</span>`
      + `${timeChip(line)}</div>`
    progress = playable.length ? tapped / playable.length : 0
  } else {
    box.innerHTML = line.words.map((w, i) => {
      const held = ses.held && ses.held.li === ses.lineIdx && ses.held.wi === i
      const cls = held ? 'holding'
        : i < ses.wordIdx ? 'done'
          : i === ses.wordIdx ? 'cur'
            : (w.locked ? 'had' : '')            // 以前打過、這次還沒重打的
      const p = pop && pop.li === ses.lineIdx && pop.wi === i ? ' pop' : ''
      const tip = w.end_ms > w.start_ms
        ? `「${w.text}」${fmtMsTenth(w.start_ms)}` : `「${w.text}」還沒有時間`
      return `<span class="tap-char ${cls}${p}" data-wi="${i}"`
        + ` title="${escapeHtml(tip)}（點一下從這個字開始打）">${escapeHtml(w.text)}</span>`
    }).join('')
    progress = line.words.length ? Math.min(ses.wordIdx, line.words.length) / line.words.length : 0
  }
  $('#tapProgress').style.width = `${Math.round(progress * 100)}%`
  // 下一句預告（逐句模式最需要：按下去之前要知道下一句是什麼）
  const nxt = done ? null : lines[ses.nextPlayable(ses.lineIdx + 1)]
  $('#tapNextLine').innerHTML = nxt ? `<b>下一句</b>${escapeHtml(nxt.text)}` : ''
  $('#tapHoldHint').classList.toggle('hidden', !ses.held)

  // ── 控制列狀態 ──
  for (const b of $$('#tapModeSeg button')) b.setAttribute('aria-pressed', String(b.dataset.mode === ses.mode))
  syncTapTrackButtons()
  const lat = $('#tapLatency')
  if (lat && document.activeElement !== lat) lat.value = S.tapPrefs.latency
  renderTapKbds()
  const btn = $('#tapAlign')
  btn.classList.toggle('go', wait)
  btn.classList.toggle('primary', !wait)
  // 全部打完了 → 完成打點那顆持續發亮，告訴你下一步在這
  btn.classList.toggle('attn', wait && allTapped && !S.tapBusy)
  if (wait) {
    btn.disabled = S.tapBusy
    btn.textContent = S.tapBusy ? '送出中…' : '✅ 完成打點，開始對齊'
    btn.dataset.titleBase = '把打點存起來，接著做逐字對齊（AI 依你的打點）、產生字幕與壓制'
  } else {
    const n = tapPendingIndices().length
    btn.disabled = S.tapBusy || n === 0
    btn.textContent = S.tapBusy ? '🤖 對齊中…（約 10–20 秒）' : `🤖 對齊已打點的句子（${n}）`
    btn.dataset.titleBase = '依打點重新對齊這些句子（只改跟打點差超過 0.3 秒的）。'
      + '不想參考打點：在歌詞行按右鍵「🎹 清除打點」'
  }
  applyKbdTitle(btn)
}


/** 打點面板右下角那顆：等待打點時是「完成打點」，否則是「對齊已打點的句子」。 */
function tapPrimaryAction () {
  if (S.awaitingTap) finishTaps(); else alignTapped()
}


/**
 * ✅ 完成打點（§6.4.18）：存好草稿，請後端從 S6 接著跑 —— AI 依打點做逐字對齊、
 * 產生字幕、壓制。之後跳回製作頁看進度。
 *
 * ★一定要先存回伺服器★ S6 讀的是伺服器上的 lyrics.json（打點存在 tap_start_ms
 *   與鎖定的字裡），草稿還在 1.5 秒的自動存檔等待中就送出，最後幾下打點會不見。
 */
async function finishTaps () {
  if (S.tapBusy) return
  const ses = tapSession()
  if (ses.keyDown) tapUp()
  ses.settleLine()
  S.tapBusy = true
  renderTapPanel()
  try {
    clearTimeout(saveTimer)
    await putLyrics({ isDraft: false })
    await api(`/api/jobs/${encodeURIComponent(S.songId)}/taps/finish`, { method: 'POST' })
    localStorage.removeItem(draftKey(S.songId))
    markDirty(false)
    S.awaitingTap = false
    const n = S.doc.lines.filter(l => isPlayable(l) && l.tap_start_ms != null).length
    toast(`已送出（打了 ${n} 句）：接著逐字對齊、產生字幕，約 1–2 分鐘。帶你回製作頁看進度…`, 'ok')
    setTimeout(() => { location.href = '/' }, 1500)
  } catch (e) {
    toast(`送出失敗：${e.message}`, 'err')
    S.tapBusy = false
    renderTapPanel()
  }
}


/** 依逐句打點重新對齊。
 *  force＝true：使用者指定重打的句子，一律重對並鎖定；false：只重對跟打點對不上的。 */
async function alignTapped ({ force = false, indices = null } = {}) {
  if (S.tapBusy) { toast('上一次的對齊還在跑，等它完成', ''); return }
  const ses = tapSession()
  ses.settleLine()
  const want = indices ?? tapPendingIndices()
  if (!want.length) { toast('沒有要對齊的句子', ''); return }
  S.tapBusy = true
  renderTapPanel()
  try {
    const res = await api(`/api/jobs/${encodeURIComponent(S.songId)}/taps/align`,
                          { method: 'POST', body: { doc: S.doc, indices: want, force } })
    // ★復原快照在套用之前★ Ctrl＋Z 回到「打了點、還沒對齊」的樣子
    pushUndo()
    for (const [k, nl] of Object.entries(res.lines || {})) {
      const line = S.doc.lines.find(l => l.index === Number(k))
      if (!line) continue
      line.words = nl.words
      line.start_ms = nl.start_ms
      line.end_ms = nl.end_ms
    }
    // 對不出來的句子不算送過（使用者可以再試一次，例如調一下打點）
    const failedIdx = new Set((res.failed || []).map(f => f.index))
    for (const idx of want) {
      const l = S.doc.lines.find(x => x.index === idx)
      if (l?.tap_start_ms != null && !failedIdx.has(idx)) markTapAligned(l)
    }
    const re = (res.realigned || []).length, kept = (res.kept || []).length
    const failed = (res.failed || []).length
    toast([`已重對 ${re} 句`,
           kept ? `${kept} 句本來就跟打點對得上，沒有動` : '',
           failed ? `${failed} 句對不出來，維持原樣` : ''].filter(Boolean).join('；'),
          failed ? 'warn' : 'ok')
    afterTapChange()
  } catch (e) {
    toast(`對齊失敗：${e.message}`, 'err')
  } finally {
    S.tapBusy = false
    renderTapPanel()
  }
}


/** 打點模式的按鍵（捕獲階段，搶在一般快捷鍵之前）。 */
const TAP_HANDLERS = {
  tapHit: e => tapDown({ repeat: e?.repeat }),
  tapHitAlt: e => tapDown({ repeat: e?.repeat }),
  tapRedo: () => tapRedo(),
  tapPrevLine: () => tapGoto(-1),
  tapNextLine: () => tapGoto(1),
  tapRewind: () => seekToMs(audibleMs() - 5000),
  tapForward: () => seekToMs(audibleMs() + 5000),
  tapPause: () => { const v = $('#video'); if (v.paused) v.play().catch(() => {}); else v.pause() },
  tapAlign: () => tapPrimaryAction(),
}

// ★打點模式下，一般快捷鍵只放行這兩個★ 其他的（←→ 推選取的字、[ ] 調邊界…）
//   作用在看不到的時間軸上，按了等於偷偷改資料
const TAP_PASSTHROUGH = new Set(['undo', 'applyRender'])


function onTapKeydown (e) {
  if (!S.tapMode || document.querySelector('dialog[open]')) return
  const ae = document.activeElement
  const tag = ae?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || ae?.isContentEditable) return
  const combo = comboFromEvent(e)
  const hit = matchCombo(combo, KB.tapBindings)
  if (!hit) {
    const m = matchCombo(combo, KB.bindings)
    if (m && !TAP_PASSTHROUGH.has(m.id)) { e.preventDefault(); e.stopPropagation() }
    return
  }
  e.preventDefault()
  e.stopPropagation()
  // ★焦點在按鈕上時，空白鍵放開會「按」到那顆按鈕★ 先把焦點拿掉
  if (ae && ae !== document.body && typeof ae.blur === 'function') ae.blur()
  const act = ACTIONS.find(a => a.id === hit.id)
  // ★打點鍵按住不連發★ 交給 TapSession 擋（它要知道是哪一種重複）
  if (e.repeat && !act?.repeat && hit.id !== 'tapHit' && hit.id !== 'tapHitAlt') return
  TAP_HANDLERS[hit.id]?.(e)
}


function onTapKeyup (e) {
  if (!S.tapMode || document.querySelector('dialog[open]')) return
  const hit = matchCombo(comboFromEvent(e), KB.tapBindings)
  if (hit && (hit.id === 'tapHit' || hit.id === 'tapHitAlt')) {
    e.preventDefault()
    e.stopPropagation()
    tapUp()
  }
}


// ── 延遲校準（2026-10-02）───────────────────────────────────────────────
// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 量的是「聽到聲音 → 按下去」整段的延遲 ★★                             ║
// ║                                                                          ║
// ║ 節拍器用 Web Audio 排程：拍點時間是音訊時鐘上的「送出時刻」；按鍵記下當下 ║
// ║ 的音訊時鐘。兩者的差 ＝ 聲音輸出延遲（藍牙耳機 150–300ms）＋ 人的反應。  ║
// ║ 播放器那邊的 currentTime 一樣不含輸出延遲 —— 所以這個差值剛好就是打點   ║
// ║ 時要扣掉的量。★請戴平常打點用的那副耳機校準★ 換耳機要重新校準。        ║
// ║ ★不給畫面上的節拍提示★ 跟著畫面按會量到「看」的延遲，不是「聽」的。     ║
// ╚══════════════════════════════════════════════════════════════════════════╝
// nodes：已經排進聲音時間表的「嗒」（見 calClick）—— 取消時要一個個撤掉
const CAL = { ctx: null, beats: [], taps: [], running: false, result: null, timer: null, nodes: [] }

// 節拍器設定只有一份（tapper.js 的 CALIBRATION）—— 拍距與配對窗口綁在一起，
//   兩邊各寫一份的話，改了拍距卻沒改窗口就會配錯拍（見那裡的說明）
const CAL_BEATS = CALIBRATION.beats, CAL_INTERVAL_S = CALIBRATION.intervalMs / 1000,
  CAL_LEADIN = CALIBRATION.leadIn


function wireCalibration () {
  const dlg = $('#tapCalDlg')
  if (!dlg) return
  $('#tapCalStart').onclick = startCalibration
  $('#tapCalCancel').onclick = () => { stopCalibration(); dlg.close() }
  $('#tapCalApply').onclick = () => {
    if (CAL.result?.ok) setTapLatency(CAL.result.latencyMs, { calibrated: true })
    dlg.close()
    toast(`延遲補償設為 ${S.tapPrefs.latency} 毫秒`, 'ok')
  }
  dlg.addEventListener('close', stopCalibration)
  // 校準中：空白鍵／Enter 記一下。★按下與放開都攔下★ 焦點在按鈕上時，空白鍵
  //   放開會「按」到那顆按鈕（例如把校準取消掉）
  window.addEventListener('keydown', e => {
    if (!CAL.running || !dlg.open) return
    if (e.code !== 'Space' && e.code !== 'Enter' && e.code !== 'NumpadEnter') return
    e.preventDefault(); e.stopPropagation()
    if (!e.repeat) CAL.taps.push(CAL.ctx.currentTime * 1000)
  }, true)
  window.addEventListener('keyup', e => {
    if (CAL.running && dlg.open && (e.code === 'Space' || e.code === 'Enter')) {
      e.preventDefault(); e.stopPropagation()
    }
  }, true)
}


function openCalibration () {
  const v = $('#video')
  if (!v.paused) v.pause()           // 歌聲會干擾節拍
  CAL.result = null
  $('#tapCalStatus').textContent = '戴上平常打點用的耳機，準備好就按「開始」'
  $('#tapCalApply').classList.add('hidden')
  $('#tapCalStart').classList.remove('hidden')
  $('#tapCalStart').textContent = '開始'
  $('#tapCalDlg').showModal()
}


async function startCalibration () {
  try {
    CAL.ctx = CAL.ctx || new (window.AudioContext || window.webkitAudioContext)()
    await CAL.ctx.resume()
  } catch {
    $('#tapCalStatus').textContent = '這個瀏覽器不能播節拍聲，沒辦法自動校準 —— 請直接在延遲欄位填數字'
    return
  }
  document.activeElement?.blur?.()
  // ★再按一次「開始」時，上一輪還沒響完的先撤掉★ 否則兩輪的節拍疊在一起
  stopCalibration()
  const ctx = CAL.ctx
  const t0 = ctx.currentTime + 0.8
  CAL.beats = []
  CAL.taps = []
  for (let i = 0; i < CAL_BEATS; i++) {
    const t = t0 + i * CAL_INTERVAL_S
    calClick(ctx, t, i < CAL_LEADIN ? 1320 : 880)
    CAL.beats.push(t * 1000)
  }
  CAL.running = true
  $('#tapCalStart').classList.add('hidden')
  $('#tapCalApply').classList.add('hidden')
  $('#tapCalStatus').textContent = `跟著「嗒」按空白鍵（共 ${CAL_BEATS} 下，前 ${CAL_LEADIN} 下高音是讓你抓節奏，不算）`
  clearTimeout(CAL.timer)
  CAL.timer = setTimeout(finishCalibration,
    (t0 + CAL_BEATS * CAL_INTERVAL_S - ctx.currentTime + 0.6) * 1000)
}


function calClick (ctx, t, freq) {
  const osc = ctx.createOscillator()
  const gain = ctx.createGain()
  osc.type = 'sine'
  osc.frequency.setValueAtTime(freq, t)
  gain.gain.setValueAtTime(0.3, t)
  gain.gain.exponentialRampToValueAtTime(0.001, t + 0.06)
  osc.connect(gain); gain.connect(ctx.destination)
  osc.start(t); osc.stop(t + 0.07)
  CAL.nodes.push({ osc, gain })
}


function finishCalibration () {
  CAL.running = false
  CAL.nodes = []          // 都響完了
  const r = computeLatency(CAL.beats, CAL.taps, { skip: CAL_LEADIN })
  CAL.result = r
  $('#tapCalStart').classList.remove('hidden')
  $('#tapCalStart').textContent = '再試一次'
  if (!r.ok) { $('#tapCalStatus').textContent = r.reason; return }
  $('#tapCalStatus').textContent = `你的延遲約 ${r.latencyMs} 毫秒（${r.pairs} 下有效，前後差約 ±${r.spreadMs} 毫秒）`
    + (r.spreadMs > 60 ? '　—— 手感不太穩，建議再試一次' : '')
    + (r.rawMs < LATENCY_LIMITS.min ? '　（你按得比拍子早，延遲以 0 計）' : '')
  $('#tapCalApply').classList.remove('hidden')
}


/**
 * 停止校準（取消、關掉對話框、按 Esc、再按一次「開始」都會走這裡）。
 *
 * ★已經排好的「嗒」要撤掉★（2026-10-02 使用者回報：按取消還是一直響）
 *   開始時 12 下是一次全部排進 Web Audio 的時間表（拍點才準），只清計時器的話，
 *   排好的聲音照樣一下下響完。逐個 stop＋disconnect：stop 讓還沒輪到的那幾下不播，
 *   disconnect 保證就算 stop 失敗（某些瀏覽器不允許對同一個節點呼叫兩次）也聽不到。
 */
function stopCalibration () {
  CAL.running = false
  clearTimeout(CAL.timer)
  for (const { osc, gain } of CAL.nodes) {
    try { osc.stop(0) } catch { /* 已經停過或還沒開始：下一行斷線就夠了 */ }
    try { osc.disconnect(); gain.disconnect() } catch { /* 已經斷開 */ }
  }
  CAL.nodes = []
}

export { applyTapPrefs, initTapAligned, onTapKeydown, onTapKeyup, renderTapPanel, setPreviewRate,
         setTapMode, syncTapTrackButtons, tapGotoLine, tapSession, wireTapMode }
