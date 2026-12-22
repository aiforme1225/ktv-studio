/* 倒數提示燈與資訊卡的使用者預設、滑桿＋數值框成對
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, api, toast } from '/static/common.js'
import { LYRIC_BASE_H, LYRIC_BASE_W, introMs, ratioOf, renderHardsubApprox, renderStylePanel,
         syncCountdownEnabled, syncHardsubEnabled, syncIcOutlineColorDisplay, syncInfocardEnabled,
         syncSymbolPreset, wireLyricDrag, wireRegionDrag } from '/static/editor-hardsub.js'
import { schedulePreview } from '/static/editor-preview.js'
import { scheduleAutosave, scheduleStyleSave } from '/static/editor-save.js'
import { S } from '/static/editor-state.js'
import { collectSingerOverridesFromPanel, currentThemeValues, setColorPair, wireColorField,
         wireFontImport, wireSaveTheme } from '/static/editor-style.js'


/* ── 倒數提示燈的「使用者預設」（跨主題、跨歌曲）─────────────────────── */

/** 倒數提示燈的欄位清單。★與後端 themes.COUNTDOWN_PRESET_FIELDS 必須一致★
 *  收集、清除、疊層三處都用它，少一處就會出現「調得動、卻清不掉」。 */
const CD_FIELDS = [
  'countdown_color', 'countdown_fontsize', 'countdown_align',
  'countdown_x', 'countdown_y', 'countdown_beats', 'countdown_symbols',
  'countdown_anchor', 'countdown_with_line', 'countdown_dx', 'countdown_dy',
]


/** 資訊卡的三行，順序就是由上到下 —— 欄位名與 UI 的 id 都靠它組出來。
 *  `key`  ＝ Theme 欄位名的中段（infocard_<key>_font …）
 *  `id`   ＝ 輸入框 id 的前綴（icTitleFont …）
 *  `color`＝ 色票組的名字，`setColorPair`／`wireColorField` 會組成
 *           `#c<color>`／`#h<color>`，所以首字母要大寫。 */
/** 從預覽 ASS 解析出資訊卡三行的實際座標（2026-09-22）。
 *
 * ★不要在前端重算排版★ 資訊卡的垂直位置是「卡片錨點 ＋ 行高堆疊 ＋ 每行
 *   位移」算出來的（builder 的 `_infocard_events`）。在這裡重寫一次，
 *   builder 一改就會兩邊對不上 —— 而前端本來就拿得到後端算完的 ASS，
 *   直接讀它的 `\pos` 最準，也永遠與成品一致。
 *
 * 回傳的順序就是 ASS 事件的順序，也就是 IC_LINES 的順序（歌名、歌手、詞曲）。
 */
function parseInfocardGeom (ass) {
  const out = []
  for (const line of String(ass).split('\n')) {
    if (!line.startsWith('Dialogue:') || !line.includes(',InfoCard,')) continue
    const pos = /\\pos\((-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)\)/.exec(line)
    if (!pos) continue
    const fs = /\\fs(\d+(?:\.\d+)?)/.exec(line)
    const an = /\\an(\d)/.exec(line)
    const i = line.lastIndexOf('}')
    out.push({
      x: Number(pos[1]), y: Number(pos[2]),
      fs: fs ? Number(fs[1]) : 60,
      an: an ? Number(an[1]) : 5,
      text: i >= 0 ? line.slice(i + 1) : '',
    })
  }
  return out
}


/** 畫出三個可拖曳的框。★寬度是估的★ 框只是抓取區與位置指示，
 *  不必精確到像素 —— CJK 算一個字寬、其餘算半個，與 `sweep_spans`
 *  的 latin_ratio 同一個慣例。 */
/** 提醒使用者「三行共用的字距正被某幾行自己的值蓋過」（2026-09-22）。
 *
 * ★沒有這個提示，共用滑桿看起來就是壞的★ 使用者回報「調了沒反應」——
 *   實際上他先前給每一行都設過自己的字距，而每行的值優先。這層關係
 *   在面板上完全看不出來，只能講出來。
 */
function renderIcSpacingNote () {
  const note = $('#icSpacingNote')
  if (!note) return
  const names = { title: '歌名', artist: '歌手', credits: '詞曲' }
  const over = IC_LINES
    .filter(l => Number($(`#${l.id}Spacing`)?.value) !== 0)
    .map(l => names[l.key] || l.key)
  if (!over.length) { note.classList.add('hidden'); return }
  note.innerHTML = `★<b>${over.join('、')}</b> 有自己的字距，`
    + '不受這個滑桿影響★　要讓它們跟著這裡，把那一行的字距調回 <b>0</b>。'
  note.classList.remove('hidden')
}


function renderIcRows () {
  const ov = $('#icOverlay')
  if (!ov || ov.classList.contains('hidden')) return
  const geom = S.icGeom || []
  ov.innerHTML = ''
  geom.forEach((g, i) => {
    const l = IC_LINES[i]
    if (!l) return
    const em = [...g.text].reduce((a, c) => a + (c.codePointAt(0) > 0x2000 ? 1 : 0.5), 0)
    const w = Math.max(g.fs * 1.5, em * g.fs)
    const hband = (g.an - 1) % 3          // 0=左 1=中 2=右
    const left = hband === 1 ? g.x - w / 2 : (hband === 0 ? g.x : g.x - w)
    const el = document.createElement('div')
    el.className = 'ic-row'
    el.dataset.i = String(i)
    el.style.left = `${(left / LYRIC_BASE_W) * 100}%`
    el.style.width = `${(w / LYRIC_BASE_W) * 100}%`
    el.style.top = `${((g.y - g.fs / 2) / LYRIC_BASE_H) * 100}%`
    el.style.height = `${(g.fs / LYRIC_BASE_H) * 100}%`
    el.innerHTML = `<span class="tag">${IC_ROW_LABELS[i]}</span>`
    ov.appendChild(el)
  })
}


const IC_ROW_LABELS = ['歌名', '歌手', '詞曲']


function wireIcDrag () {
  const ov = $('#icOverlay')
  const chk = $('#icDragOn')
  const box = $('#icDragBox')
  if (!ov || !chk) return

  const sync = () => {
    const on = chk.checked
    ov.classList.toggle('hidden', !on)
    box?.classList.toggle('hidden', !on)
    // 與歌詞拖曳同一個考量：這個模式下讓模糊框只留把手，兩層才不會打架
    $('#stage')?.classList.toggle('lyric-dragging', on)
    if (on) {
      renderIcRows()
      // 還是沒有座標就主動要一份最新的 ASS（例如這首歌還沒有 subtitle.ass）
      if (!S.icGeom?.length) schedulePreview()
    }
  }
  chk.addEventListener('change', sync)

  let drag = null
  ov.addEventListener('pointerdown', e => {
    const row = e.target.closest('.ic-row')
    if (!row || e.button !== 0) return
    const b = ov.getBoundingClientRect()
    const l = IC_LINES[Number(row.dataset.i)]
    if (!l) return
    drag = {
      l, row,
      x0: e.clientX, y0: e.clientY,
      left0: row.offsetLeft, top0: row.offsetTop,
      sx: LYRIC_BASE_W / b.width, sy: LYRIC_BASE_H / b.height,
      dx: Number($(`#${l.id}Dx`).value) || 0,
      dy: Number($(`#${l.id}Dy`).value) || 0,
    }
    // 容器是 pointer-events:none，要抓框本身（同 lyric-row 的說明）
    try { row.setPointerCapture(e.pointerId) } catch { /* 合成事件會拋 */ }
    e.preventDefault()
  })

  ov.addEventListener('pointermove', e => {
    if (!drag) return
    const dx = Math.round((e.clientX - drag.x0) * drag.sx)
    const dy = Math.round((e.clientY - drag.y0) * drag.sy)
    // ★垂直位移「往上為正」★ 滑鼠往下拖 ⇒ dy > 0 ⇒ 欄位值要往負的走
    $(`#${drag.l.id}Dx`).value = String(drag.dx + dx)
    $(`#${drag.l.id}Dy`).value = String(drag.dy - dy)
    // ★拖曳中直接移動框，不等 ASS★ 框的座標來自後端重生的 ASS，那條路
    //   有 debounce；只靠它的話，框會慢滑鼠半拍，拖起來像卡住。
    drag.row.style.left = `${drag.left0 + (e.clientX - drag.x0)}px`
    drag.row.style.top = `${drag.top0 + (e.clientY - drag.y0)}px`
    onStyleChange()
  })

  const end = () => {
    if (!drag) return
    drag = null
    // 放開後以後端算出來的位置為準（拖曳中那是純視覺的跟手）
    renderIcRows()
  }
  ov.addEventListener('pointerup', end)
  ov.addEventListener('pointercancel', end)
}


/** 資訊卡的四格文字 ←→ `lyrics.json` 的 `song`（2026-09-22 使用者要求）。
 *
 * ★刻意不走 theme_overrides★ 這是歌曲資料不是樣式：主題會被套到別首歌，
 *   歌名跟著跑過去只會製造災難。存檔走既有的草稿自動儲存（putLyrics），
 *   跟時間軸頁改歌詞是同一條路。
 */
const IC_TEXTS = [
  { id: 'icTextTitle', key: 'title' },
  { id: 'icTextArtist', key: 'artist' },
  { id: 'icTextLyricist', key: 'lyricist' },
  { id: 'icTextComposer', key: 'composer' },
]


function renderInfocardTexts () {
  const song = S.doc?.song || {}
  for (const t of IC_TEXTS) {
    const el = $(`#${t.id}`)
    if (el) el.value = song[t.key] || ''
  }
}


function wireInfocardTexts () {
  for (const t of IC_TEXTS) {
    const el = $(`#${t.id}`)
    if (!el) continue
    el.addEventListener('input', () => {
      if (!S.doc) return
      if (!S.doc.song) S.doc.song = {}
      S.doc.song[t.key] = el.value
      // 預覽端點吃的是 S.doc，所以改完馬上看得到；存檔走草稿自動儲存。
      schedulePreview()
      scheduleAutosave()
    })
  }
}


const IC_LINES = [
  { key: 'title', id: 'icTitle', color: 'IcTitle' },
  { key: 'artist', id: 'icArtist', color: 'IcArtist' },
  { key: 'credits', id: 'icCredits', color: 'IcCredits' },
]


/** 資訊卡的欄位清單。★與後端 themes.INFOCARD_PRESET_FIELDS 必須一致★
 *  順序也要一樣 —— test_infocard_style.py 會逐項比對兩邊。 */
const IC_FIELDS = [
  'infocard_pos', 'infocard_font', 'infocard_fontsize', 'infocard_color',
  'infocard_manual_pos', 'infocard_align', 'infocard_x', 'infocard_y',
  'infocard_line_gap', 'infocard_lead_in_ms', 'infocard_max_ms',
  'infocard_fade_ms', 'infocard_show_credits', 'infocard_outline',
  // 2026-10-05：外框色是新欄位；字距原本漏在這裡（「儲存為預設值」因此一直被擋）
  'infocard_outline_color', 'infocard_letter_spacing',
  'infocard_credits_lines', 'infocard_always',
  ...IC_LINES.flatMap(l => [
    `infocard_${l.key}_font`, `infocard_${l.key}_fontsize`,
    `infocard_${l.key}_color`, `infocard_${l.key}_dx`, `infocard_${l.key}_dy`,
    // 2026-09-22 新增的五個，順序必須與後端那份完全一樣
    `infocard_${l.key}_spacing`, `infocard_${l.key}_bold`,
    `infocard_${l.key}_italic`, `infocard_${l.key}_outline`,
    `infocard_${l.key}_outline_color`,
  ]),
]


/** 讓使用者看得出「現在這組值是主題的、還是我自己存的」。 */
function renderCountdownPresetState () {
  const el = $('#cdPresetState')
  if (!el) return
  const on = !!S.countdownPreset
  el.textContent = on ? '● 目前套用自訂預設（蓋過所有主題）' : '照主題設定'
  el.style.color = on ? 'var(--accent)' : ''
  const clear = $('#cdClearPreset')
  if (clear) clear.disabled = !on          // 沒存過就沒什麼好回復的
}


function wireCountdownPreset () {
  const save = $('#cdSavePreset')
  if (!save) return

  save.onclick = async () => {
    try {
      const body = collectCountdownFromPanel()
      if (body.countdown_symbols && body.countdown_symbols.length !== 2) {
        toast('倒數符號要剛好兩個字元（亮、暗各一），例如「★☆」', 'err'); return
      }
      const r = await api('/api/countdown-preset', { method: 'PUT', body })
      S.countdownPreset = r.preset
      renderCountdownPresetState()
      toast('已存成預設 —— 之後所有歌、所有主題都會套用', 'ok')
    } catch (e) { toast(`存不起來：${e.message}`, 'err') }
  }

  $('#cdClearPreset').onclick = async () => {
    try {
      await api('/api/countdown-preset', { method: 'DELETE' })
      S.countdownPreset = null
      // ★連「這首歌自己的倒數覆寫」一起清掉★ 面板上的值是三層疊出來的
      //（主題 → 預設 → 這首的覆寫），只刪掉中間那層的話，最上層還壓著，
      //   按下去畫面一點變化都沒有，使用者只會覺得按鈕壞了。
      //   只刪 CD_FIELDS 這七個鍵，字型／顏色等其他覆寫原封不動。
      const ov = S.style.theme_overrides
      if (ov) for (const k of CD_FIELDS) delete ov[k]
      // ★清掉之後要把面板填回「這個主題原本的值」★ 只更新狀態文字的話，
      //   畫面上還留著剛才那組數字，使用者會以為沒清掉。
      renderStylePanel()
      // 直接排預覽與存檔，不走 onStyleChange()——那支會再從面板收一次值、
      // 把剛清掉的七個鍵原樣寫回去，等於白清一場。
      schedulePreview()
      scheduleStyleSave()
      toast('已回復成主題原本的倒數設定', 'ok')
    } catch (e) { toast(`回復失敗：${e.message}`, 'err') }
  }
}


/* ── 資訊卡的「使用者預設」（機制與倒數完全相同）───────────────────── */

function renderInfocardPresetState () {
  const el = $('#icPresetState')
  if (!el) return
  const on = !!S.infocardPreset
  el.textContent = on ? '● 目前套用自訂預設（蓋過所有主題）' : '照主題設定'
  el.style.color = on ? 'var(--accent)' : ''
  const clear = $('#icClearPreset')
  if (clear) clear.disabled = !on
}


function wireInfocardPreset () {
  const save = $('#icSavePreset')
  if (!save) return

  save.onclick = async () => {
    try {
      const r = await api('/api/infocard-preset',
                          { method: 'PUT', body: collectInfocardFromPanel() })
      S.infocardPreset = r.preset
      renderInfocardPresetState()
      toast('已存成預設 —— 之後所有歌、所有主題都會套用', 'ok')
    } catch (e) { toast(`存不起來：${e.message}`, 'err') }
  }

  $('#icClearPreset').onclick = async () => {
    try {
      await api('/api/infocard-preset', { method: 'DELETE' })
      S.infocardPreset = null
      // ★連「這首歌自己的資訊卡覆寫」一起清掉★ 理由同倒數那一顆：
      //   面板上的值是三層疊出來的，只刪中間那層的話最上層還壓著，
      //   按下去畫面毫無變化，使用者只會覺得按鈕壞了。
      const ov = S.style.theme_overrides
      if (ov) for (const k of IC_FIELDS) delete ov[k]
      renderStylePanel()
      schedulePreview()
      scheduleStyleSave()
      toast('已回復成主題原本的資訊卡設定', 'ok')
    } catch (e) { toast(`回復失敗：${e.message}`, 'err') }
  }
}


function collectStyleOverridesFromPanel () {
  return {
    font: $('#styleFont').value,
    fontsize: Number($('#styleFontsize').value) || 72,
    // ★字距 0 是合法值★ 用 `|| 0` 會把「−0」與空字串一起變成 0，
    //   這裡本來就要那個結果，但負值必須留住（收緊字距）。
    letter_spacing: Math.trunc(Number($('#styleSpacing').value) || 0),
    bold: $('#styleBold').checked,
    italic: $('#styleItalic').checked,
    // 面板是百分比、主題存比例 —— 與 hardsub_band_ratio 同一套做法
    next_line_at: (Number($('#styleNextLine').value) || 30) / 100,
    outline: Number($('#styleOutline').value),
    shadow: Number($('#styleShadow').value),
    blur: Number($('#styleBlur').value),
    margin_v: Number($('#marginV').value) || 0,
    margin_h: Number($('#marginH').value) || 0,
    line_gap: Number($('#lineGap').value) || 0,
    // 兩行各自的微調位移（2026-09-19）。★A／B 是「上下兩個位置」，不是
    //   「第一句／第二句」★ 歌詞會輪流用這兩個槽位。
    line_a_dx: Number($('#lineADx')?.value) || 0,
    line_a_dy: Number($('#lineADy')?.value) || 0,
    line_b_dx: Number($('#lineBDx')?.value) || 0,
    line_b_dy: Number($('#lineBDy')?.value) || 0,
    colors: {
      unsung: $('#hUnsung').value, sung: $('#hSung').value,
      outline: $('#hOutline').value, shadow: $('#hShadow').value,
      outline_sung: $('#hOutlineSung').value,
    },
    singers: collectSingerOverridesFromPanel(),
    // 前奏資訊卡：位置、時間與每行樣式都屬於主題（§8.4）
    // ★送出的是「這首歌的覆寫」★ 會蓋過使用者的資訊卡預設，所以在這一頁
    //   怎麼調都只影響當前這首，不會回頭改到預設。
    ...collectInfocardFromPanel(),
    // 進歌倒數提示燈（§8.3）—— 與資訊卡同一條理由：外觀屬於主題。
    // ★這裡送的是「這首歌的覆寫」★ 它會蓋過使用者的倒數預設，
    //   所以在這一頁怎麼調都只影響當前這首，不會回頭改到預設。
    ...collectCountdownFromPanel(),
  }
}


/** 資訊卡的 47 個欄位（與 IC_FIELDS 同一組）。理由同 `collectCountdownFromPanel()`：
 *  「這首歌的覆寫」與「儲存為預設值」送的必須是同一組。 */
function collectInfocardFromPanel () {
  if (!$('#icAlign')) return {}        // 這一頁沒有資訊卡區塊（時間軸頁）
  const out = {
    infocard_pos: $('#infocardPos').value || 'bottom',
    infocard_font: $('#infocardFont').value || '',
    infocard_fontsize: Number($('#infocardFontsize').value) || 0,
    infocard_letter_spacing: Math.trunc(Number($('#icSpacing').value) || 0),
    infocard_color: $('#hInfocard').value || '#FFFFFF',
    infocard_manual_pos: $('#icManualPos').checked,
    infocard_align: Number($('#icAlign').value) || 5,
    infocard_x: Number($('#icX').value) || 0,
    infocard_y: Number($('#icY').value) || 0,
    infocard_line_gap: Number($('#icLineGap').value) || 1.25,
    infocard_lead_in_ms: Math.max(0, Number($('#icLeadIn').value) || 0),
    infocard_max_ms: Math.max(0, Number($('#icMaxMs').value) || 0),
    infocard_fade_ms: Math.max(0, Number($('#icFadeMs').value) || 0),
    infocard_show_credits: $('#icShowCredits').checked,
    infocard_credits_lines: Number($('#icCreditsLines')?.value) || 1,
    infocard_always: !!$('#icAlways')?.checked,
    // ★描邊的哨兵是 -1 不是 0★ 0 是合法值（＝完全不描邊），
    //   所以 `|| -1` 這種寫法會把「我就是要 0」吃掉，必須明確判斷空字串。
    infocard_outline: $('#icOutline').value === '' ? -1 : Number($('#icOutline').value),
    // 沒勾＝送空字串，後端退回歌詞的描邊色（與每行的「單獨指定外框色」同一套）
    infocard_outline_color:
      $('#icOColorOn')?.checked ? ($('#hInfocardO').value || '') : '',
  }
  for (const l of IC_LINES) {
    out[`infocard_${l.key}_font`] = $(`#${l.id}Font`).value || ''
    out[`infocard_${l.key}_fontsize`] = Number($(`#${l.id}Fontsize`).value) || 0
    // 沒勾「單獨指定顏色」＝送空字串，後端會退回三行共用的顏色
    out[`infocard_${l.key}_color`] =
      $(`#${l.id}ColorOn`).checked ? ($(`#h${l.color}`).value || '') : ''
    out[`infocard_${l.key}_dx`] = Number($(`#${l.id}Dx`).value) || 0
    out[`infocard_${l.key}_dy`] = Number($(`#${l.id}Dy`).value) || 0
    out[`infocard_${l.key}_spacing`] = Math.trunc(Number($(`#${l.id}Spacing`).value) || 0)
    // ★粗斜體的哨兵是 -1★ 0 是合法值（＝明確關掉），`|| -1` 會把它吃掉
    out[`infocard_${l.key}_bold`] = Number($(`#${l.id}Bold`).value)
    out[`infocard_${l.key}_italic`] = Number($(`#${l.id}Italic`).value)
    // ★外框粗細同理，0 ＝ 完全不描邊，不是「沒設定」★
    out[`infocard_${l.key}_outline`] =
      $(`#${l.id}Outline`).value === '' ? -1 : Number($(`#${l.id}Outline`).value)
    out[`infocard_${l.key}_outline_color`] =
      $(`#${l.id}OColorOn`).checked ? ($(`#h${l.color}O`).value || '') : ''
  }
  return out
}


/** 倒數提示燈的七個欄位。★抽成函式★ —— 「儲存為預設值」要送的是同一組，
 *  兩處各寫一份的話，日後加一個欄位就會出現「調得動、卻存不進預設」。 */
function collectCountdownFromPanel () {
  return {
    countdown_fontsize: Number($('#cdFontsize')?.value) || 0,
    countdown_align: Number($('#cdAlign')?.value) || 5,
    countdown_x: Number($('#cdX')?.value) || 0,
    countdown_y: Number($('#cdY')?.value) || 0,
    countdown_beats: Number($('#cdBeats')?.value) || 0,
    // ★不在前端補齊成兩個字★ 只打一個認得的實心符號時，後端的
    //   `resolve_symbols()` 會自動配對空心版 —— 補齊的邏輯只能有一份，
    //   兩邊各寫一次遲早對不起來（預設檔也是存使用者實際填的值）。
    countdown_symbols: ($('#cdSymbols')?.value || '').trim().slice(0, 2),
    // 空字串＝沿用歌詞的已唱色（見 themes.Theme.countdown_color）
    countdown_color: $('#cdColorFollow')?.checked
      ? '' : ($('#hCountdown')?.value || ''),
    // 貼著歌詞（傳統 KTV 做法）／固定座標（改版前的行為）
    countdown_anchor: $('#cdAnchor')?.value || 'line',
    countdown_with_line: !!$('#cdWithLine')?.checked,
    countdown_dx: Number($('#cdDx')?.value) || 0,
    countdown_dy: Number($('#cdDy')?.value) || 0,
  }
}


/** 行距小於字級是無效設定，把它夾住並說明原因。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 為什麼行距調小看不出變化 ★★（2026-09-09 使用者回報）              ║
 * ║                                                                      ║
 * ║ `line_gap` 進到 ASS 之後是「上行與下行**底部**的距離」（Alignment=2   ║
 * ║ 的 MarginV）。距離一旦小於字級，兩行在畫面上就會**疊在一起** ——      ║
 * ║ 而 libass 預設開著碰撞避讓（ASS 的 `Collisions: Normal`），會自動把   ║
 * ║ 疊到的那行往上推開。於是不管填 20 還是 90，看到的都是「剛好推開一行」 ║
 * ║ 的同一個結果。                                                        ║
 * ║                                                                      ║
 * ║ 與其讓使用者對著沒反應的欄位反覆試，不如把下限夾在字級並講清楚。      ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function clampLineGap () {
  const fontsize = Number($('#styleFontsize').value) || 110
  const el = $('#lineGap')
  const want = Number(el.value) || 0
  el.min = fontsize
  if (want < fontsize) {
    el.value = fontsize
    $('#lineGapHint').textContent =
      `行距不能小於字級（${fontsize}px），否則兩行會重疊、被自動推開，調了也看不出差別。已改為 ${fontsize}。`
  } else {
    $('#lineGapHint').textContent = `兩行底部的距離。目前字級 ${fontsize}px，行距 ${want}px → 行間空隙約 ${want - fontsize}px。`
  }
}


function onStyleChange () {
  clampLineGap()
  S.style.theme_overrides = collectStyleOverridesFromPanel()
  S.style.dual_line = $('#dualLine').checked
  S.style.karaoke_tag = $('#karaokeTag').value
  const wb = $('#wordBridge')
  // ★欄位是空的、而且本來就沒讀到值（舊後端）→ 不要動它★ 見 loadSong 的方框：
  //   這時補 0 會在下一次自動儲存時把那首歌的接縫悄悄關掉。
  //   有讀到值的頁面，清空欄位才等於 0（與淡入淡出的行為一致）。
  if (wb && (wb.value !== '' || S.style.word_bridge_ms !== undefined)) {
    // 0–1000，與 JobSpec 的 ge／le 相同。★要自己夾★ 超出範圍的值送到後端
    //   會被 pydantic 擋下，而那是在 500ms 後的自動儲存才發生 —— 使用者
    //   只會看到一則「樣式儲存失敗」，不知道是哪一格填錯。
    S.style.word_bridge_ms = Math.min(1000, Math.max(0, Math.round(Number(wb.value) || 0)))
  }
  S.style.fade_in_ms = Number($('#fadeIn').value) || 0
  S.style.fade_out_ms = Number($('#fadeOut').value) || 0
  // 上限交給後端的 JobSpec 驗（ge=0, le=5000）；這裡只擋負數與空字串
  S.style.countdown_lead_ms = Math.max(0, Number($('#countdownLead').value) || 0)
  if ($('#cdShow')) {
    S.style.countdown = $('#cdShow').checked ? $('#cdStyle').value : 'off'
  }
  if ($('#icShow')) S.style.infocard = $('#icShow').checked
  if ($('#hsMode')) {
    S.style.hardsub = $('#hsMode').value
    S.style.hardsub_band_ratio = ratioOf($('#hsBand').value)
    // sigma 是絕對值不是比例，0 一樣代表「用內建值」
    S.style.hardsub_blur_sigma = Number($('#hsSigma').value) || null
    S.style.hardsub_feather_ratio = ratioOf($('#hsFeather').value)
  }
  $('#oSpacing').textContent = $('#styleSpacing').value
  if ($('#icSpacing')) $('#oIcSpacing').textContent = $('#icSpacing').value
  // 每行各自的字距滑桿（2026-09-22）
  for (const l of IC_LINES) {
    const sl = $(`#${l.id}Spacing`)
    if (sl) $(`#o${l.id.slice(2)}Spacing`).textContent = sl.value
  }
  renderIcSpacingNote()
  $('#oNextLine').textContent = $('#styleNextLine').value
  $('#oOutline').textContent = $('#styleOutline').value
  $('#oShadow').textContent = $('#styleShadow').value
  $('#oBlur').textContent = $('#styleBlur').value
  syncPairedInputs()
  schedulePreview()
  scheduleStyleSave()
}


/* ── 滑桿 ＋ 數值框成對（2026-09-26 使用者回報）────────────────────────
 *
 * 症狀：字距、下一句時機、描邊、陰影、模糊只有滑桿 —— 想打「描邊 4.5」
 * 只能拖到大概；而字級、垂直位置、左右邊界、雙行行距只有數值框 ——
 * 想微調得一個個數字改。同一個面板裡兩種規則，沒有道理可循。
 *
 * ★不動既有的 id、事件、讀值邏輯★ 只在主元素旁邊插一個副元素，
 *   副元素改了就寫回主元素並派發 `input` —— wireStylePanelEvents() 與
 *   onStyleChange() 完全不必知道它的存在。加欄位時也不必兩邊登記。
 *
 * ★滑桿沿用數值框原本的 min/max★ 不另外定「常用範圍」：範圍不一致會
 *   出現「滑桿到底了、數字還能往上加」，那比拖得不夠細更令人困惑。
 */
const PAIRED_INPUTS = [
  // 主元素是滑桿 → 補數值框（範圍沿用滑桿自己的）
  'styleSpacing', 'styleNextLine', 'styleOutline', 'styleShadow', 'styleBlur',
  // 主元素是數值框 → 補滑桿
  'styleFontsize', 'marginV', 'marginH', 'lineGap',
]


function setupPairedInputs () {
  for (const id of PAIRED_INPUTS) {
    const main = $(`#${id}`)
    if (!main || main.dataset.paired) continue
    const isRange = main.type === "range"
    const mate = document.createElement("input")
    mate.type = isRange ? "number" : "range"
    for (const a of ["min", "max", "step"]) {
      if (main.hasAttribute(a)) mate.setAttribute(a, main.getAttribute(a))
    }
    // 數值框沒寫 step 時給 1，否則瀏覽器不讓輸入小數以外的箭頭調整
    if (!mate.hasAttribute("step")) mate.setAttribute("step", "1")
    mate.id = `${id}Mate`
    mate.setAttribute("aria-label", main.closest("label")?.querySelector("span")?.textContent?.trim() || id)
    const wrap = document.createElement("div")
    wrap.className = "pair"
    main.replaceWith(wrap)
    // 滑桿一律排在左邊、數值框在右邊 —— 九個欄位長得一樣才有一致性可言
    wrap.append(isRange ? main : mate, isRange ? mate : main)
    main.dataset.paired = "1"
    mate.addEventListener("input", () => {
      main.value = mate.value
      main.dispatchEvent(new Event("input", { bubbles: true }))
    })
    // 數值框要等離開欄位再送一次 change：打字途中的半成品值
    // （例如「-」或「1」還沒打完）不該每一鍵都去重生預覽
    mate.addEventListener("change", () => {
      main.value = mate.value
      main.dispatchEvent(new Event("change", { bubbles: true }))
    })
  }
  syncPairedInputs()
}


/** 主元素的值同步到副元素。程式填值（換主題／載入歌曲／重設）之後也要跑。 */
function syncPairedInputs () {
  for (const id of PAIRED_INPUTS) {
    const main = $(`#${id}`); const mate = $(`#${id}Mate`)
    if (!main || !mate) continue
    if (mate.value !== main.value) mate.value = main.value
    // ★範圍也要跟★ `clampLineGap()` 會依字級動態改 #lineGap 的 min ——
    //   只同步值的話，改完字級那支副滑桿還停在舊下限，拖得到一個
    //   主元素自己不接受的值（兩行會疊在一起）。
    for (const a of ['min', 'max', 'step']) {
      const v = main.getAttribute(a)
      if (v !== null && mate.getAttribute(a) !== v) mate.setAttribute(a, v)
    }
  }
}


function wireStylePanelEvents () {
  const ids = ['styleFontsize', 'styleSpacing', 'styleBold', 'styleItalic',
               'dualLine', 'styleNextLine', 'styleOutline',
    'styleShadow', 'styleBlur', 'marginV', 'marginH', 'lineGap', 'karaokeTag',
    // 字縫接起來的門檻（2026-09-23）★沒登記在這裡就不會觸發預覽與儲存★
    'wordBridge',
    // 兩行各自的微調位移（拖曳與手動輸入都要送到後端）
    'lineADx', 'lineADy', 'lineBDx', 'lineBDy',
    'fadeIn', 'fadeOut', 'styleFont',
    // 前奏資訊卡（位置、時間與每行樣式，§8.4）
    'infocardPos', 'infocardFont', 'infocardFontsize',
    'icManualPos', 'icAlign', 'icX', 'icY', 'icLineGap',
    'icLeadIn', 'icMaxMs', 'icFadeMs', 'icShowCredits', 'icOutline', 'icAlways',
    // 三行共用的外框色開關（2026-10-05）。色票本身走下面的 wireColorField
    'icOColorOn',
    // ★icSpacing 原本漏在這張表外面★（2026-09-22 使用者回報）拖滑桿
    //   完全沒反應：沒綁事件就不會觸發 onStyleChange，既不重生預覽、
    //   連旁邊那個數字都不會更新。加欄位時最容易漏的就是這一步。
    'icSpacing', 'icCreditsLines',
    ...IC_LINES.flatMap(l => [`${l.id}Font`, `${l.id}Fontsize`,
                              `${l.id}Dx`, `${l.id}Dy`, `${l.id}ColorOn`,
                              // 2026-09-22 新增：每行的字距／粗斜體／外框
                              `${l.id}Spacing`, `${l.id}Bold`, `${l.id}Italic`,
                              `${l.id}Outline`, `${l.id}OColorOn`]),
    // 進歌倒數提示燈（§8.3）—— 放這一頁是為了能即時預覽，見 editor.html
    'icShow', 'cdShow',
    // 原片字幕模糊化（屬於 S8 重壓，見 editor.html 的警告）
    'hsMode', 'hsBand', 'hsSigma', 'hsFeather',
    'cdStyle', 'countdownLead', 'cdBeats', 'cdFontsize', 'cdSymbols',
    'cdColorFollow', 'cdAnchor', 'cdWithLine', 'cdDx', 'cdDy',
    'cdAlign', 'cdX', 'cdY']
  for (const id of ids) {
    const el = $('#' + id)
    if (!el) continue          // 新欄位在舊頁面上可能不存在
    el.addEventListener('input', onStyleChange)
    el.addEventListener('change', onStyleChange)
  }
  // 這些開關會讓別的欄位變成無效設定，切換完要立刻反映在畫面上
  for (const id of ['icShow', 'icManualPos', 'icOColorOn',
                    ...IC_LINES.map(l => `${l.id}ColorOn`),
                    ...IC_LINES.map(l => `${l.id}OColorOn`)]) {
    $('#' + id)?.addEventListener('change', syncInfocardEnabled)
  }
  for (const id of ['cdShow', 'cdAnchor', 'cdStyle']) {
    $('#' + id)?.addEventListener('change', syncCountdownEnabled)
  }
  // 「撐滿前奏」：填入第一句歌詞的起點，後端會再夾到倒數開始前
  //（見 overlays.compute_infocard_window 的 min(available, max_duration_ms)）。
  $('#icFillIntro')?.addEventListener('click', () => {
    const ms = introMs()
    if (!ms) { toast('這首還沒有歌詞資料，算不出前奏長度', 'err'); return }
    $('#icMaxMs').value = String(ms)
    onStyleChange()
    toast(`已填入 ${(ms / 1000).toFixed(1)} 秒 —— 實際顯示到倒數亮起前為止`, 'ok')
  })
  $('#hsMode')?.addEventListener('change', syncHardsubEnabled)
  // 模糊強度改了，CSS 近似的 blur 半徑要跟著換
  $('#hsSigma')?.addEventListener('input', renderHardsubApprox)
  $('#hsBand')?.addEventListener('input', renderHardsubApprox)
  // ★舞台尺寸變了要重算 blur 半徑★ sigma 是 1080p 基準的像素量，CSS 作用
  //   在顯示尺寸上 —— 視窗縮放、進出全螢幕都會讓比例跑掉。
  //   用 ResizeObserver 而不是 window.resize：後者在進出全螢幕時
  //   （舞台尺寸變、視窗沒變）根本不會觸發。
  const stage = $('#stage')
  if (stage && window.ResizeObserver) {
    new ResizeObserver(() => renderHardsubApprox()).observe(stage)
  }
  // 自訂模糊區域的拖框與清單（region 模式）。★只掛一次★ 這支函式本身
  //   只在頁面初始化時跑一次，掛在這裡就不會每次重繪都疊一層監聽器。
  wireRegionDrag()
  // 歌詞行的拖曳（版面區的勾選打開才顯示）
  wireLyricDrag()
  // 匯入字型檔（字型與基本設定區）。★同樣只掛一次★
  wireFontImport()
  // 挑了一組常用符號 → 填進自訂欄位，再走一次正常的樣式變更流程
  $('#cdSymbolPreset')?.addEventListener('change', () => {
    const v = $('#cdSymbolPreset').value
    if (v) $('#cdSymbols').value = v      // 選「自訂」時不動使用者打的東西
    syncSymbolPreset()
    onStyleChange()
  })
  // 自己打字時也要即時更新「畫面上會是什麼」的提示
  $('#cdSymbols')?.addEventListener('input', syncSymbolPreset)
  // 勾「跟著歌詞的已唱色」時，色票要立刻顯示歌詞的顏色
  $('#cdColorFollow')?.addEventListener('change', () => {
    if ($('#cdColorFollow').checked) {
      setColorPair('Countdown', currentThemeValues().colors.sung)
    }
  })
  // ★動了色票就自動取消「跟著歌詞」★ 不取消的話，使用者挑了顏色卻發現
  //   畫面沒變（因為送出去的是空字串）—— 與這一輪修的符號問題同一種。
  for (const id of ['cCountdown', 'hCountdown']) {
    $('#' + id)?.addEventListener('input', () => {
      const f = $('#cdColorFollow')
      if (f?.checked) { f.checked = false; onStyleChange() }
    })
  }
  // ShadowSung 是停用狀態（ASS 沒有陰影版的 \ko，見 editor.html 的說明），
  // 不掛事件；它的值仍會跟著未唱陰影色顯示，讓面板看起來一致。
  for (const n of ['Unsung', 'Sung', 'Outline', 'Shadow', 'OutlineSung',
                   'Infocard', 'InfocardO', 'Countdown', ...IC_LINES.map(l => l.color),
                   // 每行各自的外框色（2026-09-22）—— 色票與 hex 欄位都要
                   // 掛上事件，否則改了顏色預覽不會動
                   ...IC_LINES.map(l => `${l.color}O`)]) {
    wireColorField(n)
  }
  // ★掛在 wireColorField 之後★ 它會先把 hex 欄位正規化，這裡讀到的才是乾淨的值。
  //   三行共用的外框色、歌詞的描邊色一改，每行那些灰掉的色票要跟著顯示新顏色。
  for (const n of ['InfocardO', 'Outline']) {
    $(`#c${n}`)?.addEventListener('input', syncIcOutlineColorDisplay)
    $(`#h${n}`)?.addEventListener('change', syncIcOutlineColorDisplay)
  }
  wireSaveTheme()
  wireCountdownPreset()
  wireInfocardPreset()
  $('#styleResetBtn').onclick = () => {
    S.style.theme_overrides = null
    renderStylePanel()
    schedulePreview(); scheduleStyleSave()
  }
}

export { IC_LINES, IC_TEXTS, clampLineGap, collectInfocardFromPanel,
         collectStyleOverridesFromPanel, onStyleChange, parseInfocardGeom,
         renderCountdownPresetState, renderIcRows, renderIcSpacingNote, renderInfocardPresetState,
         renderInfocardTexts, setupPairedInputs, syncPairedInputs, wireIcDrag, wireInfocardTexts,
         wireStylePanelEvents }
