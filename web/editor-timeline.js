/* 區塊 C：波形＋逐字時間軸（畫布、縮放、拖曳）
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, toast } from '/static/common.js'
import { t as tr } from '/static/i18n.js'
import { clearMulti, hideCtxMenu, pushUndo, renderSelInfo, showCtxMenu, startMarquee,
         updateUndoButton } from '/static/editor-edit.js'
import { savedBackingMute } from '/static/editor-keys.js'
import { renderLineList } from '/static/editor-lines.js'
import { schedulePreview, seekToMs } from '/static/editor-preview.js'
import { scheduleAutosave } from '/static/editor-save.js'
import { CANVAS_H, MIN_WORD_MS, PPS_BASE, S, TL_ZOOMS, TL_ZOOM_KEY, WAVE_H, WAVE_Y, WORDS_H,
         WORDS_Y } from '/static/editor-state.js'

let PPS_X = PPS_BASE


// ── 區塊 C：波形＋逐字時間軸 ──────────────────────────────────────────
function msToX (ms) { return ms / 1000 * PPS_X }

function xToMs (x) { return x / PPS_X * 1000 }


/** 這台螢幕的像素密度。★上限 3★ 再高只是多耗記憶體，肉眼分不出來，
 *  而時間軸可能有上萬 px 寬（4 分鐘的歌 ≈ 29000 px），乘上去很可觀。 */
const dpr = () => Math.min(window.devicePixelRatio || 1, 3)


/** canvas 的單邊像素上限。★超過一格就整個失效★
 *
 * 實測（2026-09-18，Chromium）：65,535 可用、**65,536 就失敗** —— 正好是 2^16。
 * 失敗時 `getContext()` 仍然回得到東西、**不會拋任何錯誤**，但畫進去的東西
 * 讀不回來，畫面上只剩一個破圖符號。
 */
const MAX_CANVAS_EDGE = 65535


/** 時間軸攤開來的 CSS 寬度（整首歌有多寬）。 */
function timelineCssWidth () {
  return Math.max(200, Math.ceil(msToX(S.doc.duration_ms || 0)) + 40)
}


/** 畫布本身的 CSS 寬度：可視寬度的兩倍（左右各多畫半個畫面當緩衝），不超過整條時間軸。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 畫布只畫「看得到的那一段」，不再跟整首歌一樣寬 ★★（2026-10-04） ║
 * ║                                                                      ║
 * ║ 加了縮放之後，舊做法（畫布 ＝ 整首歌的寬度）撐不住：5 分鐘的歌放大 8  ║
 * ║ 倍是 288,000px，遠超過 canvas 的單邊上限 65,535 —— 只能把密度壓到    ║
 * ║ 0.23，字糊到認不出來，放大就失去意義。                                ║
 * ║                                                                      ║
 * ║ 現在：#tlInner 撐出整條時間軸的寬度（捲軸照舊），畫布只有可視寬度的   ║
 * ║ 兩倍、絕對定位在目前捲到的地方。捲動時只要還在畫好的範圍內就不重畫， ║
 * ║ 超出才換位置重畫（見 drawTimeline）。順帶的好處：拖字時每個          ║
 * ║ pointermove 重畫的面積從「整首歌」降到「兩個畫面」。                  ║
 * ║                                                                      ║
 * ║ ★座標系不變★ hitTest／拖曳／框選全都還是「整條時間軸的 CSS px」，    ║
 * ║   只是 canvasPos 改以 #tlInner 為基準（畫布會換位置，它不會）。       ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function tlCanvasCssWidth () {
  const view = $('#tlScroll')?.clientWidth || 1200
  return Math.min(timelineCssWidth(), Math.ceil(view * 2))
}


/** 時間軸**實際採用**的畫布密度。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 這個值不等於 dpr()，而且只能有一份 ★★（2026-09-18）               ║
 * ║                                                                      ║
 * ║ 長歌會被 canvas 的單邊上限夾住（見 sizeCanvases 的說明）。            ║
 * ║ ★`sizeCanvases()` 與 `drawTimeline()` 必須用同一個值★ —— 修 canvas   ║
 * ║ 超限那次只改了前者，後者仍用 `dpr()`：畫布照 0.754 倍配置、繪製卻     ║
 * ║ 乘 1.25 倍，整首歌的內容被畫到畫布外面。症狀是**時間軸一片空白、      ║
 * ║ 但 console 一個錯誤都沒有**，跟「canvas 超限」長得一模一樣，          ║
 * ║ 很容易誤判成沒修好。                                                  ║
 * ║                                                                      ║
 * ║ ★通則（本專案第三次踩到）：同一個值散在多處就是遲早漂移★             ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function timelineDpr () {
  // 畫布現在只有可視寬度的兩倍（見 tlCanvasCssWidth），正常不會碰到上限；
  // 上限仍留著當保險（超寬的螢幕 × 高密度）。
  return Math.min(dpr(), MAX_CANVAS_EDGE / tlCanvasCssWidth())
}


function sizeCanvases () {
  if (!$('#tlCanvas')) return          // 樣式頁沒有時間軸
  // 整條時間軸的寬度由 #tlInner 撐出來（捲軸靠它）；畫布只有可視範圍那麼寬
  const inner = $('#tlInner')
  if (inner) {
    inner.style.width = timelineCssWidth() + 'px'
    inner.style.height = CANVAS_H + 'px'
  }
  const width = tlCanvasCssWidth()
  S.tlOrigin = null                    // 尺寸變了，下一次畫時重新決定畫布貼在哪
  // ╔══════════════════════════════════════════════════════════════════╗
  // ║ ★★ 長歌的時間軸會超過 canvas 的單邊上限 ★★（2026-09-18 使用者回報）║
  // ║                                                                  ║
  // ║ （2026-10-04 起畫布只畫看得到的那一段，見 tlCanvasCssWidth；     ║
  // ║   以下是當時的紀錄，夾密度的保險仍留著）                          ║
  // ║ 時間軸寬度 ＝ 秒數 × PPS_X(120)，再乘螢幕密度。臨界值是          ║
  // ║     65535 ÷ 密度 ÷ 120                                           ║
  // ║ 在 DPR 1.25 的機器上只有 **437 秒（7 分 17 秒）** ——              ║
  // ║ 之前測的歌都 4–5 分鐘，所以一直沒踩到；使用者做了一首 **12:04**   ║
  // ║ 的〈可惜沒如果〉（724 秒 → 需要 108,712 px）就當場整塊壞掉。      ║
  // ║                                                                  ║
  // ║ ★把密度夾住，不要改 CSS 寬度★ hitTest／拖曳的座標運算全都是      ║
  // ║   CSS px，動了那個等於要改整套座標系；夾密度則完全不影響它們，    ║
  // ║   代價只是超長的歌波形會比較糊（12 分鐘的歌 k≈0.75）。           ║
  // ║                                                                  ║
  // ║ ★夾住之後的值要跟 drawTimeline 共用★ 見 timelineDpr()。          ║
  // ╚══════════════════════════════════════════════════════════════════╝
  const k = timelineDpr()
  // 播放頭已改成 div（見 timeline.html）：高度在這裡設一次，位置由 rAF 用
  // transform 推。★不要每幀寫 style.height★ 那是多餘的 DOM 寫入。
  const ph = $('#tlPlayhead')
  if (ph) ph.style.height = CANVAS_H + 'px'
  for (const id of ['tlCanvas']) {
    const cv = $('#' + id)
    // ╔══════════════════════════════════════════════════════════════╗
    // ║ ★★ 波形糊掉是因為 canvas 沒有跟著螢幕密度放大 ★★              ║
    // ║ 在 150%／200% 縮放的螢幕上，一個 CSS px 其實是 1.5–2 個實體    ║
    // ║ 像素 —— canvas 只畫 1 個，瀏覽器再把它拉大，線條就糊了。       ║
    // ║ 做法：實際像素乘上密度，CSS 尺寸維持原樣，繪製前把座標系縮      ║
    // ║ 回去。這樣 hitTest／拖曳那些座標運算完全不用改，仍然是 CSS px。║
    // ╚══════════════════════════════════════════════════════════════╝
    cv.width = Math.round(width * k)
    cv.height = Math.round(CANVAS_H * k)
    cv.style.width = width + 'px'
    cv.style.height = CANVAS_H + 'px'
  }
}


/** 螢幕密度變了就重算畫布並重畫。
 *
 * ★沒有這段，換螢幕或按 Ctrl＋滾輪縮放之後波形就會糊掉★
 *   canvas 的實際像素是**載入當下**算好的，DPR 一變就對不上 ——
 *   在筆電外接螢幕之間拖來拖去、或臨時放大看細節時最容易遇到。
 *   matchMedia 的查詢字串綁死在當下的值，變動後不會再觸發，
 *   所以每次都要重新掛一次（arm）。
 */
function watchDpr () {
  let last = dpr()
  let mq = null
  const recheck = () => {
    arm()
    if (Math.abs(dpr() - last) < 0.01) return
    last = dpr()
    sizeCanvases(); drawTimeline()
  }
  const arm = () => {
    mq?.removeEventListener?.('change', recheck)
    mq = window.matchMedia(`(resolution: ${dpr()}dppx)`)
    mq.addEventListener?.('change', recheck)
  }
  arm()
  window.addEventListener('resize', recheck)
}


function flatWords () {
  const out = []
  for (const line of S.doc.lines || []) for (const w of line.words || []) out.push({ line, word: w })
  return out
}


// ★畫布顏色只在換主題時重讀★（2026-10-22 /simplify）原本每次重畫、每個字都 getPropertyValue
//   4–6 次，拖曳時一秒重畫幾十次。值存起來，themechange（手動切換）與系統亮暗變了才清掉。
const colorCache = new Map()
function themeColor (name) {
  let v = colorCache.get(name)
  if (v === undefined) {
    v = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
    colorCache.set(name, v)
  }
  return v
}


// ★拖曳時每一格畫面最多重畫一次★ pointermove 一秒可以來一百多次，比螢幕更新還快 ——
//   多畫的那幾次使用者根本看不到。放開滑鼠那一下照舊立刻畫（onPointerUp 直接呼叫 drawTimeline）。
let dragDrawQueued = false
function drawTimelineSoon () {
  if (dragDrawQueued) return
  dragDrawQueued = true
  requestAnimationFrame(() => { dragDrawQueued = false; drawTimeline() })
}


function drawTimeline () {
  const cv = $('#tlCanvas')
  if (!cv) return
  // 暫停時播放頭的迴圈沒在跑：縮放、換倍率之後位置要跟著重算（見 drawPlayhead）
  const ph = $('#tlPlayhead')
  if (ph && $('#video')) placePlayhead(ph)
  // ★畫布寬度跟不上可視寬度就先重算★ 頁面載入時時間軸可能還沒顯示（寬度 0，只能先
  //   用猜的 1200）。ResizeObserver 會補，但它在某些環境不觸發（分頁在背景、自動化
  //   測試）—— 畫布比畫面窄的話，右邊會有一段永遠是空白，所以每次畫之前都對一下。
  if ($('#tlScroll')?.clientWidth && tlPaintedWidth() !== tlCanvasCssWidth()) sizeCanvases()
  const ctx = cv.getContext('2d')
  // 縮回 CSS 座標系，底下所有繪製維持原本的數字（見 sizeCanvases）。
  // ★一定要用 timelineDpr()，不可以用 dpr()★ 長歌的畫布密度被上限夾過，
  //   這裡用原始密度的話，畫出來的東西會整個落在畫布外面（見該函式）。
  const k = timelineDpr()
  const CW = cv.width / k, CH = cv.height / k   // 畫布的 CSS 尺寸
  // 畫布貼在整條時間軸的哪裡（o）：可視範圍跑出上次畫好的那一段才換位置
  // （見 tlCanvasCssWidth）。之後所有繪製都用「整條時間軸」的座標，平移交給 transform。
  if (tlOutsidePainted()) {
    const box = $('#tlScroll')
    const view = box?.clientWidth || CW
    const off = box?.scrollLeft || 0
    S.tlOrigin = Math.round(Math.max(0, Math.min(off - (CW - view) / 2, timelineCssWidth() - CW)))
    cv.style.left = S.tlOrigin + 'px'
  }
  const o = S.tlOrigin
  ctx.setTransform(k, 0, 0, k, -o * k, 0)
  const col = themeColor
  ctx.clearRect(o, 0, CW, CH)

  ctx.fillStyle = col('--panel-2')
  ctx.fillRect(o, 0, CW, CH)

  // 間奏色帶 ＋ 倒數燈切換小方塊
  ctx.font = '11px sans-serif'
  for (const gap of S.doc.gaps || []) {
    const x1 = msToX(gap.start_ms), x2 = msToX(gap.end_ms)
    // ★中性色帶，不用琥珀★（2026-10-16 polish）前奏／間奏不是警告；寫死的琥珀在午夜藍底上
    //   變成一大片混濁的棕色。改用前景色的極淡一層 —— 亮暗兩種主題都只是「略深一點的區段」
    ctx.globalAlpha = 0.07
    ctx.fillStyle = col('--fg')
    ctx.fillRect(x1, 0, x2 - x1, CH)
    ctx.globalAlpha = 1
    ctx.fillStyle = col('--muted')
    // canvas 上的字 DOM 看不到，英文模式要自己翻（web/i18n.js）
    const label = tr({ intro: '前奏', interlude: '間奏', outro: '尾奏' }[gap.type] || gap.type)
    ctx.fillText(label, x1 + 4, 12)
    gap._toggleRect = [x1 + 4, 16, 12, 12]
    ctx.strokeStyle = col('--muted')
    ctx.strokeRect(...gap._toggleRect)
    if (gap.countdown) {
      ctx.fillStyle = col('--accent')
      ctx.fillRect(gap._toggleRect[0] + 2, gap._toggleRect[1] + 2, 8, 8)
    }
  }

  // 行分隔線 ＋ 行號
  // ★還沒有時間的行不畫★（2026-10-02）打點對齊的歌，沒打點的行起訖都是 0，
  //   全部畫在 0 秒會疊成一團（字也一樣，見下面逐字色塊）。
  ctx.strokeStyle = col('--line')
  ctx.fillStyle = col('--muted')
  for (const line of S.doc.lines || []) {
    if (!(line.end_ms > line.start_ms)) continue
    const x = msToX(line.start_ms)
    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, CH); ctx.stroke()
    ctx.fillText(`L${line.index + 1}`, x + 3, CH - 4)
  }
  // ★逐句打點的位置★（§6.4.18）一個小三角形 —— 切回時間軸時看得到「我打在哪裡」，
  //   對照模型對出來的句首差多少
  ctx.fillStyle = col('--accent')
  for (const line of S.doc.lines || []) {
    if (line.tap_start_ms == null) continue
    const x = msToX(line.tap_start_ms)
    ctx.beginPath(); ctx.moveTo(x - 5, 0); ctx.lineTo(x + 5, 0); ctx.lineTo(x, 8); ctx.closePath(); ctx.fill()
  }

  // 波形
  if (S.peaks?.length) {
    const midY = WAVE_Y + WAVE_H / 2
    const pxPerPoint = PPS_X / S.peaksPps
    ctx.fillStyle = col('--accent')
    ctx.globalAlpha = 0.55
    // 從畫布左緣那一點開始畫，超過右緣就停（不必從第 0 秒掃起）
    const i0 = Math.max(0, Math.floor(o / pxPerPoint) - 1)
    const hOf = i => Math.max(1, S.peaks[i] * (WAVE_H / 2))
    if (pxPerPoint <= 3) {
      for (let i = i0; i < S.peaks.length; i++) {
        const x = i * pxPerPoint
        if (x > o + CW) break
        const h = hOf(i)
        ctx.fillRect(x, midY - h, Math.max(1, pxPerPoint), h * 2)
      }
    } else {
      // ★放大之後改畫成連起來的輪廓★（2026-10-04）波形一秒只有 S.peaksPps 個點，
      //   放大 8 倍時每點有 19px 寬，照舊畫長條會變成一階一階的方塊、看不出起音的斜率。
      //   改成以每點的中心連線，上半邊畫過去、下半邊對稱畫回來，填成一塊。
      let i1 = i0
      while (i1 < S.peaks.length - 1 && i1 * pxPerPoint <= o + CW) i1++
      const cx = i => i * pxPerPoint + pxPerPoint / 2
      ctx.beginPath()
      ctx.moveTo(cx(i0), midY)
      for (let i = i0; i <= i1; i++) ctx.lineTo(cx(i), midY - hOf(i))
      for (let i = i1; i >= i0; i--) ctx.lineTo(cx(i), midY + hOf(i))
      ctx.closePath()
      ctx.fill()
    }
    ctx.globalAlpha = 1
  }

  // ★和聲靜音的時段★（2026-10-10，§4.4.3）蓋在波形上的淡紫色區塊＋頂端一條實線。
  //   ★畫在波形區、不畫在字的那一排★ 第一版畫在底部，被字的色塊蓋住、只剩字縫裡
  //   露出幾小段（實測截圖抓到）。已儲存的才畫。
  ctx.font = '11px sans-serif'
  for (const m of savedBackingMute()) {
    const x1 = msToX(m.start_ms), x2 = msToX(m.end_ms)
    // 顏色是 app.css 的 --tl-mute（2026-10-17 colorize：原本寫死在這裡）
    ctx.fillStyle = col('--tl-mute')
    ctx.globalAlpha = 0.16; ctx.fillRect(x1, WAVE_Y, x2 - x1, WAVE_H)
    ctx.globalAlpha = 0.85; ctx.fillRect(x1, WAVE_Y, x2 - x1, 3)
    ctx.globalAlpha = 1
    ctx.fillText(tr('🔇 和聲靜音'), x1 + 3, WAVE_Y + 15)
  }

  // ★字縫接起來的標示★（2026-09-23）先畫，色塊蓋在上面
  drawBridges(ctx, col)

  // 逐字色塊（還沒有時間的字不畫，理由同上）
  // ★畫布外的字不畫，但鎖頭的點擊範圍要清掉★ 那是上一次畫的位置（可能是別的
  //   縮放倍率），留著的話 hitLockIcon 會在空白處點到一個看不見的鎖頭。
  const lo = o - 8, hi = o + CW + 8
  for (const line of S.doc.lines || []) {
    for (const word of line.words || []) {
      if (!(word.end_ms > word.start_ms)) continue
      if (msToX(word.end_ms) < lo || msToX(word.start_ms) > hi) { word._lockRect = null; continue }
      drawWord(ctx, col, word)
    }
  }
}


/** 畫布目前的 CSS 寬度（sizeCanvases 寫進去的那個值）。 */
function tlPaintedWidth () {
  return parseFloat($('#tlCanvas')?.style.width) || 0
}


/** 可視範圍是不是已經跑出畫布上次畫好的那一段（是的話要換位置重畫）。 */
function tlOutsidePainted () {
  const cv = $('#tlCanvas'), box = $('#tlScroll')
  if (!cv || S.tlOrigin == null) return true
  if (!box) return false
  const CW = tlPaintedWidth()
  const o = S.tlOrigin, off = box.scrollLeft
  // 右邊：畫布右緣已經是整條時間軸的盡頭就不算跑出去（歌比畫面短時永遠如此）
  return off < o || (off + box.clientWidth > o + CW + 0.5 && o + CW < timelineCssWidth() - 0.5)
}


// ── 時間軸縮放（2026-10-04 使用者要求）──────────────────────────────────
/**
 * 「某個字那格太小，滑鼠不好點擊，我需要放大能方便調整」。
 *
 * 三個入口：工具列的 －／＋（點中間的百分比回到 100%）、Ctrl＋滾輪（以滑鼠
 * 所在的時間點為中心）、快捷鍵（內建 ＝ 與 －，可在 ⌨ 改）。
 *
 * ★縮放時「錨點」那一刻的時間要留在畫面上同一個位置★ 不然一放大，原本盯著的字
 *   就被推出畫面，使用者得再捲回去找。錨點的優先順序：滑鼠位置 → 選取的字
 *   （在畫面內的話）→ 可視範圍正中央。
 * ★拖曳／框選進行中不縮放★ 那兩個操作記的是按下當時的 px 位置，換了倍率會錯位。
 */
function setTimelineZoom (z, anchorX) {
  const box = $('#tlScroll')
  z = TL_ZOOMS.includes(z) ? z : 1
  if (!box || S.drag || S.marquee) return
  if (z === S.tlZoom) { renderZoomUi(); return }
  if (anchorX == null) {
    const w = S.selected?.word
    const cx = w ? (msToX(w.start_ms) + msToX(w.end_ms)) / 2 - box.scrollLeft : NaN
    anchorX = (cx >= 0 && cx <= box.clientWidth) ? cx : box.clientWidth / 2
  }
  const anchorMs = xToMs(box.scrollLeft + anchorX)
  S.tlZoom = z
  PPS_X = PPS_BASE * z
  $('#wordEditInput')?.blur()          // 改字的輸入框是照舊倍率擺的，先收掉（失焦＝確定）
  sizeCanvases()
  box.scrollLeft = Math.max(0, msToX(anchorMs) - anchorX)
  drawTimeline()
  renderZoomUi()
  try { localStorage.setItem(TL_ZOOM_KEY, String(z)) } catch { /* 私密視窗等 */ }
}


/** 往大（dir＝1）或往小（dir＝-1）跳一段。 */
function stepTimelineZoom (dir, anchorX) {
  const i = TL_ZOOMS.indexOf(S.tlZoom)
  const j = Math.max(0, Math.min(TL_ZOOMS.length - 1, (i < 0 ? TL_ZOOMS.indexOf(1) : i) + dir))
  setTimelineZoom(TL_ZOOMS[j], anchorX)
}


function renderZoomUi () {
  const label = $('#tlZoomLabel')
  if (!label) return
  label.textContent = `${Math.round(S.tlZoom * 100)}%`
  $('#tlZoomOut').disabled = S.tlZoom <= TL_ZOOMS[0]
  $('#tlZoomIn').disabled = S.tlZoom >= TL_ZOOMS[TL_ZOOMS.length - 1]
}


/** 縮放按鈕、Ctrl＋滾輪、捲動時補畫、可視寬度改變時重算畫布。 */
function wireTimelineView () {
  const box = $('#tlScroll')
  if (!box) return
  // 換主題：畫布的顏色在重畫時才讀 CSS 變數，要重畫一次（common.js 的 initTheme 發的事件）。
  //   等一格再畫：View Transition 換主題時，新的樣式在這一格之後才生效
  addEventListener('themechange', () => requestAnimationFrame(() => { colorCache.clear(); drawTimeline() }))
  // 換介面語言：canvas 上的「前奏」「和聲靜音」要重畫（2026-10-29）
  addEventListener('langchange', () => requestAnimationFrame(() => drawTimeline()))
  // 「跟隨系統」時系統切亮暗不會發 themechange —— 一樣要清掉存著的顏色
  matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change',
    () => requestAnimationFrame(() => { colorCache.clear(); drawTimeline() }))
  // 上次的倍率（只在這台瀏覽器）。在第一次 sizeCanvases 之前套上，不必捲動。
  try {
    const z = Number(localStorage.getItem(TL_ZOOM_KEY))
    if (TL_ZOOMS.includes(z)) { S.tlZoom = z; PPS_X = PPS_BASE * z }
  } catch { /* 讀不到就用 1 */ }

  $('#tlZoomIn').onclick = () => stepTimelineZoom(1)
  $('#tlZoomOut').onclick = () => stepTimelineZoom(-1)
  $('#tlZoomLabel').onclick = () => setTimelineZoom(1)
  renderZoomUi()

  // 捲動：只有跑出畫好的那一段才重畫（捲動事件一格畫面最多一次，不必再節流）
  box.addEventListener('scroll', () => { if (tlOutsidePainted()) drawTimeline() }, { passive: true })

  // Ctrl＋滾輪縮放。★要 passive: false 才能 preventDefault★ 否則瀏覽器會同時縮放整頁。
  // ★累積到一格才跳一段★ 觸控板的雙指縮放也是送 Ctrl＋滾輪，但一次只有幾個 px，
  //   每個事件都跳一段的話輕輕一捏就直接衝到 8 倍。
  let acc = 0, accTimer = null
  box.addEventListener('wheel', e => {
    if (!e.ctrlKey && !e.metaKey) return
    e.preventDefault()
    acc += e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY
    clearTimeout(accTimer)
    accTimer = setTimeout(() => { acc = 0 }, 250)
    if (Math.abs(acc) < 60) return
    const dir = acc < 0 ? 1 : -1       // 滾輪往上（deltaY < 0）＝放大
    acc = 0
    stepTimelineZoom(dir, e.clientX - box.getBoundingClientRect().left)
  }, { passive: false })

  // 可視寬度變了（拉視窗、切換全螢幕）→ 畫布跟著重算。隱藏時（打點模式）寬度是 0，略過。
  if ('ResizeObserver' in window) {
    let lastW = box.clientWidth
    new ResizeObserver(() => {
      const w = box.clientWidth
      if (!w || w === lastW) return
      lastW = w
      sizeCanvases(); drawTimeline()
    }).observe(box)
  }
}


/** 這一行裡，掃字會直接接過去的字縫：回傳 [[縫的起點 ms, 終點 ms], …]。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 判準必須與後端 `karaoke.build_karaoke_tokens` 一模一樣 ★★        ║
 * ║                                                                      ║
 * ║ 真正決定「接不接」的是後端（成品與即時預覽都走它）；這裡只是在時間軸 ║
 * ║ 上把結果畫出來。兩邊判得不一樣，就會變成「時間軸說會接、畫面卻停了」║
 * ║ —— `scripts/test_word_bridge.py` 會拿同一批案例同時跑兩邊比對。     ║
 * ║                                                                      ║
 * ║ 規則：同一行、相鄰兩個字，0 < 縫 < 門檻 才接。行首第一個字前面的空白 ║
 * ║ 不算（那是淡入提前量）。「縫的起點」是**目前為止最晚的字尾**（acc），║
 * ║ 不是上一個字的字尾 —— 字有重疊時兩者不同，後端用的是前者。          ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function bridgeSpans (words, thresholdMs) {
  const out = []
  if (!(thresholdMs > 0)) return out
  let acc = null
  for (const w of words || []) {
    if (acc !== null && w.start_ms > acc && w.start_ms - acc < thresholdMs) {
      out.push([acc, w.start_ms])
    }
    acc = Math.max(acc ?? -Infinity, w.start_ms, w.end_ms)
  }
  return out
}


/** 在時間軸上把「會接起來的字縫」畫成一條連接條。
 *
 * ★時間軸上看到的縫，不等於畫面上會停★ 不標出來的話，使用者會對著一個
 *   根本不會停的縫猛調 —— 「預覽即所見」也要延伸到時間軸上。
 *   畫在色塊中段、半透明，不搶色塊本身（信心度的底色）的注意力。
 */
function drawBridges (ctx, col) {
  const th = S.style?.word_bridge_ms || 0
  if (th <= 0) return
  ctx.save()
  ctx.fillStyle = col('--accent')
  ctx.globalAlpha = 0.5
  const y = WORDS_Y + WORDS_H * 0.38, h = Math.max(4, WORDS_H * 0.24)
  for (const line of S.doc.lines || []) {
    for (const [a, b] of bridgeSpans(line.words, th)) {
      const x1 = msToX(a), x2 = msToX(b)
      ctx.fillRect(x1, y, Math.max(1, x2 - x1), h)
    }
  }
  ctx.restore()
}


function drawWord (ctx, col, word) {
  const x1 = msToX(word.start_ms), x2 = msToX(word.end_ms)
  const w = Math.max(2, x2 - x1)
  const selected = S.selected && S.selected.word === word
  const picked = S.multi.has(word)

  // ★顏色一律走主題變數★（2026-10-17 colorize）原本寫死藍色、#dc2626、#d97706 —— 琥珀在暗色主題
  //   會跟香檳金撞色（DESIGN 已因此把「等待」改成橘），畫布沒跟著改。淡底用 globalAlpha 疊同一個顏色。
  ctx.fillStyle = col('--panel')
  ctx.fillRect(x1, WORDS_Y, w, WORDS_H)
  const tint = selected ? null
    : picked ? ['--hl', 0.30]
      : word.confidence < 0.15 ? ['--err', 0.28]
        : word.confidence < 0.30 ? ['--warn', 0.24] : null
  if (selected) { ctx.fillStyle = col('--accent'); ctx.fillRect(x1, WORDS_Y, w, WORDS_H) }
  else if (tint) {
    ctx.globalAlpha = tint[1]; ctx.fillStyle = col(tint[0])
    ctx.fillRect(x1, WORDS_Y, w, WORDS_H); ctx.globalAlpha = 1
  }
  ctx.lineWidth = (selected || picked) ? 2 : 1
  ctx.strokeStyle = (selected || picked) ? col('--accent') : col('--line')
  ctx.strokeRect(x1 + 0.5, WORDS_Y + 0.5, w - 1, WORDS_H - 1)

  // ★信心度用顏色＋圖示＋數字三重標示★（無障礙要求，規格書 §7.3）
  if (word.confidence < 0.30) {
    ctx.strokeStyle = col(word.confidence < 0.15 ? '--err' : '--warn')
    ctx.lineWidth = 2
    ctx.beginPath(); ctx.moveTo(x1, WORDS_Y); ctx.lineTo(x2, WORDS_Y); ctx.stroke()
  }

  ctx.save()
  ctx.beginPath(); ctx.rect(x1, WORDS_Y, w, WORDS_H); ctx.clip()
  ctx.fillStyle = selected ? col('--accent-fg') : col('--fg')
  ctx.font = '13px "Noto Sans TC", sans-serif'
  ctx.textBaseline = 'middle'
  ctx.fillText(word.text, x1 + 3, WORDS_Y + WORDS_H / 2 - 4)
  if (word.confidence < 0.30) {
    ctx.font = '10px sans-serif'
    ctx.fillText(`${word.confidence < 0.15 ? '⛔' : '⚠'} ${word.confidence.toFixed(2)}`,
      x1 + 3, WORDS_Y + WORDS_H - 8)
  }
  // ★鎖頭圖示要記住自己的點擊範圍★ 供 hitLockIcon() 判斷「雙擊的是鎖頭
  //   本身」還是「雙擊字的其他地方（要開文字編輯）」。
  if (word.locked) {
    const lx = Math.max(x1 + 3, x2 - 15), ly = WORDS_Y + 2
    word._lockRect = [lx, ly, 15, 15]
    ctx.font = '12px sans-serif'
    ctx.textBaseline = 'top'
    ctx.fillText('🔒', lx, ly)
  } else {
    word._lockRect = null
  }
  // 單字級聲部：色塊左下角標一個字，不然指定完看不出來哪些字被改了
  if (word.singer) {
    ctx.font = '10px sans-serif'
    ctx.textBaseline = 'bottom'
    ctx.fillStyle = col('--accent')
    ctx.fillText(tr(word.singer), x1 + 3, WORDS_Y + WORDS_H - 1)
  }
  ctx.restore()
}


/** 每幀把播放頭移到目前的時間位置。
 *
 * ★用 transform 推一個 div，不要用 canvas 重畫★（2026-09-14）
 *   舊版是一層與時間軸同寬的 canvas（實測 **44794×176 ＝ 790 萬像素**），
 *   每個 rAF 都 `clearRect` 整張、再畫一條 2px 的線。每秒 60 次吃滿合成
 *   資源，音訊解碼被排擠 —— 使用者回報「時間軸頁切原始音軌會 lag、斷斷
 *   續續」，而製作頁與樣式頁完全正常（它們沒有時間軸、不跑這條迴圈）。
 *   `transform` 只影響合成層，瀏覽器不必重繪任何像素。
 */
/* ★暫停時不跑 rAF 迴圈★（2026-10-17，impeccable optimize）
 *   原本這條迴圈無條件每格排下一格：影片暫停時位置根本不變，照樣每秒跑 60–120 次
 *   （audit 實測暫停 3 秒 361 次），筆電放著就是在耗電。而且被呼叫兩次（初始化、打點模式
 *   切換）就會變成兩條迴圈同時跑。現在：
 *     · drawPlayhead() ＝「畫一次」＋「正在播放就確保有一條（且只有一條）迴圈」
 *     · 迴圈在影片暫停／結束時自己停；play 時重新開始
 *     · 暫停中位置會變的情況（跳轉、縮放、重畫時間軸）由事件與 drawTimeline() 各畫一次 */
let playheadLoop = false
let playheadWired = false
function placePlayhead (ph) {
  ph.style.transform = `translateX(${msToX($('#video').currentTime * 1000)}px)`
}
function playheadTick () {
  const ph = $('#tlPlayhead')
  const v = $('#video')
  if (!ph || !v || v.paused || v.ended) { playheadLoop = false; return }
  placePlayhead(ph)
  requestAnimationFrame(playheadTick)
}
function drawPlayhead () {
  const ph = $('#tlPlayhead')
  if (!ph) return                      // 樣式頁不跑這條 rAF 迴圈
  const v = $('#video')
  placePlayhead(ph)
  if (!playheadWired && v) {
    playheadWired = true
    v.addEventListener('play', drawPlayhead)
    for (const ev of ['seeked', 'seeking', 'timeupdate', 'loadedmetadata']) {
      v.addEventListener(ev, () => { if (v.paused) placePlayhead(ph) })
    }
  }
  if (!playheadLoop && v && !v.paused && !v.ended) {
    playheadLoop = true
    requestAnimationFrame(playheadTick)
  }
}


/** 播放中讓時間軸跟著播放頭走。
 *
 * ★播放頭會畫、但畫面不會跟★（2026-09-14 使用者回報）
 *   時間軸是橫向捲動的，一首歌有數千像素寬（〈交換餘生〉6 分 12 秒 ＝
 *   44794px，可視區只有 1398px）。播放頭照著時間往右跑，十幾秒後就出了
 *   可視區 —— 使用者看到的是一條不動的波形，與影片、歌詞行完全對不上。
 *
 * ★掛在 timeupdate 不掛 rAF★ 第一版寫在 `drawPlayhead()` 的 rAF 迴圈裡，
 *   但那是「每幀畫一條線」的視覺工作，捲動是狀態變更、不需要每幀算；
 *   更要緊的是 **rAF 在分頁不可見時會被瀏覽器完全凍結**（實測 1 秒 0 幀），
 *   把邏輯藏在裡面既難測、職責也不對。改掛 timeupdate 之後與歌詞行高亮
 *   同一個時機，兩個區塊必定同步。
 *
 * ★不是每次都置中★ 那樣畫面會一直平移、看波形很暈。只有播放頭接近邊緣
 *   （左右各留 15%）才把它拉回中央，跟影片剪輯軟體的行為一致。
 * ★暫停時完全不動★ 使用者這時多半在手動捲動找某個字，不能跟他搶。
 */
function followPlayhead () {
  const box = $('#tlScroll')
  const video = $('#video')
  if (!box || !video || video.paused) return
  const x = msToX(video.currentTime * 1000)
  const margin = box.clientWidth * 0.15
  const left = box.scrollLeft
  if (x < left + margin || x > left + box.clientWidth - margin) {
    box.scrollLeft = Math.max(0, x - box.clientWidth / 2)
  }
}


function centerTimelineOn (ms) {
  const box = $('#tlScroll')
  if (!box) return                     // 樣式頁按「上／下一行」只跳影片，不捲時間軸
  box.scrollLeft = Math.max(0, msToX(ms) - box.clientWidth / 2)
}


// ── 拖曳互動 ──────────────────────────────────────────────────────────
function canvasPos (e) {
  // ★以整條時間軸（#tlInner）為基準，不以畫布為基準★（2026-10-04）
  //   畫布只有可視範圍那麼寬、捲動時會換位置；#tlInner 的左緣才是「0 秒」。
  const r = $('#tlInner').getBoundingClientRect()
  return { x: e.clientX - r.left, y: e.clientY - r.top }
}


function hitTest (x, y) {
  if (y < WORDS_Y || y > WORDS_Y + WORDS_H) return null
  for (const { line, word } of flatWords()) {
    if (!(word.end_ms > word.start_ms)) continue   // 沒畫出來的字點不到
    const x1 = msToX(word.start_ms), x2 = msToX(word.end_ms)
    if (x >= x1 - 4 && x <= x2 + 4) {
      let mode = 'move'
      if (Math.abs(x - x1) <= 5) mode = 'resize-start'
      else if (Math.abs(x - x2) <= 5) mode = 'resize-end'
      return { line, word, mode }
    }
  }
  return null
}


/** 游標要隨著「現在點下去會做什麼」改變。
 *
 * ★邊緣是調長度、中間是整字平移，兩者手感完全不同★ 但預設都是一隻手，
 *   使用者只能靠試出來（2026-09-11 回報「希望邊緣變成 ↔」）。
 *   拖曳進行中不覆蓋 —— 那時的游標由 onPointerDown 決定。
 */
function onHoverCursor (e) {
  if (S.drag || S.marquee) return
  const { x, y } = canvasPos(e)
  const hit = hitTest(x, y)
  $('#tlCanvas').style.cursor =
    !hit ? 'default' : hit.mode === 'move' ? 'grab' : 'ew-resize'
}


function hitGapToggle (x, y) {
  for (const gap of S.doc.gaps || []) {
    const r = gap._toggleRect
    if (r && x >= r[0] && x <= r[0] + r[2] && y >= r[1] && y <= r[1] + r[3]) return gap
  }
  return null
}


/** 命中鎖頭圖示本身（比 hitTest 的整字範圍窄很多）。 */
function hitLockIcon (x, y) {
  for (const { word } of flatWords()) {
    const r = word._lockRect
    if (r && x >= r[0] && x <= r[0] + r[2] && y >= r[1] && y <= r[1] + r[3]) return word
  }
  return null
}


/** 解鎖：下次重新對齊時這個字就會被新結果覆蓋（規格書 §7.3「鎖定」的逆操作）。 */
function unlockWord (word) {
  pushUndo()
  word.locked = false
  drawTimeline()
  scheduleAutosave()
  toast('已解鎖，下次重新對齊時會被覆蓋', 'ok')
}


/** 依模式把 delta 套到字上，並夾在鄰字邊界內（不可以吃到別人的時間）。 */
function applyDrag (word, mode, startStart, startEnd, deltaMs, prev, next) {
  const dur = startEnd - startStart
  if (mode === 'move') {
    let ns = startStart + deltaMs, ne = startEnd + deltaMs
    const lo = prev ? prev.end_ms : 0
    const hi = next ? next.start_ms : Infinity
    if (ns < lo) { ns = lo; ne = lo + dur }
    if (ne > hi) { ne = hi; ns = hi - dur }
    word.start_ms = Math.round(ns); word.end_ms = Math.round(ne)
  } else if (mode === 'resize-start') {
    const lo = prev ? prev.end_ms : 0
    const hi = startEnd - MIN_WORD_MS
    word.start_ms = Math.round(Math.min(Math.max(startStart + deltaMs, lo), hi))
  } else if (mode === 'resize-end') {
    const hi = next ? next.start_ms : (S.doc.duration_ms || Infinity)
    const lo = startStart + MIN_WORD_MS
    word.end_ms = Math.round(Math.max(Math.min(startEnd + deltaMs, hi), lo))
  }
}


// ★行的起訖必須來自同一批字的同一個來源★（handoff.md 記過的教訓——
//   《告白氣球》曾經因為 start 取字、end 取舊值的 max，混出 56s/145s/136s
//   三個歪掉的行時間）。永遠只用 words[0]/words[-1] 重算，不留舊值。
function recomputeLine (line) {
  if (!line.words.length) return
  line.start_ms = line.words[0].start_ms
  line.end_ms = line.words[line.words.length - 1].end_ms
}


/** 依新的 tokens 重建整行文字，**保留原文的標點與空白**。
 *
 * ★為什麼不能直接 words.join('')★
 *   `line.text` 帶有 words 裡沒有的標點與空白（tokenize 會把它們剝掉），
 *   而 ASS 的斷行演算法（`app/core/ass/wrap.py` 的 `break_candidates`）正是
 *   靠它們找切點 —— 直接 join 會把切點線索全部洗掉，讓**每一行**都掉到
 *   最後的「中點硬切」，比不同步更糟。
 *
 * ★為什麼一定要同步★
 *   `break_candidates` 是逐字元比對 `ch === tok[pos]`，只要 `line.text` 與
 *   words 對不上，比對就從那個字卡住、後面全部失聯，`after_space` 變成空集合
 *   → 切點優先序①②③全部落空 → 中點硬切。2026-09-13 實測：把第 4 個字
 *   「非」改成「飛」，該行斷行就從「…熱情冷卻／妳出現…」變成「…熱情／冷卻妳出現…」。
 *
 * 作法：拿「改動前的文字」與「改動前的 tokens」對齊，取出夾在 token 之間的
 * 填充字串（標點、空白），再與新的 tokens 交錯組回去。
 */
function rebuildLineText (oldText, oldTokens, newTokens) {
  // ① 對齊：掃過原文，記下每個「屬於 token 的字元」落在原文的哪個位置。
  //    掃不到的字元就是填充物（標點、空白），它們的位置因此被隱含保留。
  const chars = [...oldText]
  const toks = oldTokens.map(t => [...t])
  const tokenPos = []                     // tokenPos[k] = 第 k 個 token 字元的索引
  let ti = 0, pos = 0
  for (let i = 0; i < chars.length; i++) {
    const tok = toks[ti]
    if (tok !== undefined && pos < tok.length && chars[i] === tok[pos]) {
      tokenPos.push(i)
      if (++pos === tok.length) { ti++; pos = 0 }
    }
  }
  const o = toks.flat(), n = newTokens.flatMap(t => [...t])
  // ★對齊沒走完 = line.text 本來就與 words 對不上★（修正前留下的舊資料）
  //   這時填充物的位置不可信，退回單純串接：標點雖然沒了，但至少文字是對的，
  //   而「文字對」正是這個函式要保證的事。
  if (ti !== toks.length || tokenPos.length !== o.length) return n.join('')

  // ② 找出共同前綴與共同後綴 —— 真正變動的只有夾在中間那一段。
  //    ★不能用「第幾個 token」對應★ 拆字／合字會讓 token 數量改變，
  //    用索引對應的話改動點之後的填充物會整批挪位（空白跑到隔壁字後面）。
  //    改用字元層級的前後綴比對，token 數量變不變都對得上。
  let p = 0
  while (p < o.length && p < n.length && o[p] === n[p]) p++
  let s = 0
  while (s < o.length - p && s < n.length - p && o[o.length - 1 - s] === n[n.length - 1 - s]) s++

  // ③ 只換掉改動區間，區間外的標點與空白原封不動留在原位
  const start = tokenPos[p] ?? chars.length
  const end = tokenPos[o.length - s] ?? chars.length
  return chars.slice(0, start).join('') + n.slice(p, n.length - s).join('')
       + chars.slice(end).join('')
}


/** 改完字／拆完／合完之後呼叫：把 line.text 同步成 words 的內容。
 *  `oldTokens` 必須在**改動之前**取好。 */
function syncLineText (line, oldTokens) {
  line.text = rebuildLineText(line.text, oldTokens, line.words.map(w => w.text))
}


function neighborsOf (word) {
  const flat = flatWords()
  const gi = flat.findIndex(f => f.word === word)
  return {
    prev: gi > 0 ? flat[gi - 1].word : null,
    next: (gi >= 0 && gi < flat.length - 1) ? flat[gi + 1].word : null,
  }
}


function onPointerDown (e) {
  const { x, y } = canvasPos(e)
  if (e.button === 2) return          // 右鍵交給 onContextMenu
  hideCtxMenu()

  const gap = hitGapToggle(x, y)
  if (gap) {
    gap.countdown = !gap.countdown
    drawTimeline(); schedulePreview(); scheduleAutosave()
    return
  }
  const hit = hitTest(x, y)

  // ★Shift ＋ 拖曳空白處 = 框選★ 單純拖曳空白處仍然是移動播放頭
  //   （那是使用者最常做的事，不該被框選搶走）。
  if (e.shiftKey && !hit) { startMarquee(e, x, y); return }

  if (!hit) {
    if (!e.ctrlKey && !e.metaKey) clearMulti()
    seekToMs(xToMs(x))
    return
  }

  // Ctrl／Cmd ＋ 點字 = 加入或移出多選，不進入拖曳
  if (e.ctrlKey || e.metaKey) {
    if (S.multi.has(hit.word)) S.multi.delete(hit.word)
    else S.multi.add(hit.word)
    S.selected = hit
    drawTimeline(); renderSelInfo()
    return
  }
  // 點到不在多選裡的字 → 視為重新開始選
  if (!S.multi.has(hit.word)) clearMulti()

  pushUndo()
  S.selected = hit
  // ★鄰字只算一次★ 拖曳中每個 pointermove 都要用到，若每次都重新掃過
  //   全部歌詞字（一首歌常有上千字）純屬浪費——邊界在放開滑鼠前不會變。
  const { prev, next } = neighborsOf(hit.word)
  // 拖曳多選中的字 = 整批一起移動（與工具列的平移同一套夾限邏輯）
  const batch = (S.multi.size > 1 && S.multi.has(hit.word))
    ? [...S.multi].map(w => ({ word: w, s0: w.start_ms, e0: w.end_ms }))
    : null
  S.drag = { ...hit, startX: x, startStart: hit.word.start_ms, startEnd: hit.word.end_ms,
            moved: false, prev, next, batch, range: batch ? batchRange(S.multi) : null }
  // 拖曳中鎖住游標：調長度維持 ↔、整字平移變成握拳
  $('#tlCanvas').style.cursor = hit.mode === 'move' ? 'grabbing' : 'ew-resize'
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp, { once: true })
  // ★被瀏覽器取消的拖曳要整個還原★（2026-10-17，impeccable harden）觸控時手指一滑，瀏覽器可能把
  //   這個手勢拿去捲動，送 pointercancel 而不是 pointerup。原本沒處理：S.drag 卡住（之後連縮放都
  //   沒反應）、pointermove 沒拿掉，下一次滑動會繼續拖那個字 —— 無聲地改壞時間（audit 實測）。
  window.addEventListener('pointercancel', onPointerCancel, { once: true })
  drawTimeline()
}

/** 拖曳被取消（觸控被拿去捲動、視窗失去焦點…）：字回到原位、拿掉那筆復原紀錄、清乾淨。 */
function onPointerCancel () {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  const d = S.drag
  if (d) {
    if (d.batch) for (const b of d.batch) { b.word.start_ms = b.s0; b.word.end_ms = b.e0 }
    else { d.word.start_ms = d.startStart; d.word.end_ms = d.startEnd }
    S.undoStack.pop()
    updateUndoButton()
  }
  S.drag = null
  $('#tlCanvas').style.cursor = 'default'
  drawTimeline()
  schedulePreview()
  renderSelInfo()
}


/** 一批字整體能往前／往後移多少（撞到批次以外的鄰字就停）。 */
function batchRange (set) {
  const flat = flatWords()
  let lo = -Infinity, hi = Infinity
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
  return { lo, hi }
}


function onPointerMove (e) {
  if (!S.drag) return
  const { x } = canvasPos(e)
  const deltaMs = xToMs(x - S.drag.startX)
  if (Math.abs(deltaMs) > 5) S.drag.moved = true

  if (S.drag.batch && S.drag.mode === 'move') {
    // ★整批用同一個位移★ 逐字各自夾限會讓被擋住的那幾個原地不動，
    //   整批的相對關係就散掉了（同 shiftWords 的說明）。
    const d = Math.round(Math.max(S.drag.range.lo, Math.min(S.drag.range.hi, deltaMs)))
    for (const b of S.drag.batch) { b.word.start_ms = b.s0 + d; b.word.end_ms = b.e0 + d }
  } else {
    applyDrag(S.drag.word, S.drag.mode, S.drag.startStart, S.drag.startEnd,
              deltaMs, S.drag.prev, S.drag.next)
  }
  drawTimelineSoon()
  schedulePreview()
}


function onPointerUp () {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointercancel', onPointerCancel)
  $('#tlCanvas').style.cursor = 'default'   // 放開後交還給 onHoverCursor
  if (S.drag?.moved) {
    if (S.drag.batch) {
      const set = new Set(S.drag.batch.map(b => b.word))
      for (const b of S.drag.batch) b.word.locked = true
      for (const line of S.doc.lines) if (line.words.some(w => set.has(w))) recomputeLine(line)
    } else {
      S.drag.word.locked = true
      recomputeLine(S.drag.line)
    }
    scheduleAutosave()
  } else {
    S.undoStack.pop()   // 純點選、沒有實際移動，剛剛那筆 undo 記錄不需要
    updateUndoButton()
  }
  S.drag = null
  drawTimeline()
  renderLineList()
  // ★選取提示列也要更新★ 少了這行，單擊選一個字之後提示列會一直停在
  //   「尚未選取」——字明明有藍色選取框、批次平移也真的會動它，
  //   只有那行字在說謊（2026-09-13 實測）。
  renderSelInfo()
}


function onContextMenu (e) {
  const { x, y } = canvasPos(e)
  const hit = hitTest(x, y)
  if (!hit) return   // 沒點在任何字上，讓瀏覽器原生選單照常出現
  e.preventDefault()
  if (!S.multi.has(hit.word)) S.selected = hit
  drawTimeline()
  showCtxMenu(e, hit)
}

export { applyDrag, canvasPos, centerTimelineOn, drawPlayhead, drawTimeline, flatWords,
         followPlayhead, hitLockIcon, hitTest, msToX, neighborsOf, onContextMenu, onHoverCursor,
         onPointerDown, recomputeLine, setTimelineZoom, sizeCanvases, stepTimelineZoom,
         syncLineText, unlockWord, watchDpr, wireTimelineView }
