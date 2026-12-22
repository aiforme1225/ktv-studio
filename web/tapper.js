// ═══════════════════════════════════════════════════════════════════════════
// 鍵盤打點的純邏輯（2026-10-02 使用者要求，規格書 §6.4.18）
//
// ★這支檔案只放「純邏輯」★ 不碰 DOM、不發請求、不讀時鐘 —— 時間一律由呼叫端
//   傳進來（媒體播放到哪裡）。好處是 node 可以直接 import 來測（見
//   scripts/test_tapper.py），畫面與播放器怎麼接留在 editor.js。
//
// 兩種打點方式（使用者在打點面板上切換，可以一句一句混用）：
//
//   逐句（line）  每句開頭按一下 → 寫進 `line.tap_start_ms`。句子裡每個字的時間
//                 仍交給對齊模型：按「✅ 完成打點」後跑 S6（或已對齊過的歌按
//                 「對齊已打點的句子」），後端以 ctc 整首的模型輸出，只重對
//                 「跟打點差超過 0.3 秒」的句子（基準模擬實測這樣最準，見
//                 ctc_aligner.correct_by_taps）。
//   逐字（word）  每個字按一下。按下＝這個字開始、同時是上一個字的結束（掃字不斷）；
//                 ★句末字要按住，唱完才放開★ 放開的時間就是它的結束（長音）。
//                 打下去的字直接鎖定 —— 重跑對齊不會蓋掉。
//
// ★記下來的時間要先扣掉延遲補償★ 按下去的那一刻，人已經比歌聲晚了「反應時間
//   ＋聲音輸出延遲」（藍牙耳機 150–300ms）。基準模擬：沒校準的打點反而讓國語
//   變差 7ms，校準過的打點讓台語起點誤差少 45%。
//
// 參考了 KTV_Maker（Jet3C Studio）的操作手感（按住句末字、防自動重複、放開後
// 自動跳下一句），程式是依概念自行撰寫。它沒有延遲補償、也沒有檢查時間順序
// （使用者的測試草稿裡就有時間倒退的資料），這兩點這裡都補上了。
// ═══════════════════════════════════════════════════════════════════════════

/** 延遲補償的範圍（毫秒）。★與 app/core/prefs.py 的 TAP_LATENCY_MIN／MAX 一致★ */
export const LATENCY_LIMITS = Object.freeze({ min: 0, max: 800 })
/** 一個字最短多長（與後端 s6_align.MIN_WORD_MS 一致）。 */
export const MIN_WORD_MS = 80
/** 連按太快時，兩個字的起點至少相隔這麼久（否則就是手滑多按了一下）。 */
export const MIN_GAP_MS = 40
/** 句末字放開得太快時，至少給這麼長。 */
export const LAST_WORD_MIN_MS = 120
/** 逐字模式非句末字的暫定長度（下一個字按下時會改成接到那裡）。 */
export const PROVISIONAL_MS = 250
/** 句末字放開後，過這麼久自動跳到下一句（給使用者一點反應時間看到「這句完成了」）。 */
export const NEXT_LINE_DELAY_MS = 350
/** 重打一句時，從它的起點往前多少開始播。 */
export const REDO_LEAD_MS = 3000
/** 「對齊已打點的句子」只重對跟打點差超過這個值的句子。
 *  ★與 app/core/providers/local/ctc_aligner.py 的 TAP_DEVIATION_MS 一致★
 *  （頁面用它判斷「重新整理之後，哪些打點還沒送去對齊過」）。 */
export const TAP_DEVIATION_MS = 300

export function clampLatency (v) {
  const n = Math.round(Number(v))
  if (!Number.isFinite(n)) return LATENCY_LIMITS.min
  return Math.min(LATENCY_LIMITS.max, Math.max(LATENCY_LIMITS.min, n))
}

/** 這一句可以打點嗎（有字）。 */
export function isPlayable (line) {
  return !!(line && Array.isArray(line.words) && line.words.length > 0)
}

/** 句子的起訖跟著有時間的字走（與後端 s6_align.run 寫回行起訖同一條規則）。 */
export function syncLineSpan (line) {
  const ws = (line.words || []).filter(w => w.end_ms > w.start_ms)
  if (!ws.length) return
  line.start_ms = Math.min(...ws.map(w => w.start_ms))
  line.end_ms = Math.max(...ws.map(w => w.end_ms))
}

export class TapSession {
  /**
   * @param lines      lyrics.json 的 lines（★會被就地修改★，呼叫端負責復原快照）
   * @param mode       'line'｜'word'
   * @param latencyMs  延遲補償
   */
  constructor (lines, { mode = 'line', latencyMs = 0 } = {}) {
    this.lines = lines
    this.mode = mode === 'word' ? 'word' : 'line'
    this.latencyMs = clampLatency(latencyMs)
    this.rate = 1             // 目前的播放速度（見 setRate）
    this.lineIdx = this.nextPlayable(0)
    if (this.lineIdx < 0) this.lineIdx = 0
    this.wordIdx = 0
    this.held = null          // 逐字模式：按住中的句末字 { li, wi }
    this.keyDown = false      // 按住中（擋掉作業系統的自動重複）
    this.touched = new Set()  // 這次打過的句子（行的陣列索引）
    this.redoLi = null        // 「重打這一句」指定的那一句：打完要強制重對
  }

  /**
   * 媒體時間（ms）→ 打點時間：扣掉延遲補償。
   *
   * ★延遲要乘上播放速度★（2026-10-02，加 0.25× 時抓到）延遲補償量的是真實時間
   *   （人的反應＋耳機的聲音延遲），放慢播放時，同樣 200ms 的真實延遲只對應影片
   *   時間的 100ms（0.5×）或 50ms（0.25×）。一律扣 200ms 的話，放得越慢打點越偏早
   *   —— 0.25× 時早了 150ms，正是使用者放慢來「打準一點」的時候。
   */
  tapTime (mediaMs) {
    return Math.max(0, Math.round(mediaMs - this.latencyMs * this.rate))
  }

  /** 從 i 開始找第一個有字的句子；找不到回 -1。 */
  nextPlayable (i) {
    for (let k = Math.max(0, i); k < this.lines.length; k++) if (isPlayable(this.lines[k])) return k
    return -1
  }

  prevPlayable (i) {
    for (let k = Math.min(i, this.lines.length - 1); k >= 0; k--) if (isPlayable(this.lines[k])) return k
    return -1
  }

  get line () { return this.lines[this.lineIdx] }
  get done () { return this.lineIdx >= this.lines.length || this.nextPlayable(this.lineIdx) < 0 }

  /** 下一次按下會不會「開始一句新的」—— 呼叫端在這之前推一個復原快照。 */
  startsLine () {
    if (this.mode === 'line') return true
    const line = this.line
    return !line || this.wordIdx === 0 || this.wordIdx >= (line.words || []).length
  }

  /**
   * 按下。回傳事件或 null（被擋掉的重複按鍵）：
   *   { kind: 'line', li, t, redo }          逐句：這一句的打點
   *   { kind: 'word', li, wi, t, last }      逐字：這個字的起點（last＝句末字，要按住）
   *   { kind: 'end' }                        已經打到最後一句
   */
  down (mediaMs, { repeat = false } = {}) {
    // ★核心防連點★ 作業系統的自動重複（按住不放）一律擋掉；按住期間只算一次
    if (repeat || this.keyDown) return null
    this.keyDown = true
    const t = this.tapTime(mediaMs)
    const li = this.nextPlayable(this.lineIdx)
    if (li < 0) { this.lineIdx = this.lines.length; return { kind: 'end' } }
    if (li !== this.lineIdx) { this.lineIdx = li; this.wordIdx = 0 }
    const line = this.lines[li]

    if (this.mode === 'line') {
      line.tap_start_ms = t
      this.touched.add(li)
      const redo = this.redoLi === li
      if (redo) this.redoLi = null
      const nxt = this.nextPlayable(li + 1)
      this.lineIdx = nxt >= 0 ? nxt : this.lines.length
      this.wordIdx = 0
      return { kind: 'line', li, t, redo }
    }

    // ── 逐字 ──
    const words = line.words
    if (this.wordIdx >= words.length) {
      // 這句已經打完 → 直接打下一句的第一個字
      const nxt = this.nextPlayable(li + 1)
      if (nxt < 0) { this.lineIdx = this.lines.length; return { kind: 'end' } }
      this.lineIdx = nxt
      this.wordIdx = 0
      this.keyDown = false
      return this.down(mediaMs)
    }
    const wi = this.wordIdx
    let at = t
    if (wi > 0) {
      const prev = words[wi - 1]
      // ★時間只能往後走★ 手滑連按兩下時，第二下不可以早於上一個字
      at = Math.max(at, prev.start_ms + MIN_GAP_MS)
      // 上一個字唱到這個字開口為止（掃字不斷，同 KTV_Maker）
      prev.end_ms = Math.max(prev.start_ms + MIN_GAP_MS, at)
    }
    const w = words[wi]
    const last = wi === words.length - 1
    w.start_ms = at
    w.end_ms = at + (last ? LAST_WORD_MIN_MS : PROVISIONAL_MS)
    // ★使用者打的字直接鎖定★ 重跑對齊不可以蓋掉；信心度設滿，時間軸不會標成待確認
    w.locked = true
    w.confidence = 1
    if (wi === 0) line.tap_start_ms = at
    this.touched.add(li)
    if (last) {
      this.held = { li, wi }      // 等放開才知道結束時間
    } else {
      this.wordIdx = wi + 1
    }
    syncLineSpan(line)
    return { kind: 'word', li, wi, t: at, last }
  }

  /** 按住句末字時，畫面上即時把它拉長（不影響最後結果，放開時才定案）。 */
  extendHeld (mediaMs) {
    if (!this.held) return null
    const line = this.lines[this.held.li]
    const w = line.words[this.held.wi]
    w.end_ms = Math.max(w.start_ms + LAST_WORD_MIN_MS, this.tapTime(mediaMs))
    syncLineSpan(line)
    return this.held
  }

  /**
   * 放開。回傳 { kind: 'line-done', li } 表示這一句打完（呼叫端過
   * NEXT_LINE_DELAY_MS 呼叫 advance()），其餘回 null。
   */
  up (mediaMs) {
    this.keyDown = false
    if (!this.held) return null
    const { li } = this.held
    this.extendHeld(mediaMs)
    const line = this.lines[li]
    this.held = null
    this.wordIdx = line.words.length
    syncLineSpan(line)
    return { kind: 'line-done', li }
  }

  /** 句末字放開之後跳到下一句。 */
  advance () {
    const line = this.line
    if (this.mode === 'word' && line && this.wordIdx < (line.words || []).length) return
    const nxt = this.nextPlayable(this.lineIdx + 1)
    this.lineIdx = nxt >= 0 ? nxt : this.lines.length
    this.wordIdx = 0
  }

  /**
   * 逐字打到一半就離開這一句（換句、換模式、重打）時，把還沒重打的字整理好。
   *
   * ★不整理就會時間倒退★ 重打到第 k 個字時，後面那幾個字還是舊的時間 ——
   *   舊時間比新打的早，就變成「第 k 個字在第 k+1 個字後面」。KTV_Maker 沒有
   *   處理這件事，使用者的測試草稿裡就有「離 88.02–92.47、我 88.66」這種資料。
   *   這裡把擋到的字依序往後讓位（保留各自的長度），並解除鎖定（不是使用者打的）。
   */
  settleLine (li = this.lineIdx) {
    const line = this.lines[li]
    if (!isPlayable(line) || this.mode !== 'word') return
    const ws = line.words
    const k = li === this.lineIdx ? this.wordIdx : ws.length
    if (k <= 0 || k >= ws.length) return
    let cursor = ws[k - 1].end_ms
    // 最後打的那個字：暫定長度不可以蓋到下一個字（下一個字若本來就在後面）
    if (ws[k].start_ms > ws[k - 1].start_ms + MIN_GAP_MS) {
      ws[k - 1].end_ms = Math.min(ws[k - 1].end_ms, ws[k].start_ms)
      cursor = ws[k - 1].end_ms
    }
    for (let j = k; j < ws.length; j++) {
      const w = ws[j]
      if (w.start_ms >= cursor && w.end_ms > w.start_ms) break    // 後面都在游標之後
      const span = Math.max(w.end_ms - w.start_ms, MIN_WORD_MS)
      w.start_ms = cursor
      w.end_ms = cursor + span
      w.locked = false
      cursor = w.end_ms
    }
    syncLineSpan(line)
  }

  /** 換到指定的句子（從第一個字開始）。 */
  gotoLine (li) {
    this.settleLine()
    this.held = null
    this.keyDown = false
    const k = Math.min(Math.max(0, li), this.lines.length - 1)
    this.lineIdx = isPlayable(this.lines[k]) ? k : Math.max(this.nextPlayable(k), 0)
    this.wordIdx = 0
  }

  /**
   * 復原用：游標直接放到這一句的開頭，★不整理★（資料已經是復原快照，整理會改到它）。
   * 撤掉打點時呼叫端用它把游標帶回被撤掉的那一句 —— 按 Ctrl＋Z 多半就是想重打那一句。
   */
  jumpTo (li) {
    this.held = null
    this.keyDown = false
    this.redoLi = null
    this.lineIdx = Math.min(Math.max(0, li), this.lines.length)
    this.wordIdx = 0
  }

  nextLine () { const n = this.nextPlayable(this.lineIdx + 1); if (n >= 0) this.gotoLine(n) }
  prevLine () { const p = this.prevPlayable(this.lineIdx - 1); if (p >= 0) this.gotoLine(p) }

  /** 逐字模式：從這一句的第 wi 個字開始打（點畫面上的字）。 */
  gotoWord (wi) {
    if (this.mode !== 'word') return
    this.settleLine()
    this.held = null
    this.keyDown = false
    const n = (this.line?.words || []).length
    this.wordIdx = Math.min(Math.max(0, wi), Math.max(n - 1, 0))
  }

  /**
   * 重打目前這一句。回傳應該跳回去播放的時間（ms）：這一句原本的起點往前 3 秒，
   * 讓使用者有前面的旋律可以進拍（跳進上一句的尾巴也沒關係，聽得出節奏）。
   * 逐句模式下，接著打下去的那一下會標成 redo —— 呼叫端據此強制重對這一句。
   */
  redoLine () {
    this.settleLine()
    this.held = null
    this.keyDown = false
    this.wordIdx = 0
    const li = this.lineIdx < this.lines.length ? this.lineIdx : this.prevPlayable(this.lines.length - 1)
    if (li < 0) return 0
    this.lineIdx = li
    if (this.mode === 'line') this.redoLi = li
    const startOf = l => l.tap_start_ms ?? (l.end_ms > l.start_ms ? l.start_ms : null)
    const start = startOf(this.lines[li])
    if (start != null) return Math.max(0, start - REDO_LEAD_MS)
    // ★這一句還沒有任何時間★（等待打點時歌詞都是這樣，2026-10-02）：舊版拿 0 當起點，
    //   重打第 8 句會跳回歌曲開頭。改從上一句的打點（或開始）播起 —— 聽完上一句正好接著打；
    //   前面一句都沒有時間就回 null（呼叫端維持現在的位置）
    for (let k = li - 1; k >= 0; k--) {
      const ps = startOf(this.lines[k])
      if (ps != null) return Math.max(0, ps - 500)
    }
    return null
  }

  setMode (mode) {
    this.settleLine()
    this.held = null
    this.keyDown = false
    this.mode = mode === 'word' ? 'word' : 'line'
    this.wordIdx = 0
  }

  setLatency (ms) { this.latencyMs = clampLatency(ms) }

  /** 目前的播放速度（呼叫端在速度改變時告訴它；不合理的值當成 1）。 */
  setRate (r) { this.rate = Number.isFinite(r) && r > 0 ? r : 1 }

  /** 有逐句打點、還沒鎖定的句子（＝要送去對齊的）。回傳 line.index 的陣列。 */
  pendingLineIndices () {
    return this.lines.filter(l => isPlayable(l) && l.tap_start_ms != null
                             && !l.words.every(w => w.locked)).map(l => l.index)
  }
}

/**
 * 延遲校準的節拍器設定（editor.js 照這份播、computeLatency 照這份配對）。
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 拍距必須 ≥ 配對窗口的寬度（maxMs − minMs）★★                         ║
 * ║                                                                          ║
 * ║ 拍子是週期性的：延遲 L 與 L − 拍距在數學上分不出來。第一版拍距 0.6 秒、  ║
 * ║ 「配最近的拍子」，於是延遲一超過 0.3 秒（藍牙耳機 150–300ms 再加上反應  ║
 * ║ 時間，很常見）就被配到**下一拍**、算成負的、夾成 0 —— 最需要補償的人   ║
 * ║ 反而量到「不必補償」。現在只往後配（按鍵一定在聽到之後，最多容許早     ║
 * ║ 200ms 的預判），窗口 [−200, 800) 剛好 1 秒，所以拍距取 1 秒（60 BPM）。  ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */
export const CALIBRATION = Object.freeze({
  beats: 12, intervalMs: 1000, leadIn: 2,
  minMs: -200,                    // 跟著節拍按時，人會稍微預判（比聲音早一點點）
  maxMs: LATENCY_LIMITS.max,      // 與手動可填的上限一致
})

/**
 * 延遲校準：節拍器的拍點時間 vs 使用者按下的時間（兩者同一個時鐘，ms）。
 *
 * 每一下配到「差距落在 [minMs, maxMs) 的那一拍」（拍距夠大時只會有一拍，見
 * CALIBRATION），一拍只算第一下（連按兩下的第二下是手滑）。前 `skip` 拍是讓人
 * 進入節奏的，不算。結果取★中位數★ —— 偶爾手滑的一兩下不該把整個平均拉走。
 *
 * 回傳 { ok, latencyMs, pairs, spreadMs, rawMs, reason }。
 */
export function computeLatency (beats, taps, {
  minMs = CALIBRATION.minMs, maxMs = CALIBRATION.maxMs,
  skip = CALIBRATION.leadIn, minPairs = 5,
} = {}) {
  const best = new Map()        // 拍點索引 → 差距（這一拍的第一下）
  for (const t of [...(taps || [])].sort((a, b) => a - b)) {
    let bi = -1, bd = Infinity
    ;(beats || []).forEach((b, i) => {
      const d = t - b
      // 窗口內若不只一拍（拍距設太短），取差距最小的那一拍
      if (d >= minMs && d < maxMs && Math.abs(d) < Math.abs(bd)) { bd = d; bi = i }
    })
    if (bi < skip) continue                    // 沒配到（-1）或是暖身拍
    if (!best.has(bi)) best.set(bi, bd)
  }
  const diffs = [...best.values()].sort((a, b) => a - b)
  if (diffs.length < minPairs) {
    return { ok: false, pairs: diffs.length,
             reason: `只有 ${diffs.length} 下對得上拍子（至少要 ${minPairs} 下），請跟著拍子再試一次` }
  }
  const median = arr => {
    const m = arr.length >> 1
    return arr.length % 2 ? arr[m] : (arr[m - 1] + arr[m]) / 2
  }
  const med = median(diffs)
  const spread = median(diffs.map(d => Math.abs(d - med)).sort((a, b) => a - b))
  return { ok: true, latencyMs: clampLatency(med), pairs: diffs.length,
           spreadMs: Math.round(spread), rawMs: Math.round(med) }
}

// ── 打點的播放速度（2026-10-05 使用者要求比照 YouTube：滑軌＋／−，每格 0.05×）──
// 範圍 0.25–2 與 YouTube 相同（也是原本選單的範圍）；常用值做成按鈕，一按就到。
export const RATE_LIMITS = Object.freeze({ min: 0.25, max: 2, step: 0.05 })
export const RATE_PRESETS = Object.freeze([0.5, 0.75, 1, 1.25, 1.5, 2])

/**
 * 速度對齊到 0.05 一格、夾在範圍內。
 * ★一律換成「20 分之幾」的整數來算★ 0.05 在二進位不能精確表示，直接加減會得到
 *   0.7000000000000001 —— 顯示成 0.70× 沒事，但拿去跟按鈕的 0.7 比對就永遠不相等，
 *   那顆按鈕不會亮；連按幾次 ＋／− 誤差還會累積。
 */
export function snapRate (r) {
  const k = Math.round(Number(r) * 20)
  if (!Number.isFinite(k)) return 1
  return Math.min(RATE_LIMITS.max, Math.max(RATE_LIMITS.min, k / 20))
}

/** 往上（dir=1）或往下（dir=-1）一格。到頂／到底就停在那裡。 */
export function stepRate (r, dir) {
  return snapRate(snapRate(r) + Math.sign(dir) * RATE_LIMITS.step)
}

/** 顯示用：一律兩位小數，與 YouTube 的「0.70x」相同，數字寬度才不會跳動。 */
export function fmtRate (r) {
  return `${snapRate(r).toFixed(2)}×`
}
