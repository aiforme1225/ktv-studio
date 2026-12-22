/* 鍵盤快捷鍵、試聽選取的字、快捷鍵設定視窗
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, api, toast } from '/static/common.js'
import { srcAttr, srcText } from '/static/i18n.js'
import { ACTIONS, DEFAULT_STEPS, checkCombo, clampStep, comboFromEvent, defaultBindings,
         diffFromDefaults, formatCombo, matchCombo, resolveBindings } from '/static/shortcuts.js'
import { applySingerToLines, applySingerToWords, clearLineSel, fmtClock, hideCtxMenu, mergeWord,
         nextWordInLine, pushUndo, renderLineSel, renderSelInfo, selectedLines, splitWord, undo,
         updateUndoButton } from '/static/editor-edit.js'
import { escapeHtml, renderLineList } from '/static/editor-lines.js'
import { schedulePreview, seekToMs, setTrack } from '/static/editor-preview.js'
import { scheduleAutosave } from '/static/editor-save.js'
import { MIN_WORD_MS, S, isTimeline } from '/static/editor-state.js'
import { applyTapPrefs, onTapKeydown, onTapKeyup } from '/static/editor-tap.js'
import { applyDrag, centerTimelineOn, drawTimeline, flatWords, msToX, neighborsOf, recomputeLine,
         setTimelineZoom, stepTimelineZoom } from '/static/editor-timeline.js'


// ── 鍵盤快捷鍵（規格書 §7.3；2026-09-24 起每個動作都能自訂）──────────
// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 動作清單與組合鍵判讀在 web/shortcuts.js，這裡只管「做什麼」 ★★      ║
// ║                                                                          ║
// ║ 原本這裡是一串寫死的 `if (e.key === ...)`。改成對照表之後：              ║
// ║   · 每個動作的鍵都能在 ⌨ 快捷鍵設定裡改，存進這台電腦的偏好檔            ║
// ║   · 按鈕的 title 會跟著寫出目前的快捷鍵（refreshShortcutHints）           ║
// ║   · 順手修掉「Shift＋[ 粗調」從來沒生效的舊缺陷 —— 舊寫法比對 e.key，    ║
// ║     按住 Shift 時 [ 的 key 是「{」，永遠對不上（見 shortcuts.js 開頭）   ║
// ╚══════════════════════════════════════════════════════════════════════════╝
const KB = {
  overrides: {},                     // 使用者改過的那幾個（存進偏好檔的就是這份）
  bindings: resolveBindings({}),     // 實際生效的對照表（內建值 ＋ 覆寫）
  // ★打點模式另一張對照表★（2026-10-02）同一個空白鍵在這裡是「打點」，
  //   一般模式是「播放／暫停」—— 兩張表各自檢查衝突（見 shortcuts.js 的 scope）
  tapBindings: resolveBindings({}, 'tap'),
  steps: { ...DEFAULT_STEPS },       // 推一格的毫秒數：fine＝平常、coarse＝按住 Shift
}


// 選取字的邊界微調按鈕（2026-09-24）：id → [applyDrag 的模式, 方向]
const EDGE_BUTTONS = {
  edgeStartLeft: ['resize-start', -1],
  edgeStartRight: ['resize-start', 1],
  edgeEndLeft: ['resize-end', -1],
  edgeEndRight: ['resize-end', 1],
}


/** 讀這台電腦的快捷鍵設定。★讀不到就用內建值★ 快捷鍵只是方便，不能擋住編輯。 */
async function loadShortcuts () {
  try {
    const p = await api('/api/prefs')
    applyShortcutPrefs(p)
    applyTapPrefs(p)
  } catch { /* 沿用內建值 */ }
  refreshShortcutHints()
}


function applyShortcutPrefs (p) {
  const ov = p?.timeline_shortcuts
  KB.overrides = ov && typeof ov === 'object' && !Array.isArray(ov) ? ov : {}
  KB.bindings = resolveBindings(KB.overrides)
  KB.tapBindings = resolveBindings(KB.overrides, 'tap')
  if (isTimeline && KB.tapBindings.conflicts.length) {
    const c = KB.tapBindings.conflicts[0]
    toast(`打點模式的快捷鍵 ${formatCombo(c.combo)} 同時設給了「${actionLabel(c.kept)}」與`
          + `「${actionLabel(c.dropped)}」，目前只給前者 —— 請到 ⌨ 快捷鍵設定調整`, 'warn')
  }
  KB.steps = {
    fine: clampStep(p?.timeline_step_fine_ms ?? DEFAULT_STEPS.fine, DEFAULT_STEPS.fine),
    coarse: clampStep(p?.timeline_step_coarse_ms ?? DEFAULT_STEPS.coarse, DEFAULT_STEPS.coarse),
  }
  // ★撞鍵要講★ 正常情況設定視窗會擋；會走到這裡的是「舊的自訂 ＋ 新版的
  //   內建鍵」剛好撞上，或手改偏好檔。只留一個、另一個告訴使用者去改。
  if (isTimeline && KB.bindings.conflicts.length) {
    const c = KB.bindings.conflicts[0]
    toast(`快捷鍵 ${formatCombo(c.combo)} 同時設給了「${actionLabel(c.kept)}」與`
          + `「${actionLabel(c.dropped)}」，目前只給前者 —— 請到 ⌨ 快捷鍵設定調整`, 'warn')
  }
}


function actionLabel (id) {
  return ACTIONS.find(a => a.id === id)?.label ?? id
}


/** 目前的主要選取與多選合起來的「選取的字」。 */
function selectedWords () {
  return S.multi.size ? [...S.multi] : (S.selected ? [S.selected.word] : [])
}


/**
 * 每個動作實際做的事。回傳 `false`＝這個狀態下不適用，**不攔下按鍵**
 * （例如沒選字時的 ←→ 應該照常捲動頁面）；其餘一律視為已處理。
 *
 * ★有按鈕的動作一律走 button.click()★ 按鈕上已經有完整的邏輯（停用狀態、
 *   試聽中按播放要先停試聽…），快捷鍵另寫一份的話兩邊遲早會不一致。
 */
const KB_HANDLERS = {
  playPause: () => clickIfEnabled('#playPause'),
  audition: () => { auditionSelected() },
  seekBack: () => clickIfEnabled('#seekBack'),
  seekFwd: () => clickIfEnabled('#seekFwd'),
  prevLine: () => clickIfEnabled('#prevLine'),
  nextLine: () => clickIfEnabled('#nextLine'),
  trackToggle: () => { setTrack(S.track === 'instrumental' ? 'original' : 'instrumental') },
  prevWord: () => selectAdjacentWord(-1),
  prevIssue: () => gotoIssue(-1),
  nextIssue: () => gotoIssue(1),
  nextWord: () => selectAdjacentWord(1),
  clearSelection: () => clearSelectionStep(),
  selectAllLines: () => clickIfEnabled('#lineSelAll'),
  moveLeft: coarse => nudgeSelected('move', -1, coarse),
  moveRight: coarse => nudgeSelected('move', 1, coarse),
  startLeft: coarse => nudgeSelected('resize-start', -1, coarse),
  startRight: coarse => nudgeSelected('resize-start', 1, coarse),
  endLeft: coarse => nudgeSelected('resize-end', -1, coarse),
  endRight: coarse => nudgeSelected('resize-end', 1, coarse),
  shiftBack: () => clickIfEnabled('#shiftBack'),
  shiftFwd: () => clickIfEnabled('#shiftFwd'),
  snapVad: () => clickIfEnabled('#snapVad'),
  lockToggle: () => toggleLockSelected(),
  splitWord: () => splitMergeSelected('split'),
  mergeWord: () => splitMergeSelected('merge'),
  singerM: () => applySingerShortcut('M'),
  singerF: () => applySingerShortcut('F'),
  singerMF: () => applySingerShortcut('MF'),
  singerClear: () => applySingerShortcut(null),
  undo: () => { undo() },
  applyRender: () => clickIfEnabled('#applyRender'),
  zoomIn: () => { if (!$('#tlScroll')) return false; stepTimelineZoom(1) },
  zoomOut: () => { if (!$('#tlScroll')) return false; stepTimelineZoom(-1) },
  zoomReset: () => { if (!$('#tlScroll')) return false; setTimelineZoom(1) },
}


/** 按鈕存在且可按才按；否則回 false（不攔按鍵）。 */
function clickIfEnabled (sel) {
  const b = $(sel)
  if (!b || b.disabled) return false
  b.click()
}


function onKeydown (e) {
  // 對話框開著時按鍵不屬於頁面 —— 快捷鍵設定視窗正在錄製時尤其如此
  if (document.querySelector('dialog[open]')) return
  const ae = document.activeElement
  const tag = ae?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || ae?.isContentEditable) return

  const hit = matchCombo(comboFromEvent(e), KB.bindings)
  if (!hit) return
  const act = ACTIONS.find(a => a.id === hit.id)
  if (!act || (act.page === 'timeline' && !isTimeline)) return
  // ★按住不放只對「推一格」這類動作連發★ 播放、鎖定、重壓按住一秒就來回
  //   切換好幾次；但仍然要攔下，免得空白鍵連發時頁面往下捲。
  if (e.repeat && !act.repeat) { e.preventDefault(); return }
  const fn = KB_HANDLERS[hit.id]
  if (!fn || fn(hit.coarse) === false) return
  e.preventDefault()
}


/**
 * 把主要選取的字推一格：整字移動或調左右邊界（←→、[ ]、四顆邊界按鈕共用）。
 *
 * ★夾限沿用拖曳的 applyDrag★ 不吃到鄰字、不短於 MIN_WORD_MS —— 鍵盤與
 *   滑鼠用同一套規則，否則同一個字用兩種方式調會得到不同的極限。
 */
function nudgeSelected (mode, dir, coarse) {
  if (!isTimeline || !S.selected) return false
  const { word, line } = S.selected
  const { prev, next } = neighborsOf(word)
  const s0 = word.start_ms, e0 = word.end_ms
  pushUndo()
  applyDrag(word, mode, s0, e0, (coarse ? KB.steps.coarse : KB.steps.fine) * dir, prev, next)
  if (word.start_ms === s0 && word.end_ms === e0) {
    // ★沒動到就不留復原紀錄★ 頂到邊界還按住不放的話，會堆出幾十筆
    //   「什麼都沒變」的復原，之後 Ctrl+Z 要按好多下才看得到效果。
    S.undoStack.pop(); updateUndoButton()
    flashSelNote(edgeBlockedReason(mode, dir))
    return   // 仍然攔下按鍵：方向鍵不該因為頂到邊界就改去捲動頁面
  }
  word.locked = true
  recomputeLine(line)
  drawTimeline(); renderLineList(); renderSelInfo()
  schedulePreview(); scheduleAutosave()
}


/** 推不動的原因 —— 講清楚是撞到鄰字還是已經最短，使用者才知道下一步。 */
function edgeBlockedReason (mode, dir) {
  if (mode === 'resize-start' && dir > 0) return `已經是最短長度（${MIN_WORD_MS} 毫秒）`
  if (mode === 'resize-end' && dir < 0) return `已經是最短長度（${MIN_WORD_MS} 毫秒）`
  return dir < 0 ? '已經貼到前一個字（或歌曲開頭）' : '已經貼到後一個字（或歌曲結尾）'
}


// 選取提示列的暫時附註（例如「已經貼到前一個字」），1.6 秒後自動消失
let selNoteTimer = null

function flashSelNote (msg) {
  S.selNote = msg
  renderSelInfo()
  clearTimeout(selNoteTimer)
  selNoteTimer = setTimeout(() => { S.selNote = null; renderSelInfo() }, 1600)
}


/** 改選前／後一個字（跨行）。沒選任何字時，從播放頭所在的字開始。 */
function selectAdjacentWord (dir) {
  if (!isTimeline) return false
  const flat = flatWords()
  if (!flat.length) return false
  let i = S.selected ? flat.findIndex(f => f.word === S.selected.word) : -1
  if (i < 0) {
    // ★第一次按＝選到播放頭所在（或之後第一個）的字★ 而不是從第一個字
    //   開始 —— 使用者多半是停在想調的地方才伸手去按
    const t = ($('#video')?.currentTime ?? 0) * 1000
    i = flat.findIndex(f => f.word.end_ms > t)
    if (i < 0) i = flat.length - 1
  } else {
    i = Math.max(0, Math.min(flat.length - 1, i + dir))
  }
  const { line, word } = flat[i]
  S.multi.clear()
  S.selected = { line, word, mode: 'move' }
  revealWord(word)
  drawTimeline(); renderSelInfo()
}


// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 問題跳轉：◀ 第 3／27 個 ▶ ★★（2026-10-10，參考 karaoke-gen 的       ║
// ║   GapNavigator）                                                     ║
// ║                                                                      ║
// ║ 時間軸上標了紅框、S6 的警告也講了「第 12 行被擠在一起」，但使用者得  ║
// ║ 自己沿著整首歌捲過去找。這裡把所有「該去看一下」的地方排成一串，     ║
// ║ 一鍵跳到下一個（選取那個字、捲過去、播放頭停在它前面一點）。         ║
// ║                                                                      ║
// ║ 清單來源（★前端不自己判斷對不對，只收集已經有的判斷★）：            ║
// ║   · 信心度 < 0.30 的字（紅框）—— 同一行連在一起的算一個，不然一句    ║
// ║     五個紅框要按五次                                                 ║
// ║   · S6 的行級警告：擠在一起、孤立、太長、順序倒退（job 的 S6 meta）  ║
// ║   · 少寫一段重複的那幾段有人聲沒字幕的地方（missing_repeat.suspects）║
// ║ ★鎖定的字不算★ 拖過、推過、手動鎖過的字都會鎖定 —— 等於「看過了」， ║
// ║   清單越修越短，修完就是 0。                                         ║
// ║ ★「下一個」以目前位置為準★（選取的字，沒選就是播放頭），不是記一個 ║
// ║   流水號 —— 使用者在中間自己點了別處，下一個就從那裡往後找。         ║
// ╚══════════════════════════════════════════════════════════════════════╝
const ISSUE_LABEL = {
  conf: '信心度低', crammed: '字擠在一起', stranded: '整行孤立在遠處',
  long: '這行太長', order: '這行跑到前面去', missing: '有人聲卻沒字幕', unsung: '這行可能沒唱',
}


function buildIssues () {
  const out = []
  const lines = S.doc?.lines ?? []
  for (const line of lines) {
    let run = null
    line.words.forEach((w, wi) => {
      const bad = (w.confidence ?? 1) < 0.30 && !w.locked
      if (bad && !run) {
        run = { kind: 'conf', ms: w.start_ms, line, word: w, n: 1 }
        out.push(run)
      } else if (bad) run.n++
      else run = null
    })
  }
  const meta = S.job?.stages?.S6_align?.meta ?? {}
  const byIndex = new Map(lines.map(l => [l.index, l]))
  const lineKinds = [['crammed_lines', 'crammed'], ['stranded_lines', 'stranded'],
    ['over_long_lines', 'long'], ['out_of_order_lines', 'order'], ['unsung_lines', 'unsung']]
  for (const [key, kind] of lineKinds) {
    for (const o of meta[key] ?? []) {
      const line = byIndex.get(o.index)
      if (!line?.words?.length || line.words.every(w => w.locked)) continue
      out.push({ kind, ms: line.words[0].start_ms, line, word: line.words[0] })
    }
  }
  for (const m of meta.missing_repeat?.suspects ?? []) {
    out.push({ kind: 'missing', ms: m.start_ms, endMs: m.end_ms })
  }
  return out.sort((a, b) => a.ms - b.ms)
}


/** 有待確認的「行」有幾行（2026-10-23 critique P1）—— 一行裡連續的紅框、同一行又被 S6 標了，都只算一行。
 *  ★與 app/core/quality.py 的 issue_lines 同一個判準★（test_quality_summary 拿同一批資料比對兩邊）。
 *  有人聲卻沒字幕的洞不屬於任何一行，不算在這裡。 */
function issueLineCount (list) {
  return new Set(list.filter(x => x.line).map(x => x.line.index)).size
}


/** 目前位置（ms）：選取的字，沒選就是播放頭。 */
function issueCursorMs () {
  if (S.selected) return S.selected.word.start_ms
  return Math.round(($('#video')?.currentTime ?? 0) * 1000)
}


function gotoIssue (dir) {
  if (!isTimeline) return false
  const list = buildIssues()
  if (!list.length) { flashSelNote('沒有待確認的地方了'); return }
  const cur = issueCursorMs()
  let k
  if (dir > 0) {
    k = list.findIndex(x => x.ms > cur)
    if (k < 0) k = 0                       // 到底了就繞回第一個
  } else {
    k = list.findLastIndex(x => x.ms < cur)
    if (k < 0) k = list.length - 1
  }
  const it = list[k]
  S.multi.clear()
  if (it.word) {
    S.selected = { line: it.line, word: it.word, mode: 'move' }
    revealWord(it.word)
  } else {
    // 沒有字可選（有人聲沒字幕的洞）：取消選取，時間軸捲到那裡
    S.selected = null
    centerTimelineOn(it.ms)
  }
  // ★播放頭停在它前面一點★ 按播放就能聽到前一兩個字接進來，比較好判斷
  seekToMs(Math.max(0, it.ms - 1500))
  S.issueAt = { k, n: list.length, kind: it.kind, extra: it.n }
  drawTimeline(); renderSelInfo()
}


function renderIssueNav () {
  const el = $('#issueLabel')
  if (!el) return
  const list = buildIssues()
  const prev = $('#issuePrev'), next = $('#issueNext')
  if (prev) prev.disabled = !list.length
  if (next) next.disabled = !list.length
  const pk = KB.bindings.byAction.prevIssue, nk = KB.bindings.byAction.nextIssue
  const help = '待確認的地方：紅框（信心度低）、S6 對齊時有警告的行、有人聲卻沒字幕的地方；鎖定的字不算。'
    + '多數歌會有幾十處、大部分其實是對的 —— 聽過沒問題就按那一行的「標為看過」'
    + (pk || nk ? `。快捷鍵 ${formatCombo(pk)}／${formatCombo(nk)}` : '')
  if (!list.length) { el.textContent = '✓ 0'; el.title = help; return }
  // 點數字看說明（wireIssueHelp）—— 滑鼠停留的說明也提一句，找得到
  const more = '\n（點這個數字看說明與已看過幾行）'
  // ★標籤只放數字★ 實測 1760px 寬時「第 12／187 個：整行孤立在遠處」會把工具列
  //   擠成兩排，影片跟著縮小（這一頁的高度就是影片的大小）。是哪一種問題放在
  //   滑鼠停留的說明裡。剛跳過去的那一個還在清單裡就顯示「k／N」，否則顯示總數。
  const at = S.issueAt
  const cur = at && S.selected ? list.findIndex(x => x.word === S.selected.word) : -1
  if (cur >= 0) {
    const it = list[cur]
    el.textContent = `${cur + 1}／${list.length}`
    el.title = `第 ${cur + 1} 個：${ISSUE_LABEL[it.kind]}`
      + (it.kind === 'conf' && it.n > 1 ? `（連續 ${it.n} 字）` : '') + '\n' + help + more
  } else {
    // ★平常顯示「行」★（2026-10-23 critique P1）「⚠ 53」在 35 行的歌上看起來像 53 個錯；
    //   「⚠ 9 行」講的是要聽幾行。按 ◀ ▶ 跳的時候（上面那段）照舊是第 k／N 處
    const nl = issueLineCount(list)
    const holes = list.length - list.filter(x => x.line).length
    el.textContent = nl ? `⚠ ${nl} 行` : `⚠ ${holes} 處`
    el.title = (nl ? `${nl} 行建議聽一下` : '') + (nl && holes ? '，' : '')
      + (holes ? `${holes} 處有人聲卻沒字幕` : '')
      + `（按 ◀ ▶ 一處一處跳，共 ${list.length} 處）\n` + help + more
  }
}


// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 🔇 伴奏的和聲：保留和聲＋和聲靜音時段 ★★（2026-10-10，§4.4.3）     ║
// ║                                                                      ║
// ║ 視窗裡改的是一份暫存（BD.work），按「儲存」才送 POST /style。         ║
// ║ ★兩個都屬於 S4★ 後端 apply_spec_change 會把 S4 之後重設為待重跑，    ║
// ║   這一頁的「套用並重壓」就會重新做伴奏；歌詞與時間一個都不動。       ║
// ║ ★時間軸上畫出已儲存的靜音段★（紫色細帶）—— 看得到才知道設在哪裡。   ║
// ╚══════════════════════════════════════════════════════════════════════╝
const BD = { work: [] }


/** 「1:23.4」或「83.4」→ 毫秒；看不懂回 null。 */
function parseClockMs (text) {
  const t = String(text ?? '').trim()
  if (!t) return null
  const m = t.match(/^(?:(\d+):)?(\d+(?:\.\d+)?)$/)
  if (!m) return null
  return Math.round(((m[1] ? +m[1] * 60 : 0) + +m[2]) * 1000)
}


function savedBackingMute () {
  return S.job?.spec?.keep_backing ? (S.job.spec.backing_mute ?? []) : []
}


function renderBackingList () {
  const box = $('#bkList')
  if (!box) return
  box.innerHTML = BD.work.map((m, i) => `
    <div class="row bk-row" data-i="${i}" style="gap:6px;margin:4px 0">
      <input type="text" class="bk-s" value="${fmtClock(m.start_ms)}" style="width:6.5em" aria-label="開始">
      <button class="btn tiny" type="button" data-act="nowS" title="填入目前播放的位置">⏱</button>
      <span class="hint">到</span>
      <input type="text" class="bk-e" value="${fmtClock(m.end_ms)}" style="width:6.5em" aria-label="結束">
      <button class="btn tiny" type="button" data-act="nowE" title="填入目前播放的位置">⏱</button>
      <button class="btn tiny" type="button" data-act="play" title="從這段前 1 秒開始播（純伴奏）">▶</button>
      <button class="btn tiny" type="button" data-act="del" title="刪除這一段">✕</button>
    </div>`).join('')
  $('#bkEmpty')?.classList.toggle('hidden', BD.work.length > 0)
}


/** 輸入框 → BD.work（失焦或儲存前呼叫）。看不懂的留著原值，儲存時再擋。 */
function readBackingInputs () {
  for (const row of $$('#bkList .bk-row')) {
    const m = BD.work[+row.dataset.i]
    const s0 = parseClockMs(row.querySelector('.bk-s').value)
    const e0 = parseClockMs(row.querySelector('.bk-e').value)
    m._bad = s0 == null || e0 == null || e0 <= s0
    if (!m._bad) { m.start_ms = s0; m.end_ms = e0 }
  }
}


async function openBackingDialog () {
  BD.work = (S.job?.spec?.backing_mute ?? []).map(m => ({ start_ms: m.start_ms, end_ms: m.end_ms }))
  $('#bkKeep').checked = !!S.job?.spec?.keep_backing
  $('#bkMsg').textContent = ''
  renderBackingList()
  $('#backingDlg').showModal()
  // 模型裝了沒：與製作頁同一個來源（/api/models 的 backing），不另抄清單
  try {
    const m = await api('/api/models')
    const bv = m.backing ?? []
    $('#bkModelWarn').classList.toggle('hidden', !bv.some(x => !x.installed))
  } catch { /* 查不到就不顯示，不擋儲存 */ }
}


async function saveBackingDialog () {
  readBackingInputs()
  const bad = BD.work.findIndex(m => m._bad)
  if (bad >= 0) {
    $('#bkMsg').textContent = `第 ${bad + 1} 段的時間看不懂、或結束沒有晚於開始`
    return
  }
  const body = {
    keep_backing: $('#bkKeep').checked,
    backing_mute: BD.work.map(m => ({ start_ms: m.start_ms, end_ms: m.end_ms }))
      .sort((a, b) => a.start_ms - b.start_ms),
  }
  try {
    await api(`/api/jobs/${encodeURIComponent(S.songId)}/style`, { method: 'POST', body })
  } catch (e) { $('#bkMsg').textContent = `儲存失敗：${e.message}`; return }
  Object.assign(S.job.spec, body)
  $('#backingDlg').close()
  drawTimeline()
  toast(body.keep_backing
    ? '已儲存。按「套用並重壓」重新做伴奏後才聽得到（歌詞時間不動）'
    : '已儲存：伴奏不含和聲。按「套用並重壓」後生效', 'ok')
}


function wireBackingDialog () {
  const dlg = $('#backingDlg')
  if (!dlg) return
  $('#backingBtn')?.addEventListener('click', openBackingDialog)
  $('#bkCancel').addEventListener('click', () => dlg.close())
  $('#bkSave').addEventListener('click', saveBackingDialog)
  $('#bkAdd').addEventListener('click', () => {
    readBackingInputs()
    const t = Math.round(($('#video')?.currentTime ?? 0) * 1000)
    BD.work.push({ start_ms: t, end_ms: t + 5000 })
    renderBackingList()
  })
  // 改過時間就收掉上一次的錯誤訊息（否則改對了，紅字還留著）
  $('#bkList').addEventListener('change', () => { readBackingInputs(); $('#bkMsg').textContent = '' })
  $('#bkList').addEventListener('click', e => {
    const b = e.target.closest('button[data-act]')
    if (!b) return
    readBackingInputs()
    const i = +b.closest('.bk-row').dataset.i
    const m = BD.work[i]
    const now = Math.round(($('#video')?.currentTime ?? 0) * 1000)
    if (b.dataset.act === 'del') BD.work.splice(i, 1)
    else if (b.dataset.act === 'nowS') m.start_ms = now
    else if (b.dataset.act === 'nowE') m.end_ms = now
    else if (b.dataset.act === 'play') {
      setTrack('instrumental')
      seekToMs(Math.max(0, m.start_ms - 1000))
      const v = $('#video')
      if (v?.paused) clickIfEnabled('#playPause')
      return
    }
    renderBackingList()
  })
}


function wireIssueNav () {
  $('#issuePrev')?.addEventListener('click', () => gotoIssue(-1))
  $('#issueNext')?.addEventListener('click', () => gotoIssue(1))
  wireIssueHelp()
  renderIssueNav()
}

/* ── 待確認的就地說明（2026-10-17 再評估 P2）────────────────────────────
 * 「多數是對的、播一遍按標為看過就好」原本只寫在批次佇列頁，真正處理的這一頁只有「⚠ 113」——
 * 第一次用的人看到三位數就以為做壞了。點數字（或 Enter／空白鍵）開一個浮在畫面上的說明：
 *   · 這是什麼、要處理到什麼程度
 *   · 已看過幾行／共幾行（與批次佇列「看過 x／y 行」同一個算法：整行的字都鎖定）
 * ★浮層 position: fixed，不推擠版面★ 工具列高度就是影片大小，不能多一行。 */
function reviewedLines () {
  const timed = (S.doc?.lines ?? []).filter(l => l.words?.length)
  return { done: timed.filter(l => l.words.every(w => w.locked)).length, total: timed.length }
}

function wireIssueHelp () {
  const el = $('#issueLabel')
  if (!el) return
  el.setAttribute('role', 'button')
  el.tabIndex = 0
  el.classList.add('tl-issue-count')
  const pop = document.createElement('div')
  pop.id = 'issueHelp'
  pop.className = 'tl-issue-help hidden'
  pop.setAttribute('role', 'dialog')
  pop.setAttribute('aria-label', '待確認是什麼')
  document.body.appendChild(pop)
  const close = () => { pop.classList.add('hidden'); el.setAttribute('aria-expanded', 'false') }
  const open = () => {
    const list = buildIssues()
    const nl = issueLineCount(list)
    const { done, total } = reviewedLines()
    // ★以行講、下一步放最前面★（2026-10-23 critique P1）原本「待確認 53 處」—— 數字像錯誤清單
    pop.innerHTML = `<b>${nl} 行建議聽一下 ＝ AI 對齊時沒把握的地方</b>`
      + '<p><b>大部分其實是對的</b>，不需要每一處都修。最快的方式是按左上的「▶ 快速檢查」：'
      + '一行一行播，沒問題就按 Enter；也可以自己播、按那一行的「標為看過」。真的不對再拖字調整。</p>'
      + `<p class="tl-issue-prog">已看過 <b>${done}</b>／${total} 行`
      + `<span class="bar"><i style="width:${total ? Math.round(done / total * 100) : 0}%"></i></span></p>`
      + '<p class="hint">◀ ▶ 會一處一處跳過去。紅框＝信心度低、⛔＝特別沒把握；鎖定的字不算。</p>'
    const r = el.getBoundingClientRect()
    pop.classList.remove('hidden')
    // 對齊數字的下方；靠右放不下就往左挪（浮在影片上也沒關係，點別處就關）
    const w = pop.offsetWidth
    pop.style.left = `${Math.max(8, Math.min(r.left, innerWidth - w - 8))}px`
    pop.style.top = `${r.bottom + 6}px`
    el.setAttribute('aria-expanded', 'true')
  }
  const toggle = () => (pop.classList.contains('hidden') ? open() : close())
  el.addEventListener('click', e => { e.stopPropagation(); toggle() })
  el.addEventListener('keydown', e => {
    // ★不讓按鍵傳到頁面★ 空白鍵是播放／暫停的快捷鍵
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); toggle() }
    if (e.key === 'Escape') close()
  })
  document.addEventListener('click', e => { if (!pop.contains(e.target)) close() })
  addEventListener('keydown', e => { if (e.key === 'Escape' && !pop.classList.contains('hidden')) close() })
  addEventListener('resize', close)
}


/** 字在時間軸的可視範圍外（左右各留 10%）時才捲過去，捲到置中。 */
function revealWord (word) {
  const box = $('#tlScroll')
  if (!box) return
  const x1 = msToX(word.start_ms), x2 = msToX(word.end_ms)
  const margin = box.clientWidth * 0.1
  if (x1 < box.scrollLeft + margin || x2 > box.scrollLeft + box.clientWidth - margin) {
    box.scrollLeft = Math.max(0, (x1 + x2) / 2 - box.clientWidth / 2)
  }
}


/** Esc（或自訂的鍵）：由內而外一層一層取消 —— 右鍵選單 → 選取的行 → 選取的字。 */
function clearSelectionStep () {
  if (!isTimeline) return false
  const ctx = $('#ctxMenu')
  if (ctx && !ctx.classList.contains('hidden')) { hideCtxMenu(); return }
  const lctx = $('#lineCtx')
  if (lctx && !lctx.classList.contains('hidden')) { lctx.classList.add('hidden'); return }
  if (S.lineSel.size) { clearLineSel(); return }
  if (S.multi.size || S.selected) {
    S.multi.clear(); S.selected = null
    drawTimeline(); renderSelInfo()
    return
  }
  return false          // 什麼都沒選：不攔，讓 Esc 照常作用（例如退出全螢幕）
}


function toggleLockSelected () {
  if (!isTimeline) return false
  const ws = selectedWords()
  if (!ws.length) { toast('先選取要鎖定／解鎖的字', 'warn'); return }
  // 全部都鎖著才解鎖，其餘一律鎖上 —— 與多數編輯器的「切換」一致
  const lock = !ws.every(w => w.locked)
  pushUndo()
  for (const w of ws) w.locked = lock
  drawTimeline(); scheduleAutosave()
  toast(lock ? `已鎖定 ${ws.length} 個字`
             : `已解鎖 ${ws.length} 個字，下次重新對齊時會被覆蓋`, 'ok')
}


function splitMergeSelected (kind) {
  if (!isTimeline) return false
  if (S.multi.size > 1) { toast('拆字／合字一次只能處理一個字，請只選一個', 'warn'); return }
  if (!S.selected) { toast('先點選一個字', 'warn'); return }
  const { line, word } = S.selected
  if (kind === 'merge' && !nextWordInLine(line, word)) {
    toast('這是這一行的最後一個字，後面沒有字可以合併', 'warn')
    return
  }
  const n = line.words.length
  pushUndo()
  if (kind === 'split') splitWord(line, word)
  else mergeWord(line, word)
  // splitWord 在字太短時會拒絕並自己提示 —— 沒拆成就把那筆復原收回來
  if (line.words.length === n) { S.undoStack.pop(); updateUndoButton(); return }
  drawTimeline(); renderLineList(); renderSelInfo()
  schedulePreview(); scheduleAutosave()
}


/** 聲部快捷鍵：選了行就套在行上（與行清單工具列相同），否則套在選取的字。 */
function applySingerShortcut (sid) {
  if (!isTimeline) return false
  if (S.lineSel.size) { applySingerToLines(selectedLines(), sid); return }
  const ws = selectedWords()
  if (!ws.length) { toast('先選取歌詞行或字，再指定聲部', 'warn'); return }
  pushUndo()
  applySingerToWords(ws, sid)
  drawTimeline(); renderLineList(); renderSelInfo()
  schedulePreview(); scheduleAutosave()
}


/**
 * 把目前的快捷鍵寫進按鈕的 title，讓滑鼠停在按鈕上就看得到。
 * ★原本的 title 存進 data-title-base★ 每次重寫都從它出發，不會越疊越長。
 */
function refreshShortcutHints () {
  for (const el of $$('[data-kbd]')) applyKbdTitle(el)
  if (isTimeline) renderLineSel()        // 行清單的說明文字寫著「Esc 取消選取」
}


/** 一顆按鈕的 title ＝ 原本的說明 ＋ 步距（推一格的動作）＋ 目前的快捷鍵。 */
function applyKbdTitle (el) {
  if (!el?.dataset.kbd) return
  if (el.dataset.titleBase === undefined) {
    // 中文原文（英文模式下讀到的是英文，記下來之後切回中文就換不回來）
    el.dataset.titleBase = srcAttr(el, 'title') || srcText(el).trim()
  }
  const id = el.dataset.kbd
  const act = ACTIONS.find(a => a.id === id)
  const combo = KB.bindings.byAction[id]
  let t = el.dataset.titleBase
  if (act?.step) t += `（一次 ${KB.steps.fine} 毫秒；Shift＋點 ${KB.steps.coarse} 毫秒）`
  // 樣式設定頁沒有 ⌨ 按鈕 —— 那一頁不要叫人去按一個不存在的東西
  t += combo ? `　快捷鍵：${formatCombo(combo)}`
             : (isTimeline ? '　快捷鍵：未設定（⌨ 可設定）' : '')
  el.title = t
}


function wireEdgeButtons () {
  for (const [id, [mode, dir]] of Object.entries(EDGE_BUTTONS)) {
    const b = $('#' + id)
    // Shift＋點＝粗調，與鍵盤的 Shift 同一個規則
    if (b) b.onclick = e => nudgeSelected(mode, dir, e.shiftKey)
  }
}


// ── 試聽選取的字（2026-09-22 使用者要求）────────────────────────────────
// ★對齊歌詞時最需要的就是這個★ 光看波形分不出「這個字是不是唱在這裡」，
//   單獨聽那 0.3 秒就一翻兩瞪眼。
//
// ★時鐘是 #video，不是那兩條音軌★ 兩條音軌是跟著 video 走的
//   （見 wirePlaybackControls 的方框）—— 直接去動 audio 元素，畫面不會跟，
//   而且下一次 syncTracks 會把它拉回去。
let auditionTimer = null


function stopAudition () {
  if (auditionTimer) { clearTimeout(auditionTimer); auditionTimer = null }
  const btn = $('#auditionBtn')
  if (btn) btn.textContent = '▶ 試聽'
}


/** 要試聽的時間範圍：多選時涵蓋全部，單選就是那一個字。 */
function auditionRange () {
  const ws = S.multi.size ? [...S.multi] : (S.selected ? [S.selected.word] : [])
  if (!ws.length) return null
  return {
    start: Math.min(...ws.map(w => w.start_ms)),
    end: Math.max(...ws.map(w => w.end_ms)),
    n: ws.length,
  }
}


function auditionSelected () {
  const video = $('#video')
  if (!video) return
  // 播放中再按一次＝停（按鈕與快捷鍵都走這裡）
  if (auditionTimer) { stopAudition(); video.pause(); return }

  const r = auditionRange()
  if (!r) { toast('先點一個字（或框選幾個字）再試聽', 'warn'); return }
  if (r.end <= r.start) { toast('這個字的長度是 0，先把它拉開一點', 'warn'); return }

  const rate = video.playbackRate || 1
  const startS = r.start / 1000
  const go = () => {
    video.play().catch(() => {})
    // ★用 setTimeout 而不是 timeupdate★ timeupdate 大約 250ms 才發一次，
    //   而一個字常常只有 300ms —— 等它回報時早就播過頭了。
    auditionTimer = setTimeout(() => {
      auditionTimer = null          // 先清再 pause，免得 pause 事件又清一次
      video.pause()
      const btn = $('#auditionBtn')
      if (btn) btn.textContent = '▶ 試聽'
    }, (r.end - r.start) / rate)
    const btn = $('#auditionBtn')
    if (btn) btn.textContent = '⏹ 停止'
  }
  // ★seek 是非同步的★ 立刻 play 會從舊位置開始播，聽到的是別的字。
  if (Math.abs(video.currentTime - startS) < 0.005) go()
  else {
    video.addEventListener('seeked', go, { once: true })
    video.currentTime = startS
  }
}


function wireKeyboard () {
  window.addEventListener('keydown', onKeydown)
  // ★設定視窗的錄製要掛在 window 的捕獲階段★ 按「變更」之後整張清單會重畫，
  //   原本有焦點的按鈕被換掉、焦點掉回 body —— 掛在 dialog 上的監聽器就收不到。
  window.addEventListener('keydown', onKbdRecordKey, true)
  loadShortcuts()
  if (isTimeline) {
    wireEdgeButtons()
    wireKbdDialog()
    // ★打點模式的按鍵也掛在捕獲階段★ 要搶在一般快捷鍵（空白鍵＝播放）之前，
    //   而且焦點停在某顆按鈕上時，空白鍵不可以變成「按那顆按鈕」
    window.addEventListener('keydown', onTapKeydown, true)
    window.addEventListener('keyup', onTapKeyup, true)
  }
}


// ── 快捷鍵設定視窗（2026-09-24）──────────────────────────────────────
// 視窗裡改的是一份暫存（KD.work），按「儲存」才寫進偏好檔、才生效；
// 「取消」或 Esc 關掉就什麼都沒變。
const KD = {
  work: null,        // { 動作 id: 組合鍵 }（完整一份，不是只有改過的）
  recording: null,   // 正在錄哪個動作
  pending: null,     // 錄到一個已被佔用的鍵，等使用者決定：{ id, combo, takenBy }
  escGuardUntil: 0,  // 錄製中按 Esc 之後的一小段時間內，擋掉 <dialog> 自己的關閉
}


function wireKbdDialog () {
  const dlg = $('#kbdDlg')
  if (!dlg) return
  $('#kbdBtn').onclick = openKbdDialog
  $('#kbdCancel').onclick = () => dlg.close()
  $('#kbdSave').onclick = saveKbdDialog
  $('#kbdResetAll').onclick = () => {
    KD.work = defaultBindings()
    KD.recording = null; KD.pending = null
    $('#kbdFine').value = DEFAULT_STEPS.fine
    $('#kbdCoarse').value = DEFAULT_STEPS.coarse
    renderKbdList()
    setKbdMsg('已全部恢復內建（按「儲存」才會生效）', '')
  }
  $('#kbdList').addEventListener('click', onKbdListClick)
  // ★錄製中按 Esc 只取消錄製，不關視窗★ 原生 <dialog> 收到 Esc 會觸發
  //   cancel 並關閉 —— 使用者只是想放棄這一次錄製，不是整個視窗。
  //   ★還要多看一個時間窗★ 錄製中按 Esc 時，keydown 先到 onKbdRecordKey、
  //   錄製已經被取消了；瀏覽器若接著仍送出 cancel，這裡看到的 recording
  //   已是 null —— 沒有這個時間窗，視窗會跟著被關掉。
  dlg.addEventListener('cancel', e => {
    if (KD.recording || KD.pending || performance.now() < KD.escGuardUntil) {
      e.preventDefault()
      if (KD.recording || KD.pending) stopKbdRecording()
    }
  })
  dlg.addEventListener('close', () => { KD.recording = null; KD.pending = null })
}


function openKbdDialog () {
  KD.work = { ...KB.bindings.byAction }
  KD.recording = null; KD.pending = null
  $('#kbdFine').value = KB.steps.fine
  $('#kbdCoarse').value = KB.steps.coarse
  setKbdMsg('', '')
  renderKbdList()
  $('#kbdDlg').showModal()
}


function setKbdMsg (msg, kind = 'warn') {
  const el = $('#kbdMsg')
  if (!el) return
  el.textContent = msg
  el.className = `hint kbd-msg${kind ? ' ' + kind : ''}`
}


function renderKbdList () {
  const box = $('#kbdList')
  if (!box || !KD.work) return
  const groups = [...new Set(ACTIONS.map(a => a.group))]
  box.innerHTML = groups.map(g =>
    `<h4>${escapeHtml(g)}</h4>`
    + ACTIONS.filter(a => a.group === g).map(kbdRowHtml).join('')).join('')
  // 錄製中：焦點放回那一列的按鈕（鍵盤使用者才找得到自己在哪）
  if (KD.recording) box.querySelector(`[data-id="${KD.recording}"] [data-kact="record"]`)?.focus()
}


function kbdRowHtml (a) {
  const c = KD.work[a.id] ?? ''
  const rec = KD.recording === a.id
  const changed = c !== a.key
  const pend = KD.pending?.id === a.id ? KD.pending : null
  const cls = ['kbd-key', c || rec ? '' : 'unset', changed ? 'changed' : ''].filter(Boolean).join(' ')
  const keyText = rec ? '請按下組合鍵…' : formatCombo(c)
  const note = pend
    ? `<div class="kbd-note">${escapeHtml(formatCombo(pend.combo))} 目前是「${escapeHtml(actionLabel(pend.takenBy))}」的快捷鍵。
         <button class="btn" type="button" data-kact="take">改給這一項（那一項變成未設定）</button>
         <button class="btn" type="button" data-kact="drop">算了</button></div>`
    : ''
  return `<div class="kbd-row${rec ? ' recording' : ''}" data-id="${a.id}">
    <span class="kbd-name">${escapeHtml(a.label)}${a.step ? ' <span class="hint">（Shift＝粗調）</span>' : ''}${a.page === 'timeline' ? '' : ' <span class="hint">（兩頁通用）</span>'}</span>
    <kbd class="${cls}">${escapeHtml(keyText)}</kbd>
    <span class="kbd-acts">
      <button class="btn" type="button" data-kact="record">${rec ? '取消' : '變更'}</button>
      <button class="btn" type="button" data-kact="clear"${c ? '' : ' disabled'} title="不指定快捷鍵">清除</button>
      <button class="btn" type="button" data-kact="reset"${changed ? '' : ' disabled'}
              title="恢復內建：${escapeHtml(formatCombo(a.key))}" aria-label="恢復內建">↺</button>
    </span>${note}
  </div>`
}


function onKbdListClick (e) {
  const btn = e.target.closest('button[data-kact]')
  if (!btn) return
  const id = btn.closest('.kbd-row')?.dataset.id
  const a = ACTIONS.find(x => x.id === id)
  if (!a) return
  const kact = btn.dataset.kact
  if (kact === 'record') {
    if (KD.recording === id) { stopKbdRecording(); return }
    KD.recording = id; KD.pending = null
    setKbdMsg(`正在設定「${a.label}」：直接按下想要的組合（Esc 取消）`, '')
  } else if (kact === 'clear') {
    KD.work[id] = ''; KD.recording = null; KD.pending = null
    setKbdMsg(`「${a.label}」已改成未設定`, '')
  } else if (kact === 'reset') {
    KD.recording = null; KD.pending = null
    assignKbd(id, a.key, { fromReset: true })
    return
  } else if (kact === 'take' && KD.pending) {
    const { combo, takenBy } = KD.pending
    KD.work[takenBy] = ''
    KD.pending = null
    assignKbd(id, combo)
    setKbdMsg(`已改給「${a.label}」；「${actionLabel(takenBy)}」現在是未設定`, '')
    return
  } else if (kact === 'drop') {
    KD.pending = null
    setKbdMsg('', '')
  }
  renderKbdList()
}


function stopKbdRecording () {
  KD.recording = null; KD.pending = null
  setKbdMsg('', '')
  renderKbdList()
}


/** 錄製：設定視窗開著且正在錄某一項時，下一個組合鍵就是答案。 */
function onKbdRecordKey (e) {
  const dlg = $('#kbdDlg')
  if (!dlg?.open || !KD.recording) return
  // ★一律攔下★ 錄製中按的任何鍵都不該觸發別的事（空白鍵按到按鈕、Tab 移焦點…）
  e.preventDefault(); e.stopPropagation()
  if (e.code === 'Escape' && !e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey) {
    KD.escGuardUntil = performance.now() + 400
    stopKbdRecording()
    return
  }
  const combo = comboFromEvent(e)
  if (!combo) return                     // 只按了修飾鍵：繼續等下一個鍵
  assignKbd(KD.recording, combo)
}


/** 把組合鍵指定給某個動作；撞鍵時先問，不直接搶。 */
function assignKbd (id, combo, { fromReset = false } = {}) {
  const a = ACTIONS.find(x => x.id === id)
  if (!combo) {                          // 內建本來就是「未設定」的恢復
    KD.work[id] = ''
    KD.recording = null
    renderKbdList()
    setKbdMsg(`「${a.label}」已恢復內建（未設定）`, '')
    return
  }
  const chk = checkCombo(combo, id, KD.work)
  if (!chk.ok) { setKbdMsg(chk.reason); return }   // 保持錄製狀態，讓使用者換一個
  KD.recording = null
  if (chk.takenBy) {
    KD.pending = { id, combo, takenBy: chk.takenBy }
    renderKbdList()
    setKbdMsg(`${formatCombo(combo)} 已經被「${actionLabel(chk.takenBy)}」使用`)
    return
  }
  KD.work[id] = combo
  renderKbdList()
  const done = fromReset ? `「${a.label}」已恢復內建：${formatCombo(combo)}`
                         : `「${a.label}」改成 ${formatCombo(combo)}`
  if (chk.shadows) {
    setKbdMsg(`${done}。注意：這會蓋掉「${actionLabel(chk.shadows)}」的 Shift 粗調`)
  } else if (chk.shadowedBy) {
    setKbdMsg(`${done}。注意：「${actionLabel(chk.shadowedBy)}」用了 Shift＋這個鍵，`
              + '所以這一項按 Shift 時不會變成粗調')
  } else {
    setKbdMsg(`${done}（按「儲存」才會生效）`, '')
  }
}


async function saveKbdDialog () {
  const fine = clampStep($('#kbdFine').value, DEFAULT_STEPS.fine)
  const coarse = clampStep($('#kbdCoarse').value, DEFAULT_STEPS.coarse)
  if (coarse < fine) { setKbdMsg('「按住 Shift」的步距要比「推一格」大，不然粗調反而比較細'); return }
  const btn = $('#kbdSave')
  btn.disabled = true
  try {
    const p = await api('/api/prefs', {
      method: 'POST',
      body: { timeline_shortcuts: diffFromDefaults(KD.work),
              timeline_step_fine_ms: fine, timeline_step_coarse_ms: coarse },
    })
    // ★伺服器是舊版時，回傳裡不會有這幾個欄位★ 舊版偏好檔只收白名單內的鍵，
    //   新欄位會被安靜丟掉 —— 不講的話使用者會以為存好了，重整後全部不見。
    if (!p || !('timeline_shortcuts' in p)) {
      setKbdMsg('伺服器還是舊版、存不進去：請關掉「ktv-studio.bat」的視窗再重新開一次，然後再按儲存', 'err')
      return
    }
    // ★以伺服器回傳的為準★ 後端會濾掉不合法的項目；照前端自己的版本套用，
    //   畫面上的設定就會跟下次開頁讀到的不一樣。
    applyShortcutPrefs(p)
    refreshShortcutHints()
    renderSelInfo()
    $('#kbdDlg').close()
    toast('快捷鍵已儲存', 'ok')
  } catch (e) {
    setKbdMsg(`儲存失敗：${e.message}`, 'err')
  } finally { btn.disabled = false }
}

export { EDGE_BUTTONS, KB, applyKbdTitle, auditionSelected, renderIssueNav, savedBackingMute,
         stopAudition, wireBackingDialog, wireIssueNav, wireKeyboard }
