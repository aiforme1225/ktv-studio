/* 批次操作、多選、右鍵選單（拆字／合字／聲部）、復原
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, api, fmtTime, toast } from '/static/common.js'
import { formatCombo } from '/static/shortcuts.js'
import { EDGE_BUTTONS, KB, auditionSelected, renderIssueNav } from '/static/editor-keys.js'
import { renderLineList } from '/static/editor-lines.js'
import { schedulePreview, seekToLine } from '/static/editor-preview.js'
import { scheduleAutosave } from '/static/editor-save.js'
import { MIN_WORD_MS, S, SINGER_LABELS, WORDS_Y } from '/static/editor-state.js'
import { currentThemeValues } from '/static/editor-style.js'
import { renderTapPanel, tapGotoLine, tapSession } from '/static/editor-tap.js'
import { canvasPos, drawTimeline, flatWords, hitLockIcon, hitTest, msToX, onContextMenu,
         onHoverCursor, onPointerDown, recomputeLine, syncLineText, unlockWord, wireTimelineView } from '/static/editor-timeline.js'


// ── 批次操作（§7.3）────────────────────────────────────────────────
function wireBatchTools () {
  $('#shiftBack').onclick = () => shiftWords(-Math.abs(Number($('#shiftMs').value) || 50))
  $('#shiftFwd').onclick = () => shiftWords(Math.abs(Number($('#shiftMs').value) || 50))
  $('#snapVad').onclick = snapToVocals
  $('#selClear').onclick = () => { S.multi.clear(); S.selected = null; drawTimeline(); renderSelInfo() }
}


/** 整批平移。★整批一起移，不逐字夾限★ 逐字夾在鄰字邊界內的話，
 *  被擋住的那幾個字會原地不動，整批的相對關係就散掉了 —— 那比「沒移動」
 *  更糟，因為使用者不會發現只有一部分沒跟上。所以先算出整批可移動的
 *  最大量，全部套用同一個位移。
 */
function shiftWords (deltaMs) {
  const words = scopeWords()
  if (!words.length) { toast('請先選取要平移的字', 'err'); return }
  const flat = flatWords()
  const set = new Set(words)
  let lo = -Infinity, hi = Infinity      // 這一批能往前／往後移多少
  for (let i = 0; i < flat.length; i++) {
    const w = flat[i].word
    if (!set.has(w)) continue
    const prev = i > 0 ? flat[i - 1].word : null
    const next = i < flat.length - 1 ? flat[i + 1].word : null
    if (prev && !set.has(prev)) lo = Math.max(lo, prev.end_ms - w.start_ms)
    else if (!prev) lo = Math.max(lo, -w.start_ms)
    if (next && !set.has(next)) hi = Math.min(hi, next.start_ms - w.end_ms)
    else if (!next) hi = Math.min(hi, (S.doc.duration_ms || Infinity) - w.end_ms)
  }
  const applied = Math.max(lo, Math.min(hi, deltaMs))
  if (!applied) { toast('已經頂到相鄰字的邊界，移不動了', 'err'); return }

  pushUndo()
  for (const w of words) { w.start_ms += applied; w.end_ms += applied; w.locked = true }
  for (const line of S.doc.lines) if (line.words.some(w => set.has(w))) recomputeLine(line)
  drawTimeline(); renderLineList()
  schedulePreview(); scheduleAutosave()
  toast(applied === deltaMs
    ? `已平移 ${words.length} 個字 ${applied > 0 ? '+' : ''}${applied} 毫秒`
    : `只能移動 ${applied} 毫秒（再多會撞到相鄰的字）`, 'ok')
}


/** 依人聲重新吸附：把每一行的首字對齊到最近的人聲起點，整行跟著平移。
 *
 * ★只調行首、整行跟著移★ 逐字去貼人聲起點會把行內的相對節奏打散；
 *   而實務上對不準的多半是「整行偏移」（前奏長度判斷錯、對齊器把首字
 *   放歪），修好行首其餘就跟著回位了。
 */
async function snapToVocals () {
  let segs
  try {
    const r = await api(`/api/media/${encodeURIComponent(S.songId)}/segments`)
    segs = r.segments
  } catch (e) { toast(`取得人聲區間失敗：${e.message}`, 'err'); return }
  if (!segs?.length) { toast('找不到人聲區間', 'err'); return }

  const words = new Set(scopeWords())
  const lines = S.doc.lines.filter(l => l.words.length && l.words.some(w => words.has(w)))
  if (!lines.length) { toast('請先選取要吸附的字（或把範圍改成整首）', 'err'); return }

  pushUndo()
  let moved = 0
  for (const line of lines) {
    const head = line.words[0]
    // 找最接近行首的人聲起點
    let best = null
    for (const s of segs) {
      const d = Math.abs(s.start_ms - head.start_ms)
      if (best === null || d < best.d) best = { d, start: s.start_ms }
    }
    // ★差太多就不要動★ 那通常代表這一行本來就在區間中段（連唱），
    //   硬吸到區間起點會把它拉到別句去。
    if (!best || best.d > 3000 || best.d < 20) continue
    const delta = best.start - head.start_ms
    for (const w of line.words) { w.start_ms += delta; w.end_ms += delta; w.locked = true }
    recomputeLine(line)
    moved++
  }
  drawTimeline(); renderLineList()
  schedulePreview(); scheduleAutosave()
  toast(moved ? `已吸附 ${moved} 行到人聲起點` : '沒有需要吸附的行（都已對齊或偏差過大）',
        moved ? 'ok' : '')
}


function onDblClick (e) {
  const { x, y } = canvasPos(e)
  // ★先判斷是不是雙擊在鎖頭圖示上★ 是的話直接解鎖，不要打開文字編輯框
  //   ——鎖頭只占字塊右上角一小塊，其餘地方雙擊仍然是改字（既有行為）。
  const lockedWord = hitLockIcon(x, y)
  if (lockedWord) { unlockWord(lockedWord); return }

  const hit = hitTest(x, y)
  if (!hit) return
  const input = $('#wordEditInput')
  const x1 = msToX(hit.word.start_ms)
  input.style.left = x1 + 'px'
  input.style.top = WORDS_Y + 'px'
  input.style.width = Math.max(40, msToX(hit.word.end_ms) - x1) + 'px'
  input.value = hit.word.text
  input.classList.remove('hidden')
  input.focus(); input.select()

  // ★用 done 旗標擋掉重入★ 把輸入框藏起來（display:none）可能讓瀏覽器
  //   同步觸發 blur，若 Escape 先跑 cleanup() 才移除 blur 監聽，兩者的
  //   先後順序在不同瀏覽器不保證——沒有這個旗標，按 Escape 想放棄編輯，
  //   卻可能被隨後補上的 blur 事件當成「確定」而悄悄套用。
  let done = false
  const commit = () => {
    if (done) return
    done = true
    const next = input.value || hit.word.text
    // ★沒改就什麼都不做★ 打開編輯框又原樣關掉不該在 undo 堆疊裡留一筆空快照
    //   ——那會讓使用者按 Ctrl＋Z 時「看起來沒反應」，得多按一次才撤銷得到
    //   真正想撤的那步。
    const changed = next !== hit.word.text
    if (changed) {
      // ★pushUndo 必須在改動之前★ 它存的是「改動前」的整份 doc。
      //   2026-09-13 修正前這裡完全沒記 undo，一次 Ctrl＋Z 會連前一個
      //   無關的操作（例如剛剛拖過的邊界）一起撤掉。
      pushUndo()
      const oldTokens = hit.line.words.map(w => w.text)
      hit.word.text = next
      syncLineText(hit.line, oldTokens)   // 不同步的話 ASS 斷行會降級成中點硬切
    }
    cleanup()
    drawTimeline(); renderLineList()
    if (changed) { schedulePreview(); scheduleAutosave() }
  }
  const cancel = () => {
    if (done) return
    done = true
    cleanup()
  }
  const onKey = ev => {
    if (ev.key === 'Enter') commit()
    else if (ev.key === 'Escape') cancel()
  }
  function cleanup () {
    input.classList.add('hidden')
    input.removeEventListener('blur', commit)
    input.removeEventListener('keydown', onKey)
  }
  input.addEventListener('blur', commit)
  input.addEventListener('keydown', onKey)
}


// ── 多選（框選 ＋ Ctrl 點選）────────────────────────────────────────
function clearMulti () {
  if (!S.multi.size) return
  S.multi.clear()
  renderSelInfo()
}


/** 目前批次操作要動到哪些字 —— 依工具列的「套用範圍」決定。 */
function scopeWords () {
  const scope = $('#shiftScope').value
  if (scope === 'all') return flatWords().map(f => f.word)
  const picked = S.multi.size
    ? [...S.multi]
    : (S.selected ? [S.selected.word] : [])
  if (scope !== 'line') return picked
  // 「選取字所在的行」：把那幾行的字整行納入
  const lines = new Set()
  for (const { line, word } of flatWords()) if (picked.includes(word)) lines.add(line)
  return flatWords().filter(f => lines.has(f.line)).map(f => f.word)
}


function renderSelInfo () {
  // 四顆邊界按鈕只作用在「主要選取的那一個字」—— 沒選就停用，
  //   免得使用者按了沒反應、以為按鈕壞了
  for (const id of Object.keys(EDGE_BUTTONS)) {
    const b = $('#' + id)
    if (b) b.disabled = !S.selected
  }
  // 沒選取時「選取的字」那組只顯示一句提示（2026-10-16；寬度不變，見 app.css .edge-stack）
  $('.tl-edge')?.classList.toggle('empty', !S.selected)
  const n = S.multi.size
  const el = $('#selInfo')
  if (!el) return
  let t
  if (n) t = `已選取 ${n} 個字`
  else if (S.selected) {
    // ★顯示起訖時間★（2026-09-24）用邊界按鈕／鍵盤一格一格推的時候，
    //   看得到數字才知道推了多少、有沒有頂到邊界
    const w = S.selected.word
    t = `目前選取「${w.text}」${fmtClock(w.start_ms)}–${fmtClock(w.end_ms)}`
      + `（${((w.end_ms - w.start_ms) / 1000).toFixed(2)} 秒）`
  } else t = '尚未選取（Ctrl＋點選加選、Shift＋拖曳框選）'
  if (S.selNote) t += `　⚠ ${S.selNote}`
  el.textContent = t
  renderIssueNav()
  // 說明寫目前真正生效的鍵 —— 使用者改過鍵之後，寫死的「, .」就是錯的
  const pw = KB.bindings.byAction.prevWord, nw = KB.bindings.byAction.nextWord
  el.title = 'Ctrl＋點選加選、Shift＋拖曳框選'
    + (pw || nw ? `；${formatCombo(pw)}／${formatCombo(nw)} 改選前／後一個字` : '')
}


/** 1:23.45 這種寫法 —— 邊界微調要看得到 10ms 的變化，fmtMs 只到秒。 */
// 時間軸的「1:05.46」（實作在 common.fmtTime）
function fmtClock (ms) { return fmtTime(ms, { digits: 2 }) }


function startMarquee (e, x, y) {
  S.marquee = { x0: x, y0: y, x1: x, y1: y }
  const box = $('#tlMarquee')
  box.classList.remove('hidden')
  const move = ev => {
    const p = canvasPos(ev)
    S.marquee.x1 = p.x; S.marquee.y1 = p.y
    const [lo, hi] = [Math.min(x, p.x), Math.max(x, p.x)]
    const [ty, by] = [Math.min(y, p.y), Math.max(y, p.y)]
    box.style.cssText = `left:${lo}px;top:${ty}px;width:${hi - lo}px;height:${by - ty}px`
  }
  const up = ev => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', up)
    box.classList.add('hidden')
    // 被取消（觸控被拿去捲動）就當作沒框：不選任何字（2026-10-17 harden）
    if (ev?.type === 'pointercancel') { S.marquee = null; drawTimeline(); return }
    const [lo, hi] = [Math.min(S.marquee.x0, S.marquee.x1), Math.max(S.marquee.x0, S.marquee.x1)]
    // ★有明顯重疊才算選到★ 要求整個字塊都被框住的話使用者得框得很精準，
    //   而框選的重點是快；但「碰到邊緣就選」又會在框的兩端各多抓一個字
    //   （實測框 5 個字選到 6 個）。取中間：重疊要超過該字寬的四分之一。
    if (hi - lo > 3) {
      for (const { word } of flatWords()) {
        const wx1 = msToX(word.start_ms), wx2 = msToX(word.end_ms)
        const overlap = Math.min(wx2, hi) - Math.max(wx1, lo)
        if (overlap > Math.min(8, (wx2 - wx1) * 0.25)) S.multi.add(word)
      }
    }
    S.marquee = null
    drawTimeline(); renderSelInfo()
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up, { once: true })
  window.addEventListener('pointercancel', up, { once: true })
}


// ── 右鍵選單（§7.3 拆字／合字／聲部指定）──────────────────────────
function hideCtxMenu () { $('#ctxMenu').classList.add('hidden') }


function showCtxMenu (e, hit) {
  const m = $('#ctxMenu')
  const targets = S.multi.size && S.multi.has(hit.word) ? [...S.multi] : [hit.word]
  m.dataset.multi = String(targets.length)
  $('#ctxTitle').textContent = targets.length > 1
    ? `${targets.length} 個字` : `「${hit.word.text}」`
  // 拆字／合字只對單一個字有意義，多選時停用
  m.querySelector('[data-act="split"]').disabled = targets.length > 1
  m.querySelector('[data-act="merge"]').disabled =
    targets.length > 1 || !nextWordInLine(hit.line, hit.word)
  m.classList.remove('hidden')
  // 貼著游標，但不要跑出視窗外
  const r = m.getBoundingClientRect()
  m.style.left = `${Math.min(e.clientX, innerWidth - r.width - 8)}px`
  m.style.top = `${Math.min(e.clientY, innerHeight - r.height - 8)}px`
  S.ctxHit = hit
}


function nextWordInLine (line, word) {
  const i = line.words.indexOf(word)
  return i >= 0 && i < line.words.length - 1 ? line.words[i + 1] : null
}


/** 行清單上按右鍵：一次指定**整行**的聲部（§7.3）。
 *
 * ★在選取範圍內按右鍵 → 對整批；範圍外 → 先改選這一行★（檔案總管的慣例）
 *   不這樣做的話，選了五行、在第六行上按右鍵，使用者無從得知選單會作用在
 *   「那五行」還是「這一行」。改選之後畫面上的反白就是答案。
 */
function showLineCtx (e, line) {
  e.preventDefault()
  const m = $('#lineCtx')
  if (!m) return
  if (!S.lineSel.has(line.index)) {
    S.lineSel = new Set([line.index])
    S.lineAnchor = line.index
    renderLineSel()
  }
  const targets = selectedLines()
  $('#lineCtxTitle').textContent = targets.length > 1
    ? `已選 ${targets.length} 行`
    : `第 ${line.index + 1} 行　${line.text.slice(0, 16)}`
  const del = m.querySelector('[data-act="delete"]')
  if (del) del.textContent = targets.length > 1 ? `🗑 刪除這 ${targets.length} 行` : '🗑 刪除這一行'
  // 清除打點：只在選取的行裡真的有打點時才出現（沒有就別讓人以為有東西可清）
  const ct = m.querySelector('[data-act="clearTap"]')
  if (ct) {
    const n = targets.filter(l => l.tap_start_ms != null).length
    ct.classList.toggle('hidden', n === 0)
    ct.textContent = targets.length > 1 ? `🎹 清除這 ${n} 行的打點` : '🎹 清除打點'
  }
  m.classList.remove('hidden')
  const r = m.getBoundingClientRect()
  m.style.left = `${Math.min(e.clientX, innerWidth - r.width - 8)}px`
  m.style.top = `${Math.min(e.clientY, innerHeight - r.height - 8)}px`
  S.ctxLines = targets
}


function onLineCtxAction (e) {
  const btn = e.target.closest('button[data-act]')
  const lines = S.ctxLines
  $('#lineCtx')?.classList.add('hidden')
  if (!btn || !lines?.length) return
  S.ctxLines = null
  if (btn.dataset.act === 'delete') { deleteLines(lines); return }
  if (btn.dataset.act === 'clearTap') { clearTaps(lines); return }
  applySingerToLines(lines, btn.dataset.act.slice(7) || null)
}


/**
 * 清除逐句打點（2026-10-02 使用者問：「對齊已打點的句子」不想要可以取消嗎）。
 *
 * ★不按「對齊已打點的句子」本來就不會動任何字★ 但打點留在歌詞裡是持久的約束：
 *   之後重跑 S6（例如換了人聲分離模型），跟打點差超過 0.3 秒的句子會被照打點重對
 *   （§6.4.18）。真的不要，就要把打點清掉 —— 行的右鍵選單，搭配「全選」可以整首一起清。
 * ★只清行的打點（tap_start_ms）★ 逐字打點鎖定的字是另一回事（字的右鍵選單可以解鎖），
 *   字的時間一個都不動。整批一個復原步驟。
 */
function clearTaps (lines) {
  const hit = lines.filter(l => l.tap_start_ms != null)
  if (!hit.length) { toast('選取的行沒有打點', ''); return }
  pushUndo()
  for (const l of hit) { l.tap_start_ms = null; S.tapAligned.delete(l.index) }
  drawTimeline(); renderLineList(); renderSelInfo()
  if (S.tapMode) renderTapPanel()
  scheduleAutosave()
  toast(`已清除 ${hit.length === 1 ? `第 ${hit[0].index} 行` : `${hit.length} 行`}的打點`
        + '（字的時間沒動；之後重跑對齊也不會再參考它們。Ctrl＋Z 可以復原）', 'ok')
}


/**
 * 刪除歌詞行（2026-10-02 使用者要求：「找不到刪除此行按鈕」）。
 *
 * ★可以 Ctrl＋Z 復原，所以不再問一次★ 整批只推一個復原步驟。
 * ★其他行的編號不重排★ line.index 是這一行的身分：S6 從 lyrics.s5.json 還原行錨點、
 *   打點對齊送出的句子、已對齊的紀錄都靠它；重排的話後面每一行都會對錯人。
 *   畫面上的「#5」之後會少一號，這是刻意的。
 * ★打點游標要跟著挪★ 刪掉的行在游標前面幾句，游標就往前幾句，才會停在原本那一句。
 */
function deleteLines (lines) {
  if (!lines.length) return
  pushUndo()
  const gone = new Set(lines.map(l => l.index))
  const before = S.doc.lines
  const ses = S.tap
  const shift = ses ? before.slice(0, ses.lineIdx).filter(l => gone.has(l.index)).length : 0
  S.doc.lines = before.filter(l => !gone.has(l.index))
  for (const idx of gone) { S.lineSel.delete(idx); S.tapAligned.delete(idx) }
  if (ses) tapSession().jumpTo(Math.max(0, ses.lineIdx - shift))
  drawTimeline(); renderLineList(); renderSelInfo()
  if (S.tapMode) renderTapPanel()
  schedulePreview(); scheduleAutosave()
  toast(`已刪除 ${lines.length === 1 ? `第 ${lines[0].index + 1} 行` : `${lines.length} 行`}（Ctrl＋Z 可以復原）`, 'ok')
}


/** 把整行搬到 toMs 開頭（字跟著平移、相對節奏不變），用在「整行孤立在遠處」的建議位置。
 *
 * ★2026-10-21 〈開始懂了〉★ S6 的 stranded_lines 會算 suggest_start_ms（錨點旁邊「有人聲、
 *   還沒字幕」那一段的開頭，app/core/pipeline/s6_align.py 的 suggest_stranded_start）——
 *   位置只在後端算一次，這裡照用，不自己再判斷。
 * ★不能壓到相鄰的行★ 搬過去會撞到下一行（或上一行）就往回收；連一點空間都沒有就不動、講原因。
 * ★搬完鎖定★ 同「依人聲吸附」：使用者按了＝確認過這個位置，重新對齊時保留。
 */
function moveLineTo (line, toMs) {
  const ws = line.words || []
  if (!ws.length) return
  const dur = ws[ws.length - 1].end_ms - ws[0].start_ms
  const others = S.doc.lines.filter(l => l !== line && l.words?.length)
  // 搬過去之後前後的鄰居（以新位置判斷）
  // ★鄰居用時間找，不用陣列順序★（2026-10-22 code-review）行序倒退或另一行也被丟錯位置時，
  //   陣列裡最後一個「比 toMs 早」的行不一定是時間上最靠近的那一行，防撞就會漏
  const before = others.filter(l => l.words[0].start_ms < toMs)
  const after = others.filter(l => l.words[0].start_ms >= toMs)
  const prev = before.reduce((a, l) => (!a || l.words.at(-1).end_ms > a.words.at(-1).end_ms ? l : a), null)
  const next = after.reduce((a, l) => (!a || l.words[0].start_ms < a.words[0].start_ms ? l : a), null)
  let start = toMs
  if (prev) start = Math.max(start, prev.words.at(-1).end_ms + 50)
  if (next) start = Math.min(start, next.words[0].start_ms - 50 - dur)
  if ((prev && start < prev.words.at(-1).end_ms) || start < 0) {
    toast('那裡的空間放不下這一行（會壓到相鄰的行），請自己拖過去調整', 'err'); return
  }
  pushUndo()
  const delta = start - ws[0].start_ms
  for (const w of ws) { w.start_ms += delta; w.end_ms += delta; w.locked = true }
  recomputeLine(line)
  // ★不重排行的順序★ 建議位置一定在錨點那一行的同一側（孤島在前就放錨點前、在後就放錨點後），
  //   歌詞順序本來就對；重排還會把沒有時間的行（start 0）全部排到最前面
  drawTimeline(); renderLineList(); renderSelInfo(); renderIssueNav()
  schedulePreview(); scheduleAutosave()
  toast(`已把第 ${line.index + 1} 行移到 ${fmtClock(start)}（Ctrl＋Z 可以復原）—— 播一遍聽聽看`, 'ok')
}


/** 行級聲部：整行的字與 `line.singer` 一起設，兩條渲染路徑才都吃得到。
 *
 * 右鍵選單與行清單上方的工具列共用這一支 —— 兩個入口做的是同一件事，
 * 各寫一份的話，日後改一邊（例如再多一個聲部）另一邊就會漏掉。
 */
function applySingerToLines (lines, sid) {
  if (!lines.length) return
  pushUndo()          // ★整批只推一次★ 否則標完十行要按十次 Ctrl+Z 才回得去
  for (const line of lines) {
    line.singer = sid
    // ★字級也要一起設★ `\kf` 路徑的逐字覆蓋看的是 word.singer；
    //   只設行級的話，換個主題又會變回沒標的樣子。
    for (const w of line.words || []) w.singer = sid
    // ★S5 從歌詞標記記下的「一行換人」段落要清掉★（§6.4.14）不清的話，
    //   之後重跑對齊（換對齊模型）會照那份記錄把使用者剛標的蓋回去
    line.singer_parts = []
    // ★手動標過的行，之後不再被「依聲音判斷」蓋掉★（§6.4.15）
    line.singer_by_audio = false
  }
  drawTimeline(); renderLineList(); renderSelInfo()
  schedulePreview(); scheduleAutosave()
  const what = lines.length === 1 ? `第 ${lines[0].index + 1} 行` : `${lines.length} 行`
  toast(sid ? `${what}已指定為「${SINGER_LABELS[sid]}」` : `${what}已清除聲部`, 'ok')
}


/** 目前選取的行（依歌詞順序）。 */
function selectedLines () {
  return (S.doc?.lines || []).filter(l => S.lineSel.has(l.index))
}


/** 點歌詞行：單點＝選這一行並跳過去；Ctrl＝加選／取消；Shift＝連選。
 *
 * ★只有單點會跳播放位置★ Ctrl／Shift 是在「挑行」，每點一下影片就跳一次，
 *   挑到第五行時已經聽不出自己剛才在聽哪裡。
 * ★Shift 連選以錨點為起點、不移動錨點★ 與檔案總管相同：點第 3 行、
 *   Shift＋點第 8 行、再 Shift＋點第 6 行，得到的是 3–6 而不是 6–8。
 */
function onLineClick (e, line) {
  const lines = S.doc.lines
  const pos = lines.indexOf(line)
  const additive = e.ctrlKey || e.metaKey
  if (e.shiftKey && S.lineAnchor != null) {
    const a = lines.findIndex(l => l.index === S.lineAnchor)
    if (a >= 0) {
      const [lo, hi] = a < pos ? [a, pos] : [pos, a]
      if (!additive) S.lineSel.clear()        // Ctrl＋Shift 是「再加一段」
      for (let i = lo; i <= hi; i++) S.lineSel.add(lines[i].index)
      renderLineSel()
      return
    }
  }
  if (additive) {
    if (S.lineSel.has(line.index)) S.lineSel.delete(line.index)
    else S.lineSel.add(line.index)
    S.lineAnchor = line.index
    renderLineSel()
    return
  }
  S.lineSel = new Set([line.index])
  S.lineAnchor = line.index
  renderLineSel()
  // ★打點模式下點一行＝從這一句開始打★ 跳到這一句前面一點，讓人有前奏可以進拍
  if (S.tapMode) { tapGotoLine(pos); return }
  seekToLine(pos)
}


/** 行清單的選取反白 ＋ 上方工具列的狀態。
 *
 * ★只切 class，不重建清單★ 每點一下都 innerHTML 重畫的話，捲動位置與
 *   雙擊（兩次 click 之間 DOM 被換掉就湊不成 dblclick）都會出問題。
 */
function renderLineSel () {
  const valid = new Set((S.doc?.lines || []).map(l => l.index))
  for (const i of [...S.lineSel]) if (!valid.has(i)) S.lineSel.delete(i)
  $$('#lineList li').forEach(li =>
    li.classList.toggle('sel', S.lineSel.has(Number(li.dataset.idx))))
  const n = S.lineSel.size
  const info = $('#lineSelInfo')
  if (info) {
    // 取消選取的鍵可以自訂 —— 說明文字要跟著寫目前的鍵，沒設就不提
    const esc = KB.bindings.byAction.clearSelection
    info.textContent = n
      ? `已選 ${n} 行${esc ? `（${formatCombo(esc)} 取消選取）` : ''}`
      : '點一行選取；Ctrl＋點選加選、Shift＋點選連選'
  }
  for (const b of $$('#lineBar [data-singer]')) b.disabled = !n
  const all = $('#lineSelAll')
  if (all) all.textContent = n && n === valid.size ? '取消全選' : '全選'
}


function clearLineSel () {
  S.lineSel.clear()
  renderLineSel()
}


/** 行清單上方的工具列：全選 ＋ 三個聲部 ＋ 清除（2026-09-23）。
 *
 * ★右鍵選單早就能做，為什麼還要工具列★ 右鍵是藏起來的功能 —— 聲部一直
 *   都能整行指定，使用者卻是來要求「能多選後批次標註」。看得到的按鈕
 *   本身就是說明：它在那裡，就知道這件事做得到。
 */
function wireLineBar () {
  const bar = $('#lineBar')
  if (!bar) return
  bar.addEventListener('click', e => {
    const b = e.target.closest('button[data-singer]')
    if (!b || b.disabled) return
    applySingerToLines(selectedLines(), b.dataset.singer || null)
  })
  $('#lineSelAll').onclick = () => {
    const all = (S.doc?.lines || []).map(l => l.index)
    S.lineSel = S.lineSel.size === all.length ? new Set() : new Set(all)
    renderLineSel()
  }
}


/** 聲部在行清單上的標籤顏色：取**目前主題**的已唱字色。
 *
 * ★顏色要跟畫面上一樣★ 經典 KTV 的男聲是藍紫、別的主題是淺藍 —— 寫死一組
 *   顏色的話，清單標「藍」、影片卻是另一種藍，等於又多一套要記的對照。
 */
const SINGER_SHORT = { M: '男', F: '女', MF: '合' }

const SINGER_FALLBACK = { M: '#4FC3F7', F: '#FF80AB', MF: '#FFD54F' }  // 同 themes._singer_defaults()


function singerColor (id) {
  let c = null
  try {
    c = currentThemeValues()?.singers?.[id]?.sung
  } catch { /* 主題還沒載入 —— 理論上不會發生，退回預設色 */ }
  // ★只收 hex★ 這個值會直接寫進 style 屬性；自訂主題是可以手改的 yaml，
  //   不驗的話一個引號就能把整列標記弄壞。
  return /^#[0-9a-fA-F]{3,8}$/.test(c || '') ? c : SINGER_FALLBACK[id]
}


/** 這一行實際生效的聲部：每個字的 `word.singer ?? line.singer`。
 *  全部相同 → 那個聲部；有不同 → 'mix'；全都沒標 → null。 */
function effectiveLineSinger (line) {
  const ids = new Set((line.words || []).map(w => w.singer ?? line.singer ?? null))
  if (!ids.size) return line.singer ?? null
  if (ids.size === 1) return [...ids][0]
  return 'mix'
}


function singerTagHtml (line) {
  const sid = effectiveLineSinger(line)
  if (!sid) return ''
  if (sid === 'mix') {
    return '<span class="ln-singer mix" title="這一行裡有不同聲部的字">混</span>'
  }
  return `<span class="ln-singer" style="--sc:${singerColor(sid)}"`
    + ` title="${SINGER_LABELS[sid]}">${SINGER_SHORT[sid] || sid}</span>`
}


/** 整行的字都同一個聲部時，把它升級成**行級** `line.singer`。回傳異動行數。
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 沒有這一步，聲部配色在「經典 KTV」上完全不會生效 ★★（2026-09-18）    ║
 * ║                                                                          ║
 * ║ 右鍵選單標的是**字級**（`word.singer`），而字級著色是靠 inline 的        ║
 * ║ `\1c\3c` 覆蓋做的 —— 那條路只有 `\kf` 單層的主題走得到。描邊要跟著掃的  ║
 * ║ 主題（經典 KTV）走的是 clip 掃描，一個事件畫的是整行、顏色由 Style 決定， ║
 * ║ **只吃 `line.singer`**。於是使用者把整首歌標完，畫面一點變化都沒有。     ║
 * ║                                                                          ║
 * ║ 行級是兩條路徑都吃的那一個，所以只要整行同聲部就升上去。混唱的行（一行   ║
 * ║ 裡男女交替）維持 `null`，讓它走字級 —— 那種行在經典 KTV 上仍然無效，     ║
 * ║ 但它本來就少見，而且不會把「整行同聲部」這個常見情況一起拖下水。         ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */
function syncLineSingers () {
  let changed = 0
  for (const line of S.doc.lines) {
    if (!line.words?.length) continue
    const ids = new Set(line.words.map(w => w.singer ?? null))
    const next = ids.size === 1 ? [...ids][0] : null
    if ((line.singer ?? null) !== next) {
      line.singer = next
      if (next) changed++
    }
  }
  return changed
}


function onCtxAction (e) {
  const btn = e.target.closest('button[data-act]')
  if (!btn || btn.disabled) return
  const act = btn.dataset.act
  const hit = S.ctxHit
  hideCtxMenu()
  if (!hit) return
  const targets = S.multi.size && S.multi.has(hit.word) ? [...S.multi] : [hit.word]

  pushUndo()
  if (act === 'lock' || act === 'unlock') {
    for (const w of targets) w.locked = act === 'lock'
    toast(act === 'lock' ? `已鎖定 ${targets.length} 個字`
                         : `已解鎖 ${targets.length} 個字，下次重新對齊時會被覆蓋`, 'ok')
  } else if (act === 'split') {
    splitWord(hit.line, hit.word)
  } else if (act === 'merge') {
    mergeWord(hit.line, hit.word)
  } else if (act.startsWith('singer:')) {
    applySingerToWords(targets, act.slice(7) || null)
  }
  drawTimeline(); renderLineList(); renderSelInfo()
  schedulePreview(); scheduleAutosave()
}


/** 字級聲部：右鍵選單與聲部快捷鍵共用（呼叫端負責 pushUndo 與重畫）。
 *  整行的字都同一個聲部時會升級成行級，見 syncLineSingers 的方框。 */
function applySingerToWords (targets, sid) {
  for (const w of targets) w.singer = sid
  // 理由同 applySingerToLines：手動標過的行，S5 自動記的段落就作廢
  for (const line of S.doc.lines) {
    if (line.words?.some(w => targets.includes(w))) {
      line.singer_parts = []
      line.singer_by_audio = false
    }
  }
  const lines = syncLineSingers()
  toast(sid ? `已指定 ${targets.length} 個字為「${SINGER_LABELS[sid]}」`
              + (lines ? `，其中 ${lines} 整行改用該聲部的配色` : '')
            : `已清除 ${targets.length} 個字的聲部`, 'ok')
}


/** 把一個字拆成兩個，時間平分（§7.3）。 */
function splitWord (line, word) {
  const i = line.words.indexOf(word)
  if (i < 0) return
  const mid = Math.round((word.start_ms + word.end_ms) / 2)
  if (mid - word.start_ms < MIN_WORD_MS || word.end_ms - mid < MIN_WORD_MS) {
    toast(`「${word.text}」太短，拆開會低於 ${MIN_WORD_MS} 毫秒的下限`, 'err')
    return
  }
  // ★文字也要跟著拆★ 兩個字都掛同樣的文字，掃字會像結巴一樣掃兩次。
  //   多於一個字元就對半切，只有一個字元時後半留空（使用者再雙擊改字）。
  const oldTokens = line.words.map(w => w.text)     // ★要在改動之前取★
  const t = [...word.text]
  const half = Math.ceil(t.length / 2)
  const second = { ...word, text: t.slice(half).join('') || '　',
                   start_ms: mid, locked: true }
  word.text = t.slice(0, half).join('')
  word.end_ms = mid
  word.locked = true
  line.words.splice(i + 1, 0, second)
  syncLineText(line, oldTokens)          // tokens 數量變了，line.text 要跟著走
  toast('已拆成兩個字，記得雙擊修正文字', 'ok')
}


/** 把這個字與後一個合併（§7.3）。 */
function mergeWord (line, word) {
  const nxt = nextWordInLine(line, word)
  if (!nxt) return
  const oldTokens = line.words.map(w => w.text)     // ★要在改動之前取★
  word.text += nxt.text.trim()
  word.end_ms = nxt.end_ms
  word.locked = true
  // 合併後信心度取兩者較低的 —— 保守，讓仍需檢查的字不會被藏起來
  word.confidence = Math.min(word.confidence ?? 0, nxt.confidence ?? 0)
  line.words.splice(line.words.indexOf(nxt), 1)
  S.multi.delete(nxt)
  syncLineText(line, oldTokens)          // tokens 數量變了，line.text 要跟著走
  toast(`已合併為「${word.text}」`, 'ok')
}


function wireCanvasEvents () {
  const canvas = $('#tlCanvas')
  wireTimelineView()
  canvas.addEventListener('pointerdown', onPointerDown)
  canvas.addEventListener('pointermove', onHoverCursor)
  canvas.addEventListener('dblclick', onDblClick)
  canvas.addEventListener('contextmenu', onContextMenu)
  $('#ctxMenu').addEventListener('click', onCtxAction)
  $('#lineCtx')?.addEventListener('click', onLineCtxAction)
  wireLineBar()
  // 點選單以外的地方就收起來
  window.addEventListener('pointerdown', ev => {
    if (!ev.target.closest('#ctxMenu') && ev.target !== canvas) hideCtxMenu()
    // ★行清單的選單要用它自己的排除條件★ 共用一個的話，在行清單上按
    //   右鍵會被這行立刻關掉（pointerdown 比 contextmenu 早發生）。
    if (!ev.target.closest('#lineCtx') && !ev.target.closest('#lineList')) {
      $('#lineCtx')?.classList.add('hidden')
    }
  })
  $('#auditionBtn')?.addEventListener('click', auditionSelected)
  $('#undoBtn').onclick = undo
  wireBatchTools()
}


// ── 復原（Ctrl+Z）───────────────────────────────────────────────────
function pushUndo () {
  S.undoStack.push(JSON.stringify(S.doc))
  if (S.undoStack.length > 50) S.undoStack.shift()
  updateUndoButton()
}


function undo () {
  const snap = S.undoStack.pop()
  if (!snap) return
  const before = S.doc
  S.doc = JSON.parse(snap)
  // ★撤掉打點時，打點游標回到被撤掉的那一句★（2026-10-02 瀏覽器實測）
  //   不然手滑多按兩下、Ctrl＋Z 撤掉之後，下一下會打在更後面的句子，
  //   被撤掉的那兩句反而被跳過。只看 tap_start_ms 有沒有變 —— 復原掉
  //   一次「對齊」只改字的時間，游標不該跟著跳。
  if (S.tap) {
    // ★比對同一行（line.index），不是同一個位置★ 復原「刪除行」時位置整段錯開，
    //   按位置比會把游標帶到一句根本沒動過的行；被刪掉又救回來的那幾行不算
    const prevTap = new Map((before?.lines || []).map(l => [l.index, l.tap_start_ms ?? null]))
    const changed = S.doc.lines.findIndex(l =>
      prevTap.has(l.index) && (l.tap_start_ms ?? null) !== prevTap.get(l.index))
    if (changed >= 0) tapSession().jumpTo(changed)
  }
  // ★選取集合存的是 word 物件的參考★ 復原會換掉整份 doc，舊的參考全部
  //   變成孤兒 —— 留著的話畫面上看不到選取、批次操作卻還在動那些幽靈物件。
  S.multi.clear()
  S.selected = null
  // ★清掉之後要讓提示列知道★ 資料層清得很乾淨，但提示列不會自己更新，
  //   會停在復原前的「已選取 N 個字」——使用者以為還選著那批字，
  //   接著按批次平移卻只動到一個字（2026-09-13 實測）。
  drawTimeline(); renderLineList(); renderSelInfo()
  schedulePreview(); scheduleAutosave()
  updateUndoButton()
  // ★打點模式也要跟上★ TapSession 握的是舊的 lines（doc 整份換掉了）
  //   「哪幾句已經送過對齊」不必重算 —— 判準連首字位置一起比，復原掉的對齊
  //   自然又變回待送（見 tapPendingIndices 的方框）
  if (S.tapMode) renderTapPanel()
}


function updateUndoButton () {
  const b = $('#undoBtn')
  if (b) b.disabled = S.undoStack.length === 0
}

export { applySingerToLines, applySingerToWords, clearLineSel, clearMulti, deleteLines, fmtClock, hideCtxMenu, moveLineTo,
         mergeWord, nextWordInLine, onLineClick, pushUndo, renderLineSel, renderSelInfo,
         selectedLines, showCtxMenu, showLineCtx, singerTagHtml, splitWord, startMarquee, undo,
         updateUndoButton, wireCanvasEvents }
