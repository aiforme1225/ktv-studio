/* 原片字幕模糊（band／region 框的拖曳編輯與 CSS 近似預覽）
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, fmtTime, toast } from '/static/common.js'
import { IC_LINES, IC_TEXTS, clampLineGap, onStyleChange, renderCountdownPresetState,
         renderIcSpacingNote, renderInfocardPresetState, syncPairedInputs } from '/static/editor-presets.js'
import { scheduleStyleSave } from '/static/editor-save.js'
import { S } from '/static/editor-state.js'
import { currentThemeValues, ensureFontOption, layeredValues, pctOf, renderDefaultHints,
         renderSingerBlocks, renderThemeCards, setColorPair } from '/static/editor-style.js'


/** 百分比整數 → 0–1 的比例；0（用內建值）回 null，讓後端走 config 的全域值。 */
function ratioOf (pct) {
  const n = Number(pct) || 0
  return n > 0 ? n / 100 : null
}


/** 「原樣保留」時整組模糊參數都沒有意義；「整格模糊」時範圍與羽化也沒有
 *  （那兩個只描述字幕帶）—— 一樣是只停用、不清空。
 *  ★region 模式用得到羽化、用不到「模糊範圍」★ 範圍講的是「底部往上幾 %」，
 *  而 region 的位置是自己畫的；羽化則是每個框共用的漸層比例。 */
function syncHardsubEnabled () {
  const mode = $('#hsMode')?.value
  if (!mode) return
  const toggle = (id, enabled) => {
    const el = $('#' + id)
    if (!el) return
    el.disabled = !enabled
    el.closest('label')?.classList.toggle('off', !enabled)
  }
  toggle('hsSigma', mode !== 'keep')
  toggle('hsBand', mode === 'band')
  toggle('hsFeather', mode === 'band' || mode === 'region')
  const isRegion = mode === 'region'
  $('#hsRegionBox')?.classList.toggle('hidden', !isRegion)
  $('#hsOverlay')?.classList.toggle('hidden', !isRegion)
  if (isRegion) renderRegions()
  // 模糊設定一改，預覽上的近似要跟著換（這正是舊版做不到的事：
  // 以前要按「套用並重壓」等 90 秒才看得到模糊有沒有調對）
  renderHardsubApprox()
}


// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 自訂模糊區域（region 模式，§4.3.5）★★（2026-09-19）                   ║
// ║                                                                          ║
// ║ 底部橫帶假設了「原片的字在底部、橫著排」。實測〈可惜沒如果〉官方 MV       ║
// ║ 把歌詞直排在畫面左側，橫帶怎麼調都碰不到，而整格模糊又會糊掉整支劇情片。 ║
// ║                                                                          ║
// ║ ★所有修改都經過 setRegions()★ 左欄的數字清單與預覽上的框讀的是同一份     ║
// ║ 資料，改完一律重繪兩邊 —— 「同一個值散在多處就是遲早漂移」本專案已經      ║
// ║ 踩過五次，這裡從一開始就只留一個出口。                                   ║
// ╚══════════════════════════════════════════════════════════════════════════╝
const HS_BASE_W = 1920                 // 座標基準，與後端 REGION_BASE_W 一致

const HS_BASE_H = 1080

const HS_MAX_REGIONS = 8               // 與後端 HARDSUB_MAX_REGIONS 一致

const HS_MIN_SIDE = 16                 // 小於這個就不算一個框（多半是手滑點了一下）

const HS_TAGS = ['①', '②', '③', '④', '⑤', '⑥', '⑦', '⑧']

// 快捷位置。bottom 與 band 模式的內建 30% 對齊，讓兩種模式的預設看起來
// 是同一件事。
// ★left/right 取 480 而不是「剛好框住字」的 320★ 實測〈可惜沒如果〉的字
//   落在 x 200–280，但羽化是從框的邊緣往內漸層的：320 寬配內建羽化 40%
//   ⇒ 漸層帶 128px，全模糊區只到 x=192，字的右半邊糊不掉。480 寬的全模糊
//   區到 x=288，整排字才真的在裡面。框裡那條虛線畫的就是這個範圍。
const HS_PRESETS = {
  left: { x: 0, y: 0, w: 480, h: HS_BASE_H },
  right: { x: HS_BASE_W - 480, y: 0, w: 480, h: HS_BASE_H },
  bottom: { x: 0, y: HS_BASE_H - 324, w: HS_BASE_W, h: 324 },
  top: { x: 0, y: 0, w: HS_BASE_W, h: 240 },
}

let hsSel = -1                         // 目前選中的框索引，-1 ＝ 沒有選


function hsList () {
  if (!Array.isArray(S.style.hardsub_regions)) S.style.hardsub_regions = []
  return S.style.hardsub_regions
}


/** 夾回畫面內，並保證寬高不為 0。
 *  ★寬高 0 不是「停用」而是拖壞了★ 後端 JobSpec 會直接拒收（gt=0），
 *  與其讓使用者按了套用才看到錯誤訊息，不如在這裡就夾住。 */
function clampRegion (r) {
  const w = Math.max(HS_MIN_SIDE, Math.min(HS_BASE_W, Math.round(r.w)))
  const h = Math.max(HS_MIN_SIDE, Math.min(HS_BASE_H, Math.round(r.h)))
  const out = {
    x: Math.max(0, Math.min(HS_BASE_W - w, Math.round(r.x))),
    y: Math.max(0, Math.min(HS_BASE_H - h, Math.round(r.y))),
    w, h,
  }
  // ★時段（2026-10-09）★ 秒、取到 0.1；沒有＝從頭／到尾。結束不晚於開始時拿掉結束
  //   （後端會拒收 end ≤ start，那會讓整份樣式存不進去）
  const t = v => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)))
    ? null : Math.max(0, Math.round(Number(v) * 10) / 10)
  const s = t(r.start), e = t(r.end)
  if (s !== null) out.start = s
  if (e !== null && (s === null || e > s) && e > 0) out.end = e
  return out
}


/** 「1:05」「65」「65.5」→ 秒；空白 → null；看不懂 → undefined（呼叫端維持原值）。 */
function parseRegionTime (text) {
  const v = String(text ?? '').trim()
  if (!v) return null
  const m = v.match(/^(\d+):(\d{1,2}(?:\.\d+)?)$/)
  if (m) return Number(m[1]) * 60 + Number(m[2])
  return /^\d+(\.\d+)?$/.test(v) ? Number(v) : undefined
}


/** 秒 → 「1:05.0」（時段欄位與框上標籤用）。 */
// 模糊框的「1:05.4」—— 這一支吃的是秒（實作在 common.fmtTime）
function fmtRegionTime (sec) {
  if (sec === null || sec === undefined) return ''
  return fmtTime(sec * 1000, { digits: 1 })
}


/** 這個框在第 t 秒有沒有生效（沒有時段＝整首）。 */
function regionActiveAt (r, t) {
  return (r.start === undefined || r.start === null || t >= r.start)
    && (r.end === undefined || r.end === null || t <= r.end)
}


/** 框的時段文字：「整首」「1:05.0–1:20.0」「1:05.0 起」「到 1:20.0」 */
function regionWindowLabel (r) {
  const s = r.start ?? null, e = r.end ?? null
  if (s === null && e === null) return '整首'
  if (s !== null && e !== null) return `${fmtRegionTime(s)}–${fmtRegionTime(e)}`
  return s !== null ? `${fmtRegionTime(s)} 起` : `到 ${fmtRegionTime(e)}`
}


/** 寫入新的框清單 —— 唯一的出口。
 *  `save:false` 給拖曳過程中用：一路存檔會把草稿與預覽打成篩子，
 *  放開滑鼠時才真正送出一次。 */
function setRegions (list, { save = true } = {}) {
  S.style.hardsub_regions = list.slice(0, HS_MAX_REGIONS).map(clampRegion)
  if (hsSel >= S.style.hardsub_regions.length) hsSel = -1
  renderRegions()
  renderHardsubApprox()       // 框動了，模糊近似要跟著動
  if (save) scheduleStyleSave()
}


function selectRegion (i) {
  hsSel = i
  renderRegions()
}


/** 左欄清單 ＋ 預覽上的框。
 *  ★兩邊分開成兩支★ 數字欄正在被輸入時只能重畫框 —— 重建清單的 DOM 會讓
 *  游標彈到欄位最後面，數字打到一半就沒辦法再改中間的位數。 */
function renderRegions () {
  renderRegionList()
  renderRegionBoxes()
}


function renderRegionList () {
  const list = hsList()
  const box = $('#hsRegionList')
  if (box) {
    box.innerHTML = list.length
      ? ''
      : '<p class="hint">還沒有任何區域 —— 在右邊的預覽畫面上拖一個框，'
        + '或按上面的快捷鈕。</p>'
    list.forEach((r, i) => {
      const row = document.createElement('div')
      row.className = 'hs-region-row' + (i === hsSel ? ' sel' : '')
      row.dataset.i = String(i)
      row.innerHTML =
        `<span class="tag">${HS_TAGS[i] || i + 1}</span>`
        + ['x', 'y', 'w', 'h'].map(k =>
          `<label>${({ x: 'X', y: 'Y', w: '寬', h: '高' })[k]}`
          + `<input type="number" data-k="${k}" value="${r[k]}"`
          + ` min="0" max="${k === 'y' || k === 'h' ? HS_BASE_H : HS_BASE_W}"`
          + ` step="2"></label>`).join('')
        + '<button type="button" class="btn" data-del>刪除</button>'
        // 時段（2026-10-09）：空白＝從頭／到尾；⏱ 把預覽目前的時間填進去
        + '<span class="hs-time">時段'
        + `<input type="text" data-t="start" value="${fmtRegionTime(r.start ?? null)}"`
        + ' placeholder="開頭" inputmode="decimal" title="開始時間（分:秒 或 秒），空白＝從頭">'
        + '<button type="button" class="btn tiny" data-now="start" title="用預覽目前的時間當開始">⏱</button>'
        + '–'
        + `<input type="text" data-t="end" value="${fmtRegionTime(r.end ?? null)}"`
        + ' placeholder="結尾" inputmode="decimal" title="結束時間（分:秒 或 秒），空白＝到結尾">'
        + '<button type="button" class="btn tiny" data-now="end" title="用預覽目前的時間當結束">⏱</button>'
        + '<button type="button" class="btn tiny" data-whole title="清掉時段，整首都模糊">整首</button>'
        + '</span>'
      box.appendChild(row)
    })
  }
}


function renderRegionBoxes () {
  const list = hsList()
  const ov = $('#hsOverlay')
  if (!ov) return
  ov.innerHTML = ''
  list.forEach((r, i) => {
    const el = document.createElement('div')
    el.className = 'hs-box' + (i === hsSel ? ' sel' : '')
    el.dataset.i = String(i)
    // ★用百分比而不是 px★ 舞台與內容都是 16:9，百分比就是 1920×1080 座標
    //   除以基準值 —— 視窗縮放、進出全螢幕都自動跟著，不必監聽 resize
    //   （自動化環境根本不派發那個事件，監聽了也測不到）。
    el.style.left = `${(r.x / HS_BASE_W) * 100}%`
    el.style.top = `${(r.y / HS_BASE_H) * 100}%`
    el.style.width = `${(r.w / HS_BASE_W) * 100}%`
    el.style.height = `${(r.h / HS_BASE_H) * 100}%`
    // ╔══════════════════════════════════════════════════════════════════╗
    // ║ ★★ 框內再畫一圈「真正全模糊的範圍」★★（2026-09-19）              ║
    // ║                                                                  ║
    // ║ 羽化是從邊緣往內漸層的，所以框的外圈其實只有部分模糊。實測這組    ║
    // ║ 數字會坑人：左側框寬 320、羽化 40% ⇒ 漸層帶 128px，從 x=192 才    ║
    // ║ 開始往內全黑；而〈可惜沒如果〉的字在 x=200–280 —— 字的右半邊只有  ║
    // ║ 三成模糊，**框明明框住了字卻糊不乾淨**。                          ║
    // ║                                                                  ║
    // ║ 使用者不可能自己算這個。所以把全模糊區用虛線畫出來：字要落在虛線  ║
    // ║ 裡面才保證糊得掉。★這是「該講就要講」★ —— 本專案反覆出現的錯     ║
    // ║ 就是後端正確地做了某件事，但前端什麼都沒說。                      ║
    // ╚══════════════════════════════════════════════════════════════════╝
    const ins = coreInset(r, hsFeatherRatio())
    const core = (ins.top || ins.bottom || ins.left || ins.right)
      ? `<u class="core" style="top:${ins.top / r.h * 100}%;`
        + `bottom:${ins.bottom / r.h * 100}%;`
        + `left:${ins.left / r.w * 100}%;`
        + `right:${ins.right / r.w * 100}%"></u>`
      : ''
    const timed = (r.start ?? null) !== null || (r.end ?? null) !== null
    const now = $('#video')?.currentTime ?? 0
    // ★不在時段內的框照樣畫出來（可以拖、可以改）★ 只是變淡，並標出時段 ——
    //   藏起來的話，使用者會以為框不見了
    if (timed && !regionActiveAt(r, now)) el.classList.add('off')
    el.innerHTML = `<span class="tag">${HS_TAGS[i] || i + 1}`
      + (timed ? ` ${regionWindowLabel(r)}` : '') + '</span>' + core
      + ['nw', 'ne', 'sw', 'se'].map(h => `<i data-h="${h}"></i>`).join('')
    ov.appendChild(el)
  })
}


// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 在預覽畫面上拖歌詞行（2026-09-19）★★                                  ║
// ║                                                                          ║
// ║ 「垂直位置／左右邊界／雙行行距」三個數字是**兩行共用**的 —— 使用者要的   ║
// ║ 「這一行再往左一點」用共用參數做不到。                                   ║
// ║                                                                          ║
// ║ 兩種拖法，各自對應明確的意圖（★同一個意圖只留一個入口★）：              ║
// ║   直接拖    改共用的三個數字 —— 只有上下有意義（左右邊界是對稱的，       ║
// ║             「往右拖」對靠左行與靠右行的語意剛好相反）                   ║
// ║   Alt＋拖   只動這一行，寫進 line_a_* ／ line_b_*（左右也可以）          ║
// ║                                                                          ║
// ║ ★模式在 pointerdown 當下決定，拖到一半放開 Alt 不會切換★ 否則手一鬆     ║
// ║ 就換成改別的參數，使用者根本不知道剛剛改到了什麼。                       ║
// ╚══════════════════════════════════════════════════════════════════════════╝
const LYRIC_BASE_W = 1920

const LYRIC_BASE_H = 1080


/** 兩行目前的幾何，全部取自面板上的值（＝使用者正在調的那一份）。 */
function lyricGeom () {
  const num = (id, d = 0) => Number($('#' + id)?.value) || d
  const mv = num('marginV')
  const mh = num('marginH')
  const gap = num('lineGap')
  const fs = num('styleFontsize', 110)
  const lowerBase = LYRIC_BASE_H - mv          // 下行的文字底部
  const upperBase = lowerBase - gap            // 上行的文字底部
  return {
    fs, mh,
    // ★位移一律「往上為正」★ 而這裡的 y 是畫面座標（往下為正），所以減。
    a: { y: upperBase - num('lineADy'), dx: num('lineADx') },
    b: { y: lowerBase - num('lineBDy'), dx: num('lineBDx') },
  }
}


/** 畫出兩條橫帶。★橫帶是「這一行的位置與字高」，不是精確的文字框★
 *  實際文字還要看對齊方式（靠左／靠右／置中），面板的說明有寫。 */
function renderLyricRows () {
  const ov = $('#lyricOverlay')
  if (!ov || ov.classList.contains('hidden')) return
  const g = lyricGeom()
  const alt = $('#lineADx')  // 欄位存在才畫（舊頁面沒有這一區）
  if (!alt) return
  ov.innerHTML = ''
  for (const [key, label] of [['a', '上行'], ['b', '下行']]) {
    const r = g[key]
    const el = document.createElement('div')
    el.className = 'lyric-row'
    el.dataset.k = key
    el.style.left = `${((g.mh + r.dx) / LYRIC_BASE_W) * 100}%`
    el.style.width = `${((LYRIC_BASE_W - g.mh * 2) / LYRIC_BASE_W) * 100}%`
    el.style.top = `${((r.y - g.fs) / LYRIC_BASE_H) * 100}%`
    el.style.height = `${(g.fs / LYRIC_BASE_H) * 100}%`
    el.innerHTML = `<span class="tag">${label}（Alt＋拖＝只動這一行）</span>`
    ov.appendChild(el)
  }
}


function wireLyricDrag () {
  const ov = $('#lyricOverlay')
  const box = $('#lyricDragBox')
  const chk = $('#lyricDragOn')
  if (!ov || !chk) return

  const sync = () => {
    const on = chk.checked
    ov.classList.toggle('hidden', !on)
    box?.classList.toggle('hidden', !on)
    // ★讓模糊框在這個模式下浮到歌詞橫帶之上★（見 app.css 的說明）
    //   兩者常常重疊，框是小目標、該它優先；框以外才輪到橫帶。
    $('#stage')?.classList.toggle('lyric-dragging', on)
    const hint = $('#lyricAlignHint')
    if (hint) {
      // 這個主題的雙行排法 —— 影響「橫帶」與實際文字的關係，要講明
      const alt = currentThemeValues()?.line_align === 'alternate'
      hint.textContent = alt ? '上行靠左、下行靠右' : '兩行都置中'
    }
    if (on) renderLyricRows()
  }
  chk.addEventListener('change', sync)

  let drag = null
  ov.addEventListener('pointerdown', e => {
    const row = e.target.closest('.lyric-row')
    if (!row || e.button !== 0) return
    const b = ov.getBoundingClientRect()
    drag = {
      k: row.dataset.k,
      solo: e.altKey,                 // ★模式在按下的當下決定★
      x0: e.clientX, y0: e.clientY,
      sx: LYRIC_BASE_W / b.width, sy: LYRIC_BASE_H / b.height,
      base: {
        marginV: Number($('#marginV').value) || 0,
        lineGap: Number($('#lineGap').value) || 0,
        dx: Number($(`#line${row.dataset.k.toUpperCase()}Dx`).value) || 0,
        dy: Number($(`#line${row.dataset.k.toUpperCase()}Dy`).value) || 0,
      },
    }
    row.classList.toggle('alt', e.altKey)
    // ★捕捉要抓橫帶、不是容器★ 容器是 pointer-events:none（見 app.css 的
    //   方框），抓不住指標；橫帶是 auto，而事件照樣冒泡到容器上的監聽器。
    try { row.setPointerCapture(e.pointerId) } catch { /* 合成事件會拋，忽略 */ }
    e.preventDefault()
  })

  ov.addEventListener('pointermove', e => {
    if (!drag) return
    const dx = Math.round((e.clientX - drag.x0) * drag.sx)
    const dy = Math.round((e.clientY - drag.y0) * drag.sy)
    const K = drag.k.toUpperCase()
    if (drag.solo) {
      // 滑鼠往下拖 ⇒ dy > 0，而位移是「往上為正」 ⇒ 值要往負的走。
      $(`#line${K}Dx`).value = String(drag.base.dx + dx)
      $(`#line${K}Dy`).value = String(drag.base.dy - dy)
    } else if (drag.k === 'b') {
      // 下行：往上拖 ⇒ 距畫面底部變遠 ⇒ margin_v 變大（兩行一起上移）
      $('#marginV').value = String(Math.max(0, drag.base.marginV - dy))
    } else {
      // 上行：往上拖 ⇒ 與下行的距離變大 ⇒ line_gap 變大（只有上行動）
      $('#lineGap').value = String(Math.max(0, drag.base.lineGap - dy))
    }
    renderLyricRows()
    onStyleChange()        // 有 debounce，拖曳中歌詞會跟著動
  })

  const end = () => {
    if (!drag) return
    drag = null
    renderLyricRows()
    onStyleChange()
  }
  ov.addEventListener('pointerup', end)
  ov.addEventListener('pointercancel', end)

  // 數字欄手動微調時，橫帶要跟著動
  for (const id of ['lineADx', 'lineADy', 'lineBDx', 'lineBDy',
                    'marginV', 'marginH', 'lineGap', 'styleFontsize']) {
    $('#' + id)?.addEventListener('input', renderLyricRows)
  }
  const reset = (keys) => {
    for (const k of keys) {
      $(`#line${k}Dx`).value = '0'
      $(`#line${k}Dy`).value = '0'
    }
    renderLyricRows()
    onStyleChange()
  }
  $('#lineResetA')?.addEventListener('click', () => reset(['A']))
  $('#lineResetB')?.addEventListener('click', () => reset(['B']))
  $('#lineResetBoth')?.addEventListener('click', () => reset(['A', 'B']))
  sync()
}


// ── 原片字幕模糊的 CSS 近似（§4.3.5）──────────────────────────────────
// 「先做到可預覽」模式的底片**不含模糊**，所以在預覽上即時近似出「哪一塊
// 會被糊、大概多糊」。★只在那個模式下顯示★ —— 底片已經烘進模糊時再疊
// 一層就變成雙重模糊，比沒有更糟。

/** 目前設定會模糊掉哪幾塊（1920×1080 基準）。四種模式收斂成同一種形狀。 */
function hardsubApproxRects () {
  const mode = S.style.hardsub || 'keep'
  if (mode === 'keep') return []
  if (mode === 'full') return [{ x: 0, y: 0, w: HS_BASE_W, h: HS_BASE_H }]
  // 有時段的框只在那段時間畫（2026-10-09）
  if (mode === 'region') {
    const now = $('#video')?.currentTime ?? 0
    return hsList().filter(r => regionActiveAt(r, now))
  }
  // band：貼著左右下三邊的橫帶（與後端 resolve_regions 同一個算法）
  // ★讀 DOM 而不是 S.style★ 後者要等存檔才更新，而 sigma 與羽化都是直接
  //   讀欄位 —— 同一個函式裡兩種來源，調 band 時就會用到上一次的值。
  const ratio = hsBandRatio()
  const h = Math.round(HS_BASE_H * ratio)
  return [{ x: 0, y: HS_BASE_H - h, w: HS_BASE_W, h }]
}


function renderHardsubApprox () {
  const box = $('#hsApprox')
  if (!box) return
  // ★底片裡沒有「目前的模糊」就即時近似★（2026-10-04 修正）原本只看「停在預覽」，
  //   先壓了成品、之後才調模糊的歌右邊完全沒有模糊（使用者回報）。見 needHardsubApprox。
  const rects = needHardsubApprox() ? hardsubApproxRects() : []
  box.innerHTML = ''
  box.classList.toggle('hidden', rects.length === 0)
  if (!rects.length) return
  // sigma 是 1080p 基準的像素量，CSS 作用在**顯示尺寸**上，要按比例縮
  const stage = $('#stage')
  const scale = (stage?.clientWidth || 854) / HS_BASE_W
  const sigma = (Number($('#hsSigma')?.value) || 24) * scale
  for (const r of rects) {
    const el = document.createElement('i')
    el.style.left = `${(r.x / HS_BASE_W) * 100}%`
    el.style.top = `${(r.y / HS_BASE_H) * 100}%`
    el.style.width = `${(r.w / HS_BASE_W) * 100}%`
    el.style.height = `${(r.h / HS_BASE_H) * 100}%`
    // ★用 backdrop-filter 而不是 filter★ 要糊的是「底下的畫面」，
    //   filter 只會糊這個空 div 自己（什麼都看不到）。
    el.style.backdropFilter = `blur(${sigma.toFixed(1)}px)`
    el.style.webkitBackdropFilter = el.style.backdropFilter
    // ★羽化也要畫出來★（2026-09-20 使用者回報「調了看不出差異」）
    //   原本這一層是硬邊，羽化只反映在框內那條虛線上 —— 而使用者看的是
    //   模糊本身。用 mask 漸層近似：與後端 feather_edges 同一套規則，
    //   貼著畫面邊緣的那幾邊 inset 是 0，那一邊就不羽化。
    const ins = coreInset(r, hsFeatherRatio())
    const pc = (v, total) => (v / total * 100).toFixed(2)
    el.style.maskImage = [
      `linear-gradient(to right, transparent 0,`
      + ` #000 ${pc(ins.left, r.w)}%,`
      + ` #000 ${(100 - Number(pc(ins.right, r.w))).toFixed(2)}%, transparent 100%)`,
      `linear-gradient(to bottom, transparent 0,`
      + ` #000 ${pc(ins.top, r.h)}%,`
      + ` #000 ${(100 - Number(pc(ins.bottom, r.h))).toFixed(2)}%, transparent 100%)`,
    ].join(', ')
    el.style.webkitMaskImage = el.style.maskImage
    el.style.maskComposite = 'intersect'
    el.style.webkitMaskComposite = 'source-in'
    box.appendChild(el)
  }
}


/** 預覽底片裡是不是**還沒有**目前這組模糊設定（是的話就用 CSS 即時近似）。
 *
 * 依 S8 記下的 `preview_hardsub`（壓制時實際烘進底片的設定）比對面板上的值：
 *   · 停在預覽的底片一律沒有模糊 → 近似
 *   · 不知道底片裡是什麼（舊工作區、或底片那次沒換上）→ 近似（寧可多畫一層）
 *   · 一樣 → 不畫（底片裡已經有了，再疊一層會變兩倍模糊）
 */
function needHardsubApprox () {
  if (S.stopAtPreview === true) return true
  const baked = S.job?.stages?.S8_render?.meta?.preview_hardsub
  if (!baked) return true
  const mode = $('#hsMode')?.value || S.style.hardsub || 'keep'
  if ((baked.mode || 'keep') !== mode) return true
  if (mode === 'keep') return false
  const near = (a, b) => Math.abs(Number(a) - Number(b)) < 0.005
  const sigma = Number($('#hsSigma')?.value) || 24
  // 框逐一比數值（不比 JSON 字串：鍵的順序、10 與 10.0 都不該算「不一樣」）
  const ra = baked.regions || [], rb = S.style.hardsub_regions || []
  const sameT = (a, b) => (a ?? null) === null ? (b ?? null) === null
    : (b ?? null) !== null && Math.abs(Number(a) - Number(b)) < 0.05
  const sameRegions = ra.length === rb.length && ra.every((r, i) =>
    ['x', 'y', 'w', 'h'].every(k => Math.abs(Number(r[k]) - Number(rb[i]?.[k])) < 0.5)
    && sameT(r.start, rb[i]?.start) && sameT(r.end, rb[i]?.end))
  return !(near(baked.band, hsBandRatio()) && near(baked.feather, hsFeatherRatio())
           && Number(baked.sigma) === sigma && sameRegions)
}


/** 目前的模糊範圍比例（面板上填 0 ＝ 用內建值）。 */
function hsBandRatio () {
  const pct = Number($('#hsBand')?.value) || 0
  return pct > 0 ? pct / 100 : (S.style.hardsub_band_ratio || 0.30)
}


/** 目前的羽化比例（面板上填 0 ＝ 用內建值）。 */
function hsFeatherRatio () {
  const pct = Number($('#hsFeather')?.value) || 0
  return pct > 0 ? pct / 100 : 0.40      // 內建值與 s8_render.HARDSUB_FEATHER_RATIO 一致
}


/** 框的四邊各要往內縮多少才是「完全模糊」的範圍（1920×1080 基準的 px）。
 *
 *  ★這是後端 s8_render.feather_edges 的前端副本，只用來畫提示★
 *  實際產出一律由後端決定；兩份規則是否一致由 test_hardsub_region.py
 *  逐項比對（做法與倒數符號的 DIM_OF／DIM_COUNTERPART 相同）。 */
function coreInset (r, ratio) {
  const snap = 4                         // 與後端 EDGE_SNAP_PX 一致
  const fv = Math.max(Math.round(r.h * ratio), 1)
  const fh = Math.max(Math.round(r.w * ratio), 1)
  return {
    top: r.y > snap ? fv : 0,
    bottom: (HS_BASE_H - (r.y + r.h)) > snap ? fv : 0,
    left: r.x > snap ? fh : 0,
    right: (HS_BASE_W - (r.x + r.w)) > snap ? fh : 0,
  }
}


/** 滑鼠座標 → 1920×1080 基準座標。 */
function hsPoint (e, ov) {
  const b = ov.getBoundingClientRect()
  return {
    x: ((e.clientX - b.left) / b.width) * HS_BASE_W,
    y: ((e.clientY - b.top) / b.height) * HS_BASE_H,
  }
}


/** 預覽上的拖曳：空白處拖＝新建、框內拖＝移動、角落拖＝縮放。 */
function wireRegionDrag () {
  const ov = $('#hsOverlay')
  if (!ov) return
  let drag = null      // { kind, i, start, orig }

  // ★右鍵刪掉那一塊★（2026-09-20 使用者要求）
  //   原本只有「選中後按 Delete」一條路 —— 而使用者的手正放在滑鼠上。
  //   ★右鍵不進拖曳流程★ 上面的 pointerdown 已經擋掉 button !== 0。
  ov.addEventListener('contextmenu', e => {
    const boxEl = e.target.closest('.hs-box')
    if (!boxEl) return                  // 空白處的右鍵讓給瀏覽器
    e.preventDefault()
    const i = Number(boxEl.dataset.i)
    const list = hsList()
    if (!(i >= 0 && i < list.length)) return
    const r = list[i]
    // ★走與 Delete 鍵同一條路徑★ `setRegions` 會順手修正選取索引、重畫
    //   框與模糊近似層、排程存檔 —— 自己 splice 會漏掉後面那幾件事。
    setRegions(list.filter((_, k) => k !== i))
    toast(`已刪除第 ${HS_TAGS[i] || i + 1} 塊（${r.w}×${r.h}）`)
  })

  ov.addEventListener('pointerdown', e => {
    if (e.button !== 0) return
    const p = hsPoint(e, ov)
    const boxEl = e.target.closest('.hs-box')
    const handle = e.target.dataset?.h
    if (boxEl) {
      const i = Number(boxEl.dataset.i)
      selectRegion(i)
      drag = { kind: handle ? `resize-${handle}` : 'move', i, start: p,
               orig: { ...hsList()[i] } }
    } else {
      // ★歌詞拖曳開著時，空白處不新建框★（2026-09-20）
      //   那時歌詞層的空白是「透下來」的 —— 使用者本來想拖歌詞卻點空了，
      //   結果多一個模糊框，比拖不動更難理解。既有的框照樣拖得動。
      if ($('#lyricDragOn')?.checked) return
      if (hsList().length >= HS_MAX_REGIONS) {
        toast(`最多 ${HS_MAX_REGIONS} 個區域，要再加請先刪掉一個`, 'err')
        return
      }
      // 新框先以起點建一個最小方塊，接下來的 move 會把它拉開。
      // ★新建走 create 而不是 resize-se★ resize 固定的是對角，往左上拖就
      //   整個卡住不動；create 是「兩點成矩形」，四個方向拖起來都一樣自然。
      const list = [...hsList(), { x: p.x, y: p.y, w: HS_MIN_SIDE, h: HS_MIN_SIDE }]
      setRegions(list, { save: false })
      hsSel = hsList().length - 1
      drag = { kind: 'create', i: hsSel, start: p, orig: { ...hsList()[hsSel] } }
      renderRegions()
    }
    // ★捕捉指標，否則拖出舞台就收不到事件★（框拖到畫面邊緣時一定會發生）。
    //   包 try：合成事件與某些觸控裝置上這支會拋 NotFoundError，
    //   失敗只是「拖出去會斷」，不該讓整個拖曳無法開始。
    try { ov.setPointerCapture(e.pointerId) } catch { /* 忽略 */ }
    e.preventDefault()
  })

  ov.addEventListener('pointermove', e => {
    if (!drag) return
    const p = hsPoint(e, ov)
    const dx = p.x - drag.start.x
    const dy = p.y - drag.start.y
    const o = drag.orig
    const list = [...hsList()]
    if (drag.kind === 'move') {
      list[drag.i] = { ...o, x: o.x + dx, y: o.y + dy }
    } else if (drag.kind === 'create') {
      // 兩點成矩形：起點固定、另一角跟著游標，四個方向都能拖
      list[drag.i] = {
        x: Math.min(drag.start.x, p.x), y: Math.min(drag.start.y, p.y),
        w: Math.abs(p.x - drag.start.x), h: Math.abs(p.y - drag.start.y),
      }
    } else {
      // 縮放：被拖的那一角跟著游標，對角固定不動。
      // kind 的格式是 resize-<ns><ew>，例如 resize-se。
      const ns = drag.kind[7]
      const ew = drag.kind[8]
      const east = ew === 'e'
      const south = ns === 's'
      const x0 = east ? o.x : Math.min(o.x + dx, o.x + o.w - HS_MIN_SIDE)
      const y0 = south ? o.y : Math.min(o.y + dy, o.y + o.h - HS_MIN_SIDE)
      const x1 = east ? Math.max(o.x + o.w + dx, o.x + HS_MIN_SIDE) : o.x + o.w
      const y1 = south ? Math.max(o.y + o.h + dy, o.y + HS_MIN_SIDE) : o.y + o.h
      list[drag.i] = { x: x0, y: y0, w: x1 - x0, h: y1 - y0 }
    }
    setRegions(list, { save: false })     // 拖曳中不存檔，放開才送
  })

  const endDrag = () => {
    if (!drag) return
    drag = null
    setRegions(hsList())                  // 這一次才真的存
  }
  ov.addEventListener('pointerup', endDrag)
  ov.addEventListener('pointercancel', endDrag)

  // 左欄清單：數字微調與刪除
  // 時段欄：打完（change）才解析 —— 打到一半的「1:」不是合法時間
  $('#hsRegionList')?.addEventListener('change', e => {
    const inp = e.target.closest('input[data-t]')
    if (!inp) return
    const i = Number(inp.closest('.hs-region-row').dataset.i)
    const v = parseRegionTime(inp.value)
    if (v === undefined) {
      toast('時間看不懂：請寫「分:秒」（例如 1:05）或秒數', 'err')
      renderRegionList()
      return
    }
    const list = [...hsList()]
    list[i] = { ...list[i], [inp.dataset.t]: v }
    setRegions(list)
  })
  $('#hsRegionList')?.addEventListener('input', e => {
    const inp = e.target.closest('input[data-k]')
    if (!inp) return
    const i = Number(inp.closest('.hs-region-row').dataset.i)
    const list = [...hsList()]
    list[i] = { ...list[i], [inp.dataset.k]: Number(inp.value) || 0 }
    // ★不要在打字途中重建清單★ 重建會把游標彈到欄位最後面，數字打到一半
    //   就沒法再改中間的位數。只更新資料與預覽上的框。
    S.style.hardsub_regions = list.map(clampRegion)
    renderRegionBoxes()
    scheduleStyleSave()
  })
  $('#hsRegionList')?.addEventListener('click', e => {
    const row = e.target.closest('.hs-region-row')
    if (!row) return
    const i = Number(row.dataset.i)
    const now = e.target.closest('[data-now]')
    if (now) {
      const list = [...hsList()]
      list[i] = { ...list[i], [now.dataset.now]: Math.round(($('#video')?.currentTime ?? 0) * 10) / 10 }
      setRegions(list)
      return
    }
    if (e.target.closest('[data-whole]')) {
      const list = [...hsList()]
      const { start, end, ...rest } = list[i]
      list[i] = rest
      setRegions(list)
      return
    }
    if (e.target.closest('[data-del]')) {
      setRegions(hsList().filter((_, k) => k !== i))
    } else if (!e.target.closest('input')) {
      selectRegion(i)
    }
  })

  // 快捷鈕與清空
  for (const btn of document.querySelectorAll('[data-hspreset]')) {
    btn.addEventListener('click', () => {
      if (hsList().length >= HS_MAX_REGIONS) {
        toast(`最多 ${HS_MAX_REGIONS} 個區域，要再加請先刪掉一個`, 'err')
        return
      }
      setRegions([...hsList(), { ...HS_PRESETS[btn.dataset.hspreset] }])
      hsSel = hsList().length - 1
      renderRegions()
    })
  }
  $('#hsClearRegions')?.addEventListener('click', () => {
    if (!hsList().length) return
    setRegions([])
  })
  // ╔══════════════════════════════════════════════════════════════════╗
  // ║ ★★ 三個數值欄位都要即時重繪「模糊近似層」★★（2026-09-20）         ║
  // ║                                                                  ║
  // ║ 使用者回報「調了模糊強度沒有差別」「調了羽化看不出差異」——       ║
  // ║ `renderHardsubApprox()` 原本只有五個觸發點（載入、切換處理方式、  ║
  // ║ 動框、視窗縮放、產生成品後），**數值欄位一個都沒綁**。            ║
  // ║                                                                  ║
  // ║ ★羽化那欄更誤導★ 它只綁了 `renderRegionBoxes` —— 框裡那條虛線會  ║
  // ║ 動、模糊卻不動，看起來像「有反應但沒效果」，比完全沒反應更難查。  ║
  // ║                                                                  ║
  // ║ 羽化同時影響兩樣東西：框內的虛線（全模糊範圍）與近似層的漸層，    ║
  // ║ 兩個都要重畫。                                                    ║
  // ╚══════════════════════════════════════════════════════════════════╝
  $('#hsFeather')?.addEventListener('input', () => {
    renderRegionBoxes()         // 框內「全模糊範圍」那條虛線
    renderHardsubApprox()       // 近似層的羽化漸層
  })
  $('#hsSigma')?.addEventListener('input', renderHardsubApprox)
  $('#hsBand')?.addEventListener('input', renderHardsubApprox)

  // 選中的框按 Delete 刪掉。★正在打字時不可以攔★ 否則使用者在數字欄按
  // Delete 想刪一個字元，整個框就不見了。
  document.addEventListener('keydown', e => {
    if (e.key !== 'Delete' && e.key !== 'Backspace') return
    if (hsSel < 0 || $('#hsMode')?.value !== 'region') return
    const t = e.target
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
    setRegions(hsList().filter((_, k) => k !== hsSel))
  })
}



/** 後端 `overlays.DIM_COUNTERPART` 的前端副本，只用來寫提示文字。
 *  ★真正的配對在後端★ 這裡只負責告訴使用者「你打的這個會變成什麼」；
 *  即時預覽的 ASS 是後端產的，畫面永遠以那邊為準。 */
const DIM_OF = {
  '●': '○', '★': '☆', '◆': '◇', '■': '□', '▲': '△', '♥': '♡',
  '⬤': '◯', '◉': '◎', '❤': '♡', '♦': '◇',
}


/** 下拉與自訂欄位互相對齊，並說明「現在畫面上實際會是什麼」。
 *
 *  ★這個提示是這一輪的重點★（2026-09-18 使用者回報）使用者在欄位裡打了
 *  一個 `★`，畫面卻還是 `●` —— 舊版長度不是 2 就整串忽略，而且**什麼都
 *  不說**。現在一是後端會自動配對，二是這裡明講解析結果。
 */
function syncSymbolPreset () {
  const box = $('#cdSymbols')
  const sel = $('#cdSymbolPreset')
  const hint = $('#cdSymbolHint')
  if (!box || !sel) return
  const raw = (box.value || '').trim()
  // 下拉停在對應的那一項；沒對到就停在「自訂」
  sel.value = [...sel.options].some(o => o.value && o.value === raw) ? raw : ''

  let lit, dim, why
  if (raw.length === 2) { [lit, dim] = raw; why = '' }
  else if (raw.length === 1 && DIM_OF[raw]) {
    lit = raw; dim = DIM_OF[raw]
    why = `（只打了一個，自動配對成 ${dim}）`
  } else if (raw.length === 1) {
    lit = '●'; dim = '○'
    why = `（<b>${raw}</b> 沒有對應的空心版，請再打一個「已熄」的符號，` +
          '或從左邊挑一組）'
  } else { lit = '●'; dim = '○'; why = '（留空＝用預設）' }

  if (hint) {
    // 第一格是全亮，最後一格只剩一顆 —— 照實際的頭尾寫，不要少一顆
    hint.innerHTML = `畫面上會是：<b>${lit} ${lit} ${lit} ${lit}</b> → ` +
                     `<b>${lit} ${dim} ${dim} ${dim}</b> ${why}`
    hint.classList.toggle('warn', raw.length === 1 && !DIM_OF[raw])
  }
}


/** 把「這個樣式／這個定位方式用不到」的欄位灰掉。
 *
 *  三條規則：
 *    · 樣式選「關閉」→ 整區都沒有意義
 *    · 樣式選「數字」→ 符號沒有意義（畫面顯示的是 4 3 2 1）
 *    · 定位選「貼著歌詞」→ 對齊點與 X／Y 沒有意義；選「固定座標」則
 *      反過來，位移與「歌詞一起出現」沒有意義
 *
 *  ★只停用、不清空★ 切回來時使用者原本填的值要還在（本專案在
 *  製作頁的 lyrics-model 與 hardsub 也是這個做法）。
 */
function syncCountdownEnabled () {
  const sel = $('#cdAnchor')
  if (!sel) return
  const style = $('#cdStyle')?.value || 'dots'
  const on = !!$('#cdShow')?.checked
  const line = sel.value === 'line'
  const toggle = (id, enabled) => {
    const el = $('#' + id)
    if (!el) return
    el.disabled = !enabled
    el.closest('label')?.classList.toggle('off', !enabled)
  }
  toggle('cdSymbols', on && style === 'dots')
  toggle('cdSymbolPreset', on && style === 'dots')
  toggle('cdColorFollow', on)
  $('#cdSymbolHint')?.classList.toggle('hidden', !(on && style === 'dots'))
  for (const id of ['cdStyle', 'cdBeats', 'countdownLead', 'cdFontsize',
                    'cdAnchor', 'cCountdown', 'hCountdown']) toggle(id, on)
  for (const id of ['cdAlign', 'cdX', 'cdY']) toggle(id, on && !line)
  for (const id of ['cdDx', 'cdDy', 'cdWithLine']) toggle(id, on && line)
}


/** 沒勾「自訂座標」時，對齊點與 X／Y 是無效設定 —— 灰掉比較不會誤會。 */
/** 這首歌的前奏長度（第一句歌詞的起點，ms）。
 *
 *  ★資訊卡的「最長顯示」該填多少，取決於這首歌的前奏★ 使用者不可能
 *  自己知道（要去時間軸頁看第一句在哪一秒）。實測〈可惜沒如果〉前奏
 *  3 分 34 秒，而內建值只有 6 秒 —— 資訊卡閃一下就沒了，之後兩分半
 *  畫面上完全沒有提示。所以給一顆按鈕直接填，不要讓人猜。
 */
function introMs () {
  return S.doc?.lines?.[0]?.start_ms || 0
}


/** 在說明文字裡補上「這首歌的前奏有多長」。 */
function syncIntroHint () {
  const el = $('#icIntroHint')
  if (!el) return
  const ms = introMs()
  // 前奏很短時資訊卡多半不會出現（扣掉倒數燈不到 2.5 秒），講出可以怎麼辦（2026-10-12）
  el.textContent = ms
    ? `這首的前奏是 ${(ms / 1000).toFixed(1)} 秒。`
      + (ms < 8000 ? '前奏這麼短，資訊卡可能不會出現 —— 勾下面的「前奏太短也照樣顯示」。' : '')
    : '（這首還沒有歌詞資料，算不出前奏長度）'
}


function syncInfocardEnabled () {
  syncIntroHint()
  const show = $('#icShow') ? $('#icShow').checked : true
  const manual = $('#icManualPos')?.checked
  const toggle = (id, enabled) => {
    const el = $('#' + id)
    if (!el) return
    el.disabled = !enabled
    el.closest('label')?.classList.toggle('off', !enabled)
  }
  // 不顯示資訊卡時，底下整組都沒有意義（含「撐滿前奏」那顆 —— 按鈕不跟著
  // 變灰的話，使用者會以為它還有作用，按下去卻什麼都不會發生）
  for (const id of ['infocardPos', 'icLineGap', 'icSpacing', 'icManualPos', 'icLeadIn',
                    'icMaxMs', 'icFillIntro', 'icFadeMs', 'icAlways',
                    'infocardFont', 'infocardFontsize',
                    'icOutline', 'icOColorOn', 'icShowCredits', 'cInfocard', 'hInfocard',
                    // 卡片文字（2026-09-22）—— 整張卡關掉時它們也不該還能打字
                    ...IC_TEXTS.map(t => t.id)]) {
    toggle(id, show)
  }
  for (const id of ['icAlign', 'icX', 'icY']) toggle(id, show && manual)
  // 三行共用的外框色（2026-10-05）：色票跟著它自己那個勾，與每行的同一套
  const ownCardO = $('#icOColorOn')?.checked
  for (const el of [$('#cInfocardO'), $('#hInfocardO')]) {
    if (el) el.disabled = !(show && ownCardO)
  }
  for (const l of IC_LINES) {
    const own = $(`#${l.id}ColorOn`)?.checked
    for (const s of ['Font', 'Fontsize', 'Dx', 'Dy', 'ColorOn',
                     'Spacing', 'Bold', 'Italic', 'Outline', 'OColorOn']) {
      toggle(`${l.id}${s}`, show)
    }
    for (const el of [$(`#c${l.color}`), $(`#h${l.color}`)]) {
      if (el) el.disabled = !(show && own)
    }
    // 外框色的色票跟著它自己那個勾
    const ownO = $(`#${l.id}OColorOn`)?.checked
    for (const el of [$(`#c${l.color}O`), $(`#h${l.color}O`)]) {
      if (el) el.disabled = !(show && ownO)
    }
  }
  syncIcOutlineColorDisplay()
}


/** 沒勾「指定外框色」的色票，顯示的是**實際會用到的顏色**（2026-10-05）。
 *  ★退法要與後端 `_infocard_events()` 一致★ 每行 → 三行共用 → 歌詞的描邊色。
 *  不跟著更新的話，改了三行共用的外框色之後，每行那個灰掉的色票還停在
 *  舊顏色 —— 使用者會以為那一行沒有跟上，跑去勾它、反而把關係切斷。 */
function syncIcOutlineColorDisplay () {
  if (!$('#icOColorOn')) return            // 這一頁沒有資訊卡區塊
  const lyricO = currentThemeValues()?.colors?.outline || '#000000'
  if (!$('#icOColorOn').checked) setColorPair('InfocardO', lyricO)
  const cardO = $('#icOColorOn').checked ? ($('#hInfocardO').value || lyricO) : lyricO
  for (const l of IC_LINES) {
    if (!$(`#${l.id}OColorOn`)?.checked) setColorPair(`${l.color}O`, cardO)
  }
}


function renderStylePanel () {
  const v = currentThemeValues()
  $('#styleFontsize').value = v.fontsize
  const ls = v.letter_spacing ?? 0
  $('#styleSpacing').value = ls; $('#oSpacing').textContent = ls
  renderDefaultHints()          // 換主題時內建值要跟著變
  $('#styleBold').checked = !!v.bold
  $('#styleItalic').checked = !!v.italic
  $('#dualLine').checked = !!S.style.dual_line
  setColorPair('Unsung', v.colors.unsung)
  setColorPair('Sung', v.colors.sung)
  setColorPair('Outline', v.colors.outline)
  setColorPair('Shadow', v.colors.shadow)
  // 沒設過「已唱的描邊／陰影」時，顯示成與未唱相同 —— 那正是它的實際行為
  //（後端看到兩者相同就不產生 \t() 動畫）
  setColorPair('OutlineSung', v.colors.outline_sung || v.colors.outline)
  setColorPair('ShadowSung', v.colors.shadow_sung || v.colors.shadow)
  // 後備值要跟 themes.py 的內建值一致（2026-09-25 由 0.60 改為 0.30）——
  // 只有舊版後端沒送這個欄位時才會用到
  const nla = Math.round((v.next_line_at ?? 0.30) * 100)
  $('#styleNextLine').value = nla; $('#oNextLine').textContent = nla
  $('#styleOutline').value = v.outline; $('#oOutline').textContent = v.outline
  $('#styleShadow').value = v.shadow; $('#oShadow').textContent = v.shadow
  $('#styleBlur').value = v.blur; $('#oBlur').textContent = v.blur
  $('#marginV').value = v.margin_v
  $('#marginH').value = v.margin_h
  $('#lineGap').value = v.line_gap
  syncPairedInputs()   // 程式填值不會派發事件，副元素要自己跟上
  // 兩行各自的微調位移（沒設過就是 0）
  if ($('#lineADx')) {
    $('#lineADx').value = v.line_a_dx ?? 0
    $('#lineADy').value = v.line_a_dy ?? 0
    $('#lineBDx').value = v.line_b_dx ?? 0
    $('#lineBDy').value = v.line_b_dy ?? 0
    renderLyricRows()
  }
  // 前奏資訊卡（整組隨主題走）。疊層順序與倒數同一條規則，見下方說明。
  if ($('#icAlign')) {
    const ic = layeredValues(S.infocardPreset)
    $('#infocardPos').value = ic.infocard_pos || 'bottom'
    $('#infocardFont').value = ic.infocard_font || ''
    $('#infocardFontsize').value = ic.infocard_fontsize || 0
    const ils = ic.infocard_letter_spacing ?? 0
    $('#icSpacing').value = ils; $('#oIcSpacing').textContent = ils
    setColorPair('Infocard', ic.infocard_color || '#FFFFFF')
    $('#icManualPos').checked = !!ic.infocard_manual_pos
    $('#icAlign').value = String(ic.infocard_align ?? 5)
    $('#icX').value = ic.infocard_x ?? 960
    $('#icY').value = ic.infocard_y ?? 540
    $('#icLineGap').value = ic.infocard_line_gap ?? 1.25
    $('#icLeadIn').value = ic.infocard_lead_in_ms ?? 0
    $('#icMaxMs').value = ic.infocard_max_ms ?? 0
    $('#icFadeMs').value = ic.infocard_fade_ms ?? 0
    $('#icAlways').checked = !!ic.infocard_always
    // 舊主題檔沒有這個欄位時，`?? true` 讓它維持「會顯示」的原本行為
    $('#icShowCredits').checked = ic.infocard_show_credits ?? true
    if ($('#icCreditsLines')) {
      $('#icCreditsLines').value = String(ic.infocard_credits_lines || 1)
    }
    $('#icOutline').value = ic.infocard_outline ?? -1
    // 三行共用的外框色（2026-10-05）。沒設過就不勾，色票顯示歌詞的描邊色
    const cardO = ic.infocard_outline_color
    $('#icOColorOn').checked = !!cardO
    setColorPair('InfocardO', cardO || currentThemeValues()?.colors?.outline || '#000000')
    for (const l of IC_LINES) {
      $(`#${l.id}Font`).value = ic[`infocard_${l.key}_font`] || ''
      $(`#${l.id}Fontsize`).value = ic[`infocard_${l.key}_fontsize`] || 0
      $(`#${l.id}Dx`).value = ic[`infocard_${l.key}_dx`] || 0
      $(`#${l.id}Dy`).value = ic[`infocard_${l.key}_dy`] || 0
      // 沒設過就不勾，色票顯示成「三行共用」那個顏色 —— 這樣勾起來的
      // 第一眼看到的是目前實際的顏色，而不是一個突兀的黑色
      const own = ic[`infocard_${l.key}_color`]
      $(`#${l.id}ColorOn`).checked = !!own
      setColorPair(l.color, own || ic.infocard_color || '#FFFFFF')
      // 2026-09-22 新增的五項
      const sp = ic[`infocard_${l.key}_spacing`] ?? 0
      $(`#${l.id}Spacing`).value = sp
      $(`#o${l.id.slice(2)}Spacing`).textContent = sp
      $(`#${l.id}Bold`).value = String(ic[`infocard_${l.key}_bold`] ?? -1)
      $(`#${l.id}Italic`).value = String(ic[`infocard_${l.key}_italic`] ?? -1)
      $(`#${l.id}Outline`).value = ic[`infocard_${l.key}_outline`] ?? -1
      const oc = ic[`infocard_${l.key}_outline_color`]
      $(`#${l.id}OColorOn`).checked = !!oc
      // 沒設過就顯示目前實際會用到的外框色（三行共用 → 歌詞的描邊色）——
      // 勾起來第一眼看到的是實際的顏色，而不是一個突兀的黑色
      //（與上面「單獨指定顏色」同一個考量）
      setColorPair(`${l.color}O`,
                   oc || cardO || currentThemeValues()?.colors?.outline || '#000000')
    }
    renderInfocardPresetState()
    syncInfocardEnabled()
    // ★載入時也要算一次★ 只掛在 onStyleChange 上的話，使用者一進來
    //   看到的是「共用字距有值、每行也有值」而沒有任何說明 ——
    //   而那正是他會去動那個滑桿、然後覺得它壞掉的時刻。
    renderIcSpacingNote()
  }
  // 進歌倒數提示燈（§8.3）
  // ★要把「使用者預設」疊上去★ `/api/themes` 回的是主題**原本**的值，
  //   而實際渲染時 get_theme() 會再套一層倒數預設 —— 不疊的話，
  //   面板顯示的跟預覽裡看到的會對不起來。
  //
  if ($('#cdAlign')) {
    const cd = layeredValues(S.countdownPreset)
    // 空＝跟著歌詞的已唱色。★色票要顯示那個實際顏色★ 顯示成黑色或上一次
    //   的值，使用者取消勾選時會看到一個突兀的顏色，還以為自己改壞了。
    const follow = !cd.countdown_color
    $('#cdColorFollow').checked = follow
    setColorPair('Countdown', cd.countdown_color || v.colors.sung)
    $('#cdFontsize').value = cd.countdown_fontsize ?? 0
    $('#cdAlign').value = String(cd.countdown_align ?? 5)
    $('#cdX').value = cd.countdown_x ?? 960
    $('#cdY').value = cd.countdown_y ?? 840
    $('#cdBeats').value = cd.countdown_beats ?? 0
    $('#cdSymbols').value = cd.countdown_symbols || ''
    syncSymbolPreset()
    $('#cdAnchor').value = cd.countdown_anchor || 'line'
    // 舊主題檔沒有這個欄位時，`?? true` 維持新的預設行為
    $('#cdWithLine').checked = cd.countdown_with_line ?? true
    $('#cdDx').value = cd.countdown_dx ?? 0
    $('#cdDy').value = cd.countdown_dy ?? 0
    renderCountdownPresetState()
  }
  $('#karaokeTag').value = S.style.karaoke_tag
  // 讀不到（舊後端）就留空，不要顯示一個不存在的 0
  if ($('#wordBridge')) $('#wordBridge').value = S.style.word_bridge_ms ?? ''
  $('#fadeIn').value = S.style.fade_in_ms
  $('#fadeOut').value = S.style.fade_out_ms
  $('#countdownLead').value = S.style.countdown_lead_ms
  if ($('#cdShow')) {
    // ★'off' 不是一種「樣式」，是「不顯示」★ 所以顯示開關與樣式下拉分開。
    //   關閉狀態下樣式下拉維持上一次選的，重新勾選時才回得去。
    const off = S.style.countdown === 'off'
    $('#cdShow').checked = !off
    if (!off) $('#cdStyle').value = S.style.countdown
  }
  if ($('#icShow')) $('#icShow').checked = S.style.infocard !== false
  if ($('#hsMode')) {
    // ★百分比欄位對應的是 0–1 的比例★ null（沒指定）一律顯示成 0＝內建值
    $('#hsMode').value = S.style.hardsub || 'keep'
    $('#hsBand').value = pctOf(S.style.hardsub_band_ratio)
    $('#hsSigma').value = S.style.hardsub_blur_sigma ?? 0
    $('#hsFeather').value = pctOf(S.style.hardsub_feather_ratio)
    syncHardsubEnabled()
  }
  // ★一定要在 cdShow／cdStyle 填完之後才 sync★ 它要依「顯示與否」決定
  //   哪些欄位無效，先 sync 的話讀到的是上一次的值，畫面會停在前一種狀態。
  syncCountdownEnabled()
  syncInfocardEnabled()
  ensureFontOption(v.font)
  $('#styleFont').value = v.font
  renderSingerBlocks(v.singers)
  renderThemeCards()
  clampLineGap()
  $('#styleSaveHint').textContent = ''
}

export { LYRIC_BASE_H, LYRIC_BASE_W, introMs, ratioOf, regionActiveAt, renderHardsubApprox,
         renderRegionBoxes, renderStylePanel, syncCountdownEnabled, syncHardsubEnabled,
         syncIcOutlineColorDisplay, syncInfocardEnabled, syncSymbolPreset, wireLyricDrag,
         wireRegionDrag }
