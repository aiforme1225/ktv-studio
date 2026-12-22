/* 字幕時間軸頁：快速檢查模式（2026-10-17，使用者選「播完一行自動停、等按 Enter」）
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 為什麼要有這個 ★★                                                  ║
 * ║                                                                      ║
 * ║ 一首歌做完常有上百處「待確認」。要確認沒問題，原本每一行都得：點那一行 → ║
 * ║ 按播放 → 聽完按暫停 → 按「標為看過」→ 再點下一行。32 行就重複 32 次，  ║
 * ║ 手在滑鼠和清單之間來回 —— 兩輪 impeccable 評估都點名這是最累、最容易 ║
 * ║ 放棄的一段。                                                          ║
 * ║                                                                      ║
 * ║ 快速檢查：只走「待聽」的行（還有沒把握、沒鎖定的字），一次播一行、     ║
 * ║ 播完自動停，等使用者按鍵：                                            ║
 * ║   Enter：沒問題 → 標為看過（整行鎖定，與行清單的按鈕同一個函式）→ 下一行 ║
 * ║   R：再聽一次這一行                                                   ║
 * ║   Esc：停下來，照平常的方式拖字調整；調好再按「▶ 快速檢查」接著走       ║
 * ║                                                                      ║
 * ║ ★不另立「看過」的狀態★ 標為看過＝整行鎖定，佇列頁的「看過 x／y 行」、   ║
 * ║   問題跳轉、品質欄都用同一個判準，可以 Ctrl＋Z 復原。                    ║
 * ║ ★浮動面板 position: fixed★ 工具列與頁首都不加高（影片大小不變）。       ║
 * ║ ★播放範圍用 setTimeout 收尾★ 與「試聽」同一個理由：timeupdate 約 250ms  ║
 * ║   才發一次，句尾會播過頭。                                            ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
import { $, toast } from '/static/common.js'
import { stopAudition } from '/static/editor-keys.js'
import { LOW_CONF, markLineReviewed } from '/static/editor-lines.js'
import { S } from '/static/editor-state.js'
import { centerTimelineOn } from '/static/editor-timeline.js'

const LEAD_MS = 150            // 句首前多播一點，聽得到第一個字的起音
const TAIL_MS = 300            // 句尾後多播一點，拖長音不會被切掉

let QC = null                  // 進行中的快速檢查：{ line, timer }；null＝沒在檢查

/** 這一行還要不要聽：有沒把握、又還沒鎖定的字，而且有時間（還沒打點的行沒得播）。 */
function isPending (line) {
  const ws = line.words || []
  return ws.length > 0 && line.end_ms > line.start_ms
    && ws.some(w => (w.confidence ?? 1) < LOW_CONF && !w.locked)
}

function pendingLines () {
  return (S.doc?.lines ?? []).filter(isPending)
}

/** 全曲已看過幾行（整行鎖定）—— 與批次佇列的「看過 x／y 行」同一個算法。 */
function reviewedCount () {
  const timed = (S.doc?.lines ?? []).filter(l => l.words?.length)
  return { done: timed.filter(l => l.words.every(w => w.locked)).length, total: timed.length }
}

/** 從某個時間點之後找下一行待聽的（找不到就從頭找 —— 前面可能還有跳過的）。 */
function nextPending (afterMs) {
  const list = pendingLines()
  return list.find(l => l.start_ms >= afterMs) ?? list[0] ?? null
}

function panel () {
  let p = $('#qcPanel')
  if (p) return p
  p = document.createElement('div')
  p.id = 'qcPanel'
  p.className = 'qc-panel hidden'
  p.setAttribute('role', 'region')
  p.setAttribute('aria-label', '快速檢查')
  p.innerHTML = '<div class="qc-head"><b>▶ 快速檢查</b><span class="qc-where" id="qcWhere"></span></div>'
    + '<p class="qc-text" id="qcText"></p>'
    + '<div class="qc-prog"><span id="qcProg"></span><span class="bar"><i id="qcBar"></i></span></div>'
    + '<div class="qc-acts">'
    + '<button type="button" class="btn primary" id="qcOk">沒問題，下一行 <kbd>Enter</kbd></button>'
    + '<button type="button" class="btn" id="qcAgain">再聽 <kbd>R</kbd></button>'
    + '<button type="button" class="btn" id="qcStop">停下來調 <kbd>Esc</kbd></button>'
    + '</div>'
    + '<p class="hint qc-live sr-only" id="qcLive" aria-live="polite"></p>'
  document.body.appendChild(p)
  $('#qcOk').onclick = () => okAndNext()
  $('#qcAgain').onclick = () => playLine(QC?.line)
  $('#qcStop').onclick = () => stopQuickCheck()
  return p
}

function renderPanel (line, playing) {
  const p = panel()
  const left = pendingLines().length
  const { done, total } = reviewedCount()
  $('#qcWhere').textContent = line ? `第 ${line.index + 1} 行` : ''
  $('#qcText').textContent = line ? line.text : ''
  $('#qcProg').textContent = `還有 ${left} 行待聽 · 已看過 ${done}／${total} 行`
  $('#qcBar').style.width = `${total ? Math.round(done / total * 100) : 0}%`
  $('#qcOk').disabled = !line
  $('#qcAgain').disabled = !line
  p.classList.toggle('playing', !!playing)
  p.classList.remove('hidden')
}

function clearTimer () {
  if (QC?.timer) { clearTimeout(QC.timer); QC.timer = null }
}

/** 播一行：從句首前一點播到句尾後一點，自動停。 */
function playLine (line) {
  const video = $('#video')
  if (!line || !video || !QC) return
  clearTimer()
  stopAudition()
  QC.line = line
  const start = Math.max(0, line.start_ms - LEAD_MS)
  // 句尾多播一點，但★不播進下一句★ —— 播進去的話畫面高亮跑到下一行，面板卻還寫著這一行
  const lines = S.doc?.lines ?? []
  const nxt = lines.slice(lines.indexOf(line) + 1).find(l => l.end_ms > l.start_ms)
  const end = Math.min(line.end_ms + TAIL_MS, nxt ? Math.max(line.end_ms, nxt.start_ms - 50) : Infinity)
  centerTimelineOn(line.start_ms)
  renderPanel(line, true)
  $('#qcLive').textContent = `第 ${line.index + 1} 行：${line.text}`
  const go = () => {
    if (!QC || QC.line !== line) return
    video.play().catch(() => {})
    QC.timer = setTimeout(() => {
      if (!QC || QC.line !== line) return
      QC.timer = null
      video.pause()
      renderPanel(line, false)
    }, (end - start) / (video.playbackRate || 1))
  }
  // ★seek 是非同步的★ 立刻 play 會從舊位置開始（與試聽同一個寫法）
  if (Math.abs(video.currentTime - start / 1000) < 0.005) go()
  else {
    video.addEventListener('seeked', go, { once: true })
    video.currentTime = start / 1000
  }
}

function finish () {
  clearTimer()
  $('#video')?.pause()
  QC = null
  const p = panel()
  const { done, total } = reviewedCount()
  $('#qcWhere').textContent = ''
  $('#qcText').textContent = '這首需要聽的行都看過了，可以按「產生成品」。'
  $('#qcProg').textContent = `已看過 ${done}／${total} 行`
  $('#qcBar').style.width = `${total ? Math.round(done / total * 100) : 0}%`
  $('#qcOk').disabled = true
  $('#qcAgain').disabled = true
  $('#qcStop').textContent = '關閉'
  $('#qcLive').textContent = '這首需要聽的行都看過了'
  p.classList.remove('playing', 'hidden')
}

/** Enter：這一行沒問題 → 標為看過（整行鎖定）→ 下一行。 */
function okAndNext () {
  if (!QC?.line) return
  const line = QC.line
  clearTimer()
  $('#video')?.pause()
  markLineReviewed(line, { quiet: true })      // 每一行都跳 Toast 太吵；進度寫在面板上
  const next = nextPending(line.start_ms + 1)
  if (next) playLine(next)
  else finish()
}

/** 開始（或接著）快速檢查：從播放頭所在的地方往後找第一行待聽的。 */
function startQuickCheck () {
  if (S.tapMode) { toast('打點模式裡不能用快速檢查，先切回「時間軸」', 'warn'); return }
  const first = nextPending(Math.round(($('#video')?.currentTime ?? 0) * 1000) - 1000)
  if (!first) {
    const { done, total } = reviewedCount()
    toast(`沒有待聽的行了（已看過 ${done}／${total} 行）`, 'ok')
    return
  }
  QC = { line: null, timer: null }
  panel()                                    // 第一次按時面板還不存在，先建好再改它的按鈕
  $('#qcStop').textContent = '停下來調'
  playLine(first)
}

/** Esc：停下來調。面板收起，留在這一行（播放頭停在句首），之後按「▶ 快速檢查」接著走。 */
function stopQuickCheck () {
  const line = QC?.line
  clearTimer()
  $('#video')?.pause()
  QC = null
  panel().classList.add('hidden')
  if (line) toast(`停在第 ${line.index + 1} 行。調好後按「▶ 快速檢查」接著走`, '')
}

/** 快速檢查進行中的三個鍵。★掛在捕獲階段★ 要搶在一般快捷鍵之前（R、Enter 可能被自訂成別的）。 */
function onQcKeydown (e) {
  if (!QC || document.querySelector('dialog[open]')) return
  const ae = document.activeElement
  const tag = ae?.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || ae?.isContentEditable) return
  if (e.ctrlKey || e.metaKey || e.altKey) return
  const k = e.key
  if (k === 'Enter') { e.preventDefault(); e.stopPropagation(); okAndNext() }
  else if (k === 'r' || k === 'R') { e.preventDefault(); e.stopPropagation(); playLine(QC.line) }
  else if (k === 'Escape') { e.preventDefault(); e.stopPropagation(); stopQuickCheck() }
}

function wireQuickCheck () {
  const btn = $('#qcStart')
  if (!btn) return
  btn.addEventListener('click', () => (QC ? stopQuickCheck() : startQuickCheck()))
  window.addEventListener('keydown', onQcKeydown, true)
  // 使用者自己按了播放／拖了播放頭：自動停的計時器作廢（不然會在別的地方突然暫停）
  $('#video')?.addEventListener('seeking', () => {
    if (QC?.timer && QC.line) {
      const t = $('#video').currentTime * 1000
      if (t < QC.line.start_ms - LEAD_MS - 50 || t > QC.line.end_ms + TAIL_MS + 50) clearTimer()
    }
  })
}

export { startQuickCheck, stopQuickCheck, wireQuickCheck }
