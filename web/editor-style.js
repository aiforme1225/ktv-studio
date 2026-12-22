/* 區塊 A：樣式調整（顏色、字型、主題卡、內建值提示、單首覆寫）
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, api, themeSwatch, toast } from '/static/common.js'
import { srcText, tLines } from '/static/i18n.js'
import { renderStylePanel } from '/static/editor-hardsub.js'
import { escapeHtml } from '/static/editor-lines.js'
import { IC_LINES, collectStyleOverridesFromPanel, onStyleChange } from '/static/editor-presets.js'
import { schedulePreview } from '/static/editor-preview.js'
import { scheduleStyleSave } from '/static/editor-save.js'
import { S, SINGER_LABELS } from '/static/editor-state.js'


// ── 區塊 A：樣式調整 ──────────────────────────────────────────────────
function mergeSingers (base = {}, overrides = {}) {
  const ids = new Set([...Object.keys(base), ...Object.keys(overrides)])
  const out = {}
  for (const id of ids) out[id] = { ...(base[id] || {}), ...(overrides[id] || {}) }
  return out
}


/** 目前生效的完整樣式值：主題預設值疊上（可能還沒有的）單首覆寫。 */
// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 每個可調欄位旁顯示「內建值」★★（2026-09-22 使用者要求）           ║
// ║                                                                      ║
// ║ 目的很單純：調壞了要知道原本是多少、回得去。                          ║
// ║                                                                      ║
// ║ ★不寫死在 HTML★ 那等於把同一個值抄第二份，主題一改就漂移 ——          ║
// ║ 而且**每個主題的內建值本來就不一樣**（經典 KTV 與霓虹風的字級、       ║
// ║ 配色都不同）。這裡從 `S.themeDefs[目前主題]` 取，切主題自動跟著變。   ║
// ║                                                                      ║
// ║ ★顯示「這個主題的值」而不是 dataclass 的預設★ 使用者按的是「重設為   ║
// ║ 主題預設值」，回去的就是這個數字 —— 兩邊一致才有意義。               ║
// ╚══════════════════════════════════════════════════════════════════════╝

/** 控制項 id → 主題欄位名。`pct` 的欄位存的是比例，面板顯示百分比。 */
const DEFAULT_HINTS = {
  styleFontsize: 'fontsize',
  styleSpacing: 'letter_spacing',
  styleNextLine: ['next_line_at', 'pct'],
  styleOutline: 'outline',
  styleShadow: 'shadow',
  styleBlur: 'blur',
  marginV: 'margin_v',
  marginH: 'margin_h',
  lineGap: 'line_gap',
  lineADx: 'line_a_dx', lineADy: 'line_a_dy',
  lineBDx: 'line_b_dx', lineBDy: 'line_b_dy',
  hsBand: ['hardsub_band_ratio', 'pct'],
  hsSigma: 'hardsub_blur_sigma',
  hsFeather: ['hardsub_feather_ratio', 'pct'],
  icLineGap: 'infocard_line_gap',
  icX: 'infocard_x', icY: 'infocard_y',
  icLeadIn: 'infocard_lead_in_ms',
  icMaxMs: 'infocard_max_ms',
  icFadeMs: 'infocard_fade_ms',
  infocardFontsize: 'infocard_fontsize',
  icOutline: 'infocard_outline',
  icSpacing: 'infocard_letter_spacing',
  icTitleFontsize: 'infocard_title_fontsize',
  icTitleDx: 'infocard_title_dx', icTitleDy: 'infocard_title_dy',
  icArtistFontsize: 'infocard_artist_fontsize',
  icArtistDx: 'infocard_artist_dx', icArtistDy: 'infocard_artist_dy',
  icCreditsFontsize: 'infocard_credits_fontsize',
  icCreditsDx: 'infocard_credits_dx', icCreditsDy: 'infocard_credits_dy',
  cdBeats: 'countdown_beats',
  cdFontsize: 'countdown_fontsize',
  cdDx: 'countdown_dx', cdDy: 'countdown_dy',
  cdX: 'countdown_x', cdY: 'countdown_y',
}


/** 這個主題本身的值（不疊使用者的覆寫）—— 那才是「內建」。 */
function themeBaseValues () {
  return S.themeDefs?.[S.style?.theme] ?? Object.values(S.themeDefs || {})[0] ?? {}
}


function renderDefaultHints () {
  const base = themeBaseValues()
  for (const [id, spec] of Object.entries(DEFAULT_HINTS)) {
    const el = $('#' + id)
    if (!el) continue
    const [field, kind] = Array.isArray(spec) ? spec : [spec, null]
    let v = base[field]
    if (v === undefined || v === null) continue
    if (kind === 'pct') v = Math.round(v * 100)
    // ★掛在 label 的 <span> 裡，每次覆寫同一個節點★ 直接 append 會愈疊愈多
    const span = el.closest('label')?.querySelector('span')
    if (!span) continue
    let tag = span.querySelector('.dflt')
    if (!tag) {
      tag = document.createElement('small')
      tag.className = 'dflt'
      span.appendChild(tag)
    }
    tag.textContent = `　內建 ${v}${kind === 'pct' ? '%' : ''}`
  }
}


function currentThemeValues () {
  const base = S.themeDefs[S.style.theme] ?? Object.values(S.themeDefs)[0]
  const ov = S.style.theme_overrides
  if (!ov) return base
  return {
    ...base, ...ov,
    colors: { ...base.colors, ...(ov.colors || {}) },
    singers: mergeSingers(base.singers, ov.singers),
  }
}


function normalizeHex (v) {
  v = (v || '').trim()
  if (!v.startsWith('#')) v = '#' + v
  return /^#[0-9a-fA-F]{6}$/.test(v) ? v.toLowerCase() : null
}


function setColorPair (name, hex) {
  $(`#c${name}`).value = hex
  $(`#h${name}`).value = hex.toUpperCase()
}


function wireColorField (name) {
  const c = $(`#c${name}`), h = $(`#h${name}`)
  if (!c || !h) return        // 這一頁沒有這組欄位（例如時間軸頁）就跳過
  c.addEventListener('input', () => { h.value = c.value.toUpperCase(); onStyleChange() })
  h.addEventListener('change', () => {
    const v = normalizeHex(h.value)
    if (!v) { h.value = c.value.toUpperCase(); return }
    c.value = v; h.value = v.toUpperCase(); onStyleChange()
  })
}


function ensureFontOption (font) {
  const sel = $('#styleFont')
  if (![...sel.options].some(o => o.value === font)) {
    const opt = document.createElement('option')
    opt.value = font; opt.textContent = font
    sel.appendChild(opt)
  }
}


// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 匯入字型檔 ★★（2026-09-21 使用者要求）                             ║
// ║                                                                      ║
// ║ 送的是 raw body ＋ 檔名走 query —— 專案沒有 `python-multipart`，      ║
// ║ 為了收一個檔案加一個相依不划算（見後端 `upload_font`）。              ║
// ║                                                                      ║
// ║ ★上傳完要重讀字型清單再選中★ 只把選單加一個 option 是不夠的：        ║
// ║   JASSUB 的 `availableFonts` 也得有這一支，預覽才畫得出來。           ║
// ╚══════════════════════════════════════════════════════════════════════╝
function wireFontImport () {
  const btn = $('#fontImport')
  const input = $('#fontFile')
  const hint = $('#fontImportHint')
  if (!btn || !input) return

  btn.addEventListener('click', () => input.click())
  input.addEventListener('change', async () => {
    const f = input.files?.[0]
    input.value = ''                       // 同一支檔案再選一次也要能觸發
    if (!f) return
    const old = srcText(hint)        // 中文原文（英文模式讀 textContent 會讀到英文）
    btn.disabled = true
    hint.textContent = `正在匯入 ${f.name}（${(f.size / 1024 / 1024).toFixed(1)} MB）…`
    try {
      const r = await fetch(`/api/fonts?filename=${encodeURIComponent(f.name)}`,
                            { method: 'POST', body: await f.arrayBuffer() })
      const d = await r.json().catch(() => ({}))
      if (!r.ok) throw new Error(d.detail || `匯入失敗（HTTP ${r.status}）`)
      // 重讀清單 → 重建選單 → 選中新字型（用**字型檔內部的名字**）
      S.fonts = await api('/api/fonts')
      renderFontOptions()
      const family = (d.families || [])[0]
      if (family) {
        ensureFontOption(family)
        $('#styleFont').value = family
        onStyleChange()
      }
      const bad = d.cjk?.unusable ?? 0
      hint.textContent = `✅ 已匯入「${family || d.name}」`
        + (d.replaced ? '（覆蓋了同名檔）' : '')
        + (bad ? `　⚠️ 但它有 ${bad} 個中文常用字畫不出來` : '')
      toast(bad
        ? `字型已匯入，但有 ${bad} 個中文常用字畫不出來`
        : `字型已匯入：${family || d.name}`, bad ? 'warn' : undefined)
    } catch (e) {
      hint.textContent = `❌ ${e.message}`
      toast(e.message, 'err')
    } finally {
      btn.disabled = false
      setTimeout(() => { if (hint.textContent.startsWith('✅')) hint.textContent = old }, 6000)
    }
  })
}


function renderFontOptions () {
  const sel = $('#styleFont')
  sel.innerHTML = ''
  // 可以「不選」的字型選單：資訊卡整體一個，三行各一個（§8.4）
  // ★空值＝沿用上一層★ 多數情況不必特地換字型，給一個明確的選項，
  //   比讓使用者猜預設值是什麼好。
  const optional = [
    { el: $('#infocardFont'), label: '（跟著歌詞字型）' },
    ...IC_LINES.map(l => ({ el: $(`#${l.id}Font`), label: '（跟著上面）' })),
  ].filter(o => o.el)
  for (const o of optional) {
    o.el.innerHTML = ''
    const keep = document.createElement('option')
    keep.value = ''
    keep.textContent = o.label
    o.el.appendChild(keep)
  }
  // ★依風格分組★（2026-09-25 使用者要求「風格一樣的排在一起」）
  //   分組、組內先後都由後端決定（main.py 的 FONT_GROUPS），這裡只照順序畫 ——
  //   families 已經排好了，組別清單也是後端給的，前端不另存一份。
  const entries = Object.entries(S.fonts?.families ?? {})
  const groups = S.fonts?.font_groups ?? []
  const known = new Set(groups.map(g => g.id))
  const labelOf = (info) => {
    const weights = info.files.length
    // ★缺字直接標在選單上★ 讓使用者「挑的當下」就看得到，
    //   而不是選完、套用、壓完片才發現歌詞有洞。
    const bad = info.cjk?.unusable ?? 0
    // 有幾個字重就標出來——只有一個字重的字型，粗體開關對它是無效的
    return info.label + (weights > 1 ? `（${weights} 種字重）` : '（單一字重）')
      + (bad ? `　⚠ ${bad} 個常用字畫不出來` : '')
  }
  const optionOf = ([family, info]) => {
    const opt = document.createElement('option')
    opt.value = family
    opt.textContent = labelOf(info)
    return opt
  }
  for (const target of [sel, ...optional.map(o => o.el)]) {
    for (const g of groups) {
      const members = entries.filter(([, info]) => info.group === g.id)
      if (!members.length) continue           // 沒有字型的組不畫標題
      const og = document.createElement('optgroup')
      og.label = g.label
      for (const e of members) og.appendChild(optionOf(e))
      target.appendChild(og)
    }
    // ★對不上任何組的照原順序接在最後★（舊版後端沒送 font_groups 時就是
    //   全部都在這裡）—— 分組是為了好找，不能讓任何一個字型因此消失。
    for (const e of entries) {
      if (!known.has(e[1].group)) target.appendChild(optionOf(e))
    }
  }
}


/** 把某個 family 的**所有字重檔**餵進 libass。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 沒有這一步，「粗體」開關就是裝飾品 ★★（2026-09-09 使用者回報）     ║
 * ║                                                                      ║
 * ║ `availableFonts` 一個 family 只能對一支檔案（見 main.py 的說明），     ║
 * ║ 所以按需載入永遠只會拿到其中一個字重。libass 手上只有 Bold 時，       ║
 * ║ ASS 寫 Bold=0 它也只能用粗的畫，看起來就是「勾了沒反應」。            ║
 * ║                                                                      ║
 * ║ ★仍然不用建構式的 `fonts` 陣列★ 那會把**全部**字型無條件載入，       ║
 * ║   而 CJK 字型每支 16–25 MB（handoff.md 記過 addFont 會卡住）。       ║
 * ║   這裡只補「使用者當下選用的那個 family」的字重，最多兩三支。         ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
/** 把目前選用字型的「中文可用性」顯示出來（2026-09-22）。
 *
 * ★沒問題時整列收起來★ 常態是沒問題，留一列「✅ 沒有缺字」只會變成
 *   永遠都在的雜訊，反而讓真正有問題的那次不顯眼。
 */
function renderFontWarning (family) {
  const box = $('#fontWarn')
  if (!box) return
  const cjk = S.fonts?.families?.[family]?.cjk
  if (!cjk || !cjk.unusable) { box.classList.add('hidden'); return }
  const chars = (cjk.missing + cjk.blank).slice(0, 24)
  // 兩種成因的處置一樣（換字型），但寫出來才看得懂為什麼「字型有這個字
  // 卻印不出來」—— 否則使用者會以為是程式的問題。
  const why = cjk.blank
    ? '（其中有些字型檔裡有編號、卻沒有筆畫資料，成品裡會直接留白）'
    : ''
  box.innerHTML = `⚠️ 這支字型有 <b>${cjk.unusable}</b> 個中文常用字畫不出來`
    + `（取樣 ${cjk.sampled} 個字）${why}：`
    + `<br><span class="chars">${chars}</span>`
    + (cjk.unusable > chars.length ? ' …' : '')
    + '<br>歌詞若用到這些字會變成<b>空白</b>。做日文歌或歌詞剛好沒有這些字時不受影響。'
  box.classList.remove('hidden')
}


function loadFontWeights (family) {
  renderFontWarning(family)
  const info = S.fonts?.families?.[family]
  if (!info || !S.jassub) return
  // JASSUB 自己會依 ASS 的 Fontname 從 availableFonts 抓一支（就是這個
  // family 的代表字重），那支不必再餵一次——CJK 字型一支 16–25 MB，
  // 重複載入等於白白多解析一次。
  // ╔══════════════════════════════════════════════════════════════════╗
  // ║ ★★ 要查「建立當下的快照」，不可以查最新的 S.fonts ★★（2026-09-22）║
  // ║                                                    使用者回報      ║
  // ║ 症狀：匯入字型檔、在選單選用它，**預覽畫面完全看不出差別**。       ║
  // ║                                                                  ║
  // ║ 根因是這支字型被兩邊同時放掉了：                                  ║
  // ║   · JASSUB 的 availableFonts 是**建立當下的快照**，匯入的字型不在 ║
  // ║     裡面，所以它不會自己去載；                                    ║
  // ║   · 而這一行若查「最新的」S.fonts（匯入後已重讀過），`onDemand`   ║
  // ║     就正好等於那支新字型的 URL，於是被下面的 continue 跳過 ——     ║
  // ║     addFont 也沒發生。                                            ║
  // ║                                                                  ║
  // ║ 於是 libass 手上根本沒有這支字型，退回 `fallbackFont`（思源黑體）。║
  // ║ ★畫面照樣有字、console 也不會有任何錯誤★ —— 只是字型沒換，       ║
  // ║   這正是最難察覺的一種失敗：看起來像「這個功能沒做」。            ║
  // ║                                                                  ║
  // ║ 改查快照之後：內建字型仍在快照裡 → 照舊跳過，不重複載入           ║
  // ║ 16–25 MB；匯入的新字型不在快照裡 → onDemand 是 undefined →        ║
  // ║ 走下面的 addFont。單一字重的字型（urls 只有一支）正是受害者。      ║
  // ╚══════════════════════════════════════════════════════════════════╝
  const onDemand = S.jassubFonts?.[family.toLowerCase()]
  for (const url of info.urls) {
    if (url === onDemand || S.loadedFontUrls.has(url)) continue
    S.loadedFontUrls.add(url)
    try { S.jassub.addFont(url) } catch (e) { console.warn('字型載入失敗', url, e) }
  }
}


function renderThemeCards () {
  const box = $('#styleThemes')
  box.innerHTML = ''
  for (const t of Object.values(S.themeDefs)) {
    const b = document.createElement('button')
    b.type = 'button'
    b.setAttribute('aria-pressed', String(t.id === S.style.theme))
    // ★與製作頁共用同一套色票★ 兩頁各畫各的，同一個主題會長得不一樣
    b.innerHTML = `<span class="swatch" style="${themeSwatch(t)}">${escapeHtml(t.display_name)}</span>`
    b.onclick = () => {
      S.style.theme = t.id
      S.style.theme_overrides = null
      renderStylePanel()
      schedulePreview(); scheduleStyleSave()
    }
    // 自訂主題才給改名與刪除鈕（內建的後端也會擋）
    if (t.custom) {
      // ✎ 改名（2026-10-12 使用者要求）：只改名稱、樣式不動，用這個主題的歌不受影響
      const r = document.createElement('span')
      r.className = 'theme-ren'
      r.textContent = '✎'
      r.title = '重新命名這個自訂主題（只改名稱，樣式不變）'
      r.onclick = ev => { ev.stopPropagation(); openThemeDlg?.('rename', t) }
      b.appendChild(r)
      const x = document.createElement('span')
      x.className = 'theme-del'
      x.textContent = '✕'
      x.title = '刪除這個自訂主題'
      x.onclick = ev => { ev.stopPropagation(); deleteCustomTheme(t) }
      b.appendChild(x)
    }
    box.appendChild(b)
  }
  // ★主題卡片一重畫就同步按鈕狀態★ 切換主題會走到這裡（卡片的 onclick
  //   呼叫 renderStylePanel），所以「更新目前主題」的可按狀態不會落後。
  refreshThemeButtons()
}


// 刪掉正在用的自訂主題時退到哪 —— ★一律問後端，不要寫死★
// 退路必須與 `get_theme()` 一致（見 themes.DEFAULT_THEME）；顯示名也會改，
// 所以名字同樣現查，不寫進文案裡。
const fallbackTheme = () => S.defaultTheme ?? 'classic_ktv'

const fallbackName = () => S.themeDefs?.[fallbackTheme()]?.display_name ?? '預設主題'


async function deleteCustomTheme (t) {
  // ★先查有誰在用★ 刪掉之後那些歌會被退回預設主題，下次重壓就換了個樣子 ——
  //   確認框原本只講「已經壓好的影片不受影響」，沒講**還沒壓的**有幾首會跟著變。
  //   查詢失敗不擋刪除：那只是訊息少一句，不該讓使用者連刪都刪不掉。
  let usage = ''
  try {
    const u = await api(`/api/themes/${encodeURIComponent(t.id)}/usage`)
    if (u.count > 0) {
      const names = u.songs.slice(0, 3)
        .map(s => `　· ${s.artist ? s.artist + ' - ' : ''}${s.title}`).join('\n')
      const more = u.count > 3 ? `\n　…另外還有 ${u.count - 3} 首` : ''
      usage = `\n\n目前有 ${u.count} 首歌正在使用它：\n${names}${more}`
        + `\n刪除後這些歌會退回「${fallbackName()}」，下次重壓時樣式就會不一樣。`
    }
  } catch { /* 查不到就算了，下面照樣問 */ }

  // 原生對話框 DOM 翻不到，逐行翻（web/i18n.js；中文模式原樣）
  if (!confirm(tLines(`確定要刪除自訂主題「${t.display_name}」？${usage}`
               + '\n\n（已經壓好的影片不受影響）'))) return
  try {
    await api(`/api/themes/${encodeURIComponent(t.id)}`, { method: 'DELETE' })
    // 正在用這個主題的話，退回預設主題，否則 spec.theme 會指向不存在的主題
    if (S.style.theme === t.id) {
      S.style.theme = fallbackTheme()
      S.style.theme_overrides = null
      scheduleStyleSave()
    }
    await reloadThemes()
    toast(`已刪除主題「${t.display_name}」`, 'ok')
  } catch (e) { toast(`刪除失敗：${e.message}`, 'err') }
}


async function reloadThemes () {
  const resp = await api('/api/themes')
  S.themeDefs = Object.fromEntries(resp.themes.map(t => [t.id, t]))
  S.defaultTheme = resp.default
  renderStylePanel()
  schedulePreview()
}


/** 「更新目前主題」按鈕只有在選了自訂主題時才能按。
 *
 * ★內建主題不可覆寫★ 與刪除主題的規則一致 —— 後端也擋（見 save_theme），
 *   這裡停用按鈕只是讓使用者不必按了才知道。
 */
function refreshThemeButtons () {
  const btn = $('#styleUpdateBtn')
  if (!btn) return
  const cur = S.themeDefs?.[S.style.theme]
  const editable = Boolean(cur?.custom)
  btn.disabled = !editable
  btn.title = editable
    ? `把目前的樣式與名稱存回「${cur.display_name}」`
    : '內建主題不能覆寫 —— 請用「另存為自訂主題」'
}


/** 主題卡片上的 ✎ 要開同一個對話框（改名模式），由 wireSaveTheme 設定。 */
let openThemeDlg = null


/** 把目前整組樣式存成具名主題（§7.3 區塊 A）。
 *
 * 三種模式共用同一個對話框：
 *   create —— 另存成新主題，後端產生 id
 *   update —— 帶著 id 存回同一個主題（連名稱與目前的樣式一起覆寫）
 *   rename —— 主題卡片上的 ✎：★只改名稱★（PATCH /api/themes/{id}，2026-10-12）。
 *             原本說「只改名字也走 update」，但 update 會把樣式設定頁目前的覆寫一起
 *             寫回主題 —— 想改個名字卻順手把正在試的樣式存進去了。改名的對象是
 *             卡片上的那個主題，不一定是目前選的這個。
 */
function wireSaveTheme () {
  const dlg = $('#saveThemeDlg')
  let mode = 'create'
  let target = null           // rename：要改名的那個主題

  const open = (next, theme = null) => {
    mode = next
    target = theme
    const cur = S.themeDefs?.[S.style.theme]
    const isUpdate = mode === 'update'
    const isRename = mode === 'rename'
    $('#saveThemeTitle').textContent = isRename ? '重新命名主題' : isUpdate ? '更新目前主題' : '另存為自訂主題'
    $('#saveThemeDesc').innerHTML = isRename
      ? `只改<b>「${escapeHtml(theme?.display_name ?? '')}」</b>的名稱，樣式一個都不動。`
        + '<br>用這個主題的歌不受影響。'
      : isUpdate
        ? `把目前的樣式與名稱存回<b>「${escapeHtml(cur?.display_name ?? '')}」</b>。`
          + '<br>用這個主題的歌都會跟著變（已壓好的成品不受影響）。'
        : '把目前的整組樣式存成主題，之後可以重複使用。'
    // 更新、改名時預填目前名稱 —— 更新時使用者多半只想改樣式不想改名
    $('#newThemeName').value = isRename ? (theme?.display_name ?? '')
      : isUpdate ? (cur?.display_name ?? '') : ''
    $('#saveThemeConfirm').textContent = isRename ? '改名' : isUpdate ? '更新' : '儲存'
    $('#saveThemeErr').classList.add('hidden')
    dlg.showModal()
    $('#newThemeName').focus()
    $('#newThemeName').select()
  }

  openThemeDlg = open
  $('#styleSaveAsBtn').onclick = () => open('create')
  $('#styleUpdateBtn').onclick = () => {
    if ($('#styleUpdateBtn').disabled) return
    open('update')
  }
  // ★初始狀態也要算★ 還沒選歌時 themeDefs 是空的，不先跑一次的話按鈕會停在
  //   HTML 的預設（可按）—— 按下去只會開出一個沒有主題可更新的對話框。
  refreshThemeButtons()
  $('#saveThemeCancel').onclick = () => dlg.close()
  // 名稱欄按 Enter 就送出（改名常常只是打幾個字，不必再去點按鈕）
  $('#newThemeName').onkeydown = ev => {
    if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); $('#saveThemeConfirm').click() }
  }

  $('#saveThemeConfirm').onclick = async () => {
    const name = $('#newThemeName').value.trim()
    const err = $('#saveThemeErr')
    if (!name) {
      err.textContent = '請輸入主題名稱'
      err.classList.remove('hidden')
      return
    }
    const isUpdate = mode === 'update'
    if (mode === 'rename') {
      if (name === target.display_name) { dlg.close(); return }     // 沒改就不送
      try {
        await api(`/api/themes/${encodeURIComponent(target.id)}`,
          { method: 'PATCH', body: { display_name: name } })
        dlg.close()
        await reloadThemes()
        toast(`已改名為「${name}」`, 'ok')
      } catch (e) {
        err.textContent = e.message
        err.classList.remove('hidden')
      }
      return
    }
    try {
      const r = await api('/api/themes', {
        method: 'POST',
        body: {
          display_name: name,
          // ★更新時底主題要用它自己★ 用 S.style.theme 當底再存回同一個 id，
          //   等於「以目前呈現的樣子覆寫自己」，這正是使用者要的。
          base_theme: S.style.theme,
          // 目前面板上的所有覆寫值；沒動過任何欄位時就是純粹複製底主題
          overrides: S.style.theme_overrides ?? collectStyleOverridesFromPanel(),
          // 有 id＝更新，沒有＝新建（後端據此決定，見 save_theme）
          ...(isUpdate ? { id: S.style.theme } : {}),
        },
      })
      dlg.close()
      // 存完切到該主題並清掉覆寫 —— 那些值已經烘進主題本身了。
      // 更新模式下 r.id 與原本相同，這行等於維持現狀。
      S.style.theme = r.id
      S.style.theme_overrides = null
      await reloadThemes()
      scheduleStyleSave()
      toast(isUpdate ? `已更新主題「${name}」` : `已儲存主題「${name}」`, 'ok')
    } catch (e) {
      err.textContent = e.message
      err.classList.remove('hidden')
    }
  }
}


function renderSingerBlocks (singers) {
  const box = $('#singerStyles')
  if (!box.dataset.built) {
    box.innerHTML = Object.entries(SINGER_LABELS).map(([id, label]) => `
      <div class="singer-block" data-id="${id}">
        <b>${label}</b>
        <div class="color-grid">
          <label class="cfield"><span>已唱字色</span>
            <span class="cpick"><input type="color" data-role="sung"><input type="text" data-role="sung-hex" maxlength="7"></span></label>
          <label class="cfield"><span>描邊色</span>
            <span class="cpick"><input type="color" data-role="outline"><input type="text" data-role="outline-hex" maxlength="7"></span></label>
          <!-- ★粗細與顏色擺在一起調★（2026-09-18 使用者要求）換成深色描邊
               時往往也要加粗才壓得住底圖，只給顏色會調不出想要的效果。
               0 ＝ 沿用上面「描邊粗細」那個主題層級的值。 -->
          <label class="cfield"><span>描邊粗細（0＝跟著主題）</span>
            <input type="number" data-role="outline-w" min="0" max="20" step="0.5"></label>
        </div>
      </div>`).join('')
    box.dataset.built = '1'
    box.addEventListener('input', onSingerColorInput)
    box.addEventListener('change', onSingerColorInput)
  }
  for (const id of Object.keys(SINGER_LABELS)) {
    const blk = box.querySelector(`.singer-block[data-id="${id}"]`)
    const cs = singers[id] || {}
    const sung = cs.sung || '#ffffff', outline = cs.outline || '#000000'
    blk.querySelector('[data-role="sung"]').value = sung
    blk.querySelector('[data-role="sung-hex"]').value = sung.toUpperCase()
    blk.querySelector('[data-role="outline"]').value = outline
    blk.querySelector('[data-role="outline-hex"]').value = outline.toUpperCase()
    blk.querySelector('[data-role="outline-w"]').value = cs.outline_width || 0
  }
}


function onSingerColorInput (e) {
  const t = e.target
  const role = t.dataset.role
  if (!role) return
  const blk = t.closest('.singer-block')
  // ★描邊粗細不是色票，沒有對應的 -hex 欄位★ 不先擋掉的話，下面那行
  //   會對 null 取 .value 而整支事件處理器爆掉 —— 連帶讓同一個區塊裡的
  //   顏色也跟著失效。
  if (role === 'outline-w') { onStyleChange(); return }
  if (role.endsWith('-hex')) {
    const base = role.replace('-hex', '')
    const v = normalizeHex(t.value)
    if (!v) return
    blk.querySelector(`[data-role="${base}"]`).value = v
  } else {
    blk.querySelector(`[data-role="${role}-hex"]`).value = t.value.toUpperCase()
  }
  onStyleChange()
}


function collectSingerOverridesFromPanel () {
  const out = {}
  $$('#singerStyles .singer-block').forEach(blk => {
    out[blk.dataset.id] = {
      sung: blk.querySelector('[data-role="sung"]').value,
      outline: blk.querySelector('[data-role="outline"]').value,
      // 0 送 null —— 後端的哨兵是 None／0，兩者都代表「沿用主題」，
      // 但 null 在 job.json 裡一眼看得出是「沒設」而不是「設成 0」
      outline_width: Number(blk.querySelector('[data-role="outline-w"]').value) || null,
    }
  })
  return out
}


/** 把面板要顯示的值照後端的順序疊出來：主題 →（使用者預設）→ 這首的覆寫。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 順序必須跟 themes.get_theme() 一模一樣 ★★（2026-09-18）           ║
 * ║                                                                      ║
 * ║ 不能拿 `currentThemeValues()` 再疊預設 —— 它已經把 `theme_overrides`  ║
 * ║ 併進去了，那樣等於把「預設」疊到「這首的覆寫」**上面**，順序剛好顛倒。║
 * ║ 症狀：存過預設之後，單獨替某首歌調的值一重新整理就被打回預設，但      ║
 * ║ 預覽影片裡渲染出來的又還是那首歌自己的值 —— 面板與畫面各說各話。     ║
 * ║                                                                      ║
 * ║ 呼叫端只讀自己那一組欄位，所以其他欄位一起帶進來無妨。               ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function layeredValues (preset) {
  const base = S.themeDefs[S.style.theme] ?? Object.values(S.themeDefs)[0] ?? {}
  return { ...base, ...(preset || {}), ...(S.style.theme_overrides || {}) }
}


/** 0–1 的比例 → 百分比整數；null／undefined（沒指定）一律回 0＝用內建值。 */
function pctOf (ratio) {
  return ratio == null ? 0 : Math.round(ratio * 100)
}

export { collectSingerOverridesFromPanel, currentThemeValues, ensureFontOption, layeredValues,
         loadFontWeights, pctOf, renderDefaultHints, renderFontOptions, renderSingerBlocks,
         renderThemeCards, setColorPair, wireColorField, wireFontImport, wireSaveTheme }
