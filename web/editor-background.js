/* 背景樣式、封面卡、配色與背景的即時預覽（純音訊來源）
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, api, bgCoverHint, buildBgCards, initPalettePicker, paletteHint, refreshBgThumbs } from '/static/common.js'
import { swapVideoSrc } from '/static/editor-lines.js'
import { scheduleStyleSave } from '/static/editor-save.js'
import { S } from '/static/editor-state.js'


/* ── 背景樣式與封面卡（2026-10-04）─────────────────────────────────────────
 *
 * 與製作頁第 9 區改的是同一組 spec 欄位（background／show_cover），縮圖卡由
 * common.js 的 buildBgCards 畫（兩頁一份）。存檔走既有的 /style（樣式自動儲存），
 * 後端會依 PARAM_AFFECTS_STAGE 重設 S2／S8 —— 所以要按「套用並重壓」才看得到。
 * ★有畫面的來源整區藏起來★ 那種來源一律用原片，選了也不會生效。
 */
async function initBgSection () {
  const sec = $('#bgSection')
  if (!sec) return                     // 時間軸頁沒有這一區
  if (S.job?.audio_only === false) { sec.classList.add('hidden'); return }
  let r
  try { r = await api('/api/backgrounds') } catch { return }
  sec.classList.remove('hidden')
  const box = $('#edBackground')
  buildBgCards(r.styles, { dynamic: $('#edBgDynamic'), scenery: $('#edBgScenery'), static: $('#edBgStatic') }, r.scenery)
  const chk = $('#edShowCover')
  chk.checked = S.job.spec.show_cover !== false
  const current = () => S.style.background ?? S.job.spec.background
  // 背景配色：S.style 裡有就用它（這一頁改過），否則是這首歌存的值
  const colorsNow = () => (S.style.bg_colors !== undefined ? S.style.bg_colors : S.job.spec.bg_colors) || null
  const sync = () => {
    const cur = current()
    const st = r.styles.find(x => x.id === cur)
    for (const b of $$('.bg-card', box)) b.setAttribute('aria-pressed', String(b.dataset.v === cur))
    refreshBgThumbs(box, chk.checked, r.version, colorsNow())
    $('#edBgPaletteHint').textContent = paletteHint(colorsNow())
    // 自訂圖片／影片：沒有卡片被選中，講清楚目前用的是什麼、點卡片會換掉它
    const custom = !st
    chk.disabled = custom
    $('#edBgCustomNote').textContent = custom
      ? `目前用的是自訂檔案「${String(cur).split(/[\\/]/).pop()}」（不疊封面）—— 點任一張卡就會換成內建樣式`
      : bgCoverHint(st, chk.checked)
  }
  // ★用 onclick／onchange 指派而不是 addEventListener★ 換歌時會再跑一次這支，
  //   指派只會留下最新的一個，不會一首歌疊一層監聽器
  box.onclick = e => {
    const b = e.target.closest('.bg-card')
    if (!b) return
    S.style.background = b.dataset.v
    sync()
    scheduleStyleSave()
    updateBgPreview()           // 右邊預覽馬上換（2026-10-05 使用者要求）
  }
  chk.onchange = () => {
    S.style.show_cover = chk.checked
    sync()
    scheduleStyleSave()
    updateBgPreview()
  }
  // ★配色選擇器每次都重建★ initPalettePicker 會整個重畫 #edBgPalette，換歌時不會疊監聽器
  const pal = initPalettePicker($('#edBgPalette'), r.palettes || [], colors => {
    S.style.bg_colors = colors           // null ＝ 自動（送出去也會被存成 null）
    sync()
    scheduleStyleSave()
    updateBgPreview()
  })
  pal?.set(colorsNow())
  sync()
  // 背景卡片的名單（updateBgPreview 要靠它分辨「內建樣式」與「自訂檔案」）
  S.bgStyles = new Map(r.styles.map(x => [x.id, x]))
  if (S.previewReady) updateBgPreview()
}


/* ── 背景即時預覽（純音訊來源，2026-10-05 使用者要求）──────────────────────
 *
 * 「在樣式設定頁點別的背景卡片，不必重新壓制就能在右邊預覽看到」。
 * 純音訊來源的預覽底片本來就只有背景（字幕是 JASSUB 疊上去的），所以：
 *   ① 點下去的當下：蓋上這款背景的代表畫面（#bgStill，零點幾秒）
 *   ② 幾秒後：整首的動態底片做好，<video> 換成它，靜態層收掉
 * 兩者都是後端依「這首歌的封面＋目前的封面開關與配色」做的，有快取 ——
 * 點回看過的款式是立即的。★只是預覽★ 不動 preview.mp4、不動成品。
 */

/** 面板上目前選的背景（還沒存檔的也算 —— S.style 是這一頁改過的值）。 */
function bgSelection () {
  const spec = S.job?.spec || {}
  return {
    background: S.style.background ?? spec.background,
    show_cover: (S.style.show_cover ?? spec.show_cover) !== false,
    bg_colors: (S.style.bg_colors !== undefined ? S.style.bg_colors : spec.bg_colors) || null,
  }
}


/** 比對用的鍵。★配色一律轉小寫★ 後端存的是小寫，選色器給的可能是大寫。 */
function bgKey (r) {
  if (!r) return ''
  return JSON.stringify([String(r.background ?? ''), r.show_cover !== false,
                         (r.bg_colors || []).map(c => String(c).toLowerCase())])
}


/** preview.mp4 裡是哪一組背景；不知道就回 null（＝當成不一樣，換成背景預覽）。
 *  ★舊工作區沒有這筆紀錄★ 但 S8 若是「完成」狀態，底片就是照目前存的設定壓的
 *  （改背景會把 S8 重設成待執行），所以可以拿 spec 當作底片裡的那組。 */
function bakedBackground () {
  const s8 = S.job?.stages?.S8_render
  if (s8?.meta?.preview_background) return s8.meta.preview_background
  if (s8?.status === 'done' && S.job?.spec) {
    const sp = S.job.spec
    return { background: sp.background, show_cover: sp.show_cover !== false,
             bg_colors: sp.bg_colors || null }
  }
  return null
}


function previewUrl () {
  return `/api/media/${encodeURIComponent(S.songId)}/preview.mp4?t=${Date.now()}`
}


function setBgLive (note, badge = '', kind = '') {
  const n = $('#edBgLiveNote')
  if (n) { n.textContent = note; n.className = 'hint' + (kind ? ` ${kind}` : '') }
  const b = $('#bgLiveBadge')
  if (b) { b.textContent = badge; b.classList.toggle('hidden', !badge) }
}


function hideBgStill () {
  clearTimeout(S.bgClipTimer)     // 還沒送出的短片請求也不用送了
  const img = $('#bgStill')
  if (img) {
    img.classList.add('hidden')
    img.removeAttribute('src')
  }
  // 10 秒循環短片也是過渡用的，一起收掉（先 pause 再拿掉 src，不然會繼續解碼）
  const loop = $('#bgLoop')
  if (loop) {
    loop.pause()
    loop.classList.add('hidden')
    loop.removeAttribute('src')
    loop.load()
  }
}


/** 循環短片跟著主影片播／停（只有它正顯示時才需要）。只掛一次。 */
function wireBgLoop () {
  if (S.bgLoopWired) return
  S.bgLoopWired = true
  const video = $('#video'), loop = $('#bgLoop')
  if (!video || !loop) return
  video.addEventListener('play', () => {
    if (!loop.classList.contains('hidden')) loop.play().catch(() => {})
  })
  video.addEventListener('pause', () => loop.pause())
}


async function updateBgPreview () {
  // 這一頁沒有背景區（時間軸頁）、有畫面的來源、或底片／卡片名單還沒好 → 不做
  if (!$('#bgSection') || S.job?.audio_only === false || !S.previewReady || !S.bgStyles) return
  const sel = bgSelection()
  const key = bgKey(sel)
  // 每次點擊一個編號；回應回來時編號已經不是最新的，就代表使用者改選了別張
  S.bgLiveReq = (S.bgLiveReq || 0) + 1
  const req = S.bgLiveReq
  const style = S.bgStyles.get(sel.background)
  const baked = bakedBackground()
  // ── 與底片裡的一樣，或是自訂檔案（沒有「先看看」）→ 回到 preview.mp4 ──
  if (!style || (baked && bgKey(baked) === key)) {
    hideBgStill()
    if (S.bgLiveShown) await swapVideoSrc(previewUrl())   // 換過才需要換回來
    if (req !== S.bgLiveReq) return
    S.bgLiveShown = null
    setBgLive(style ? '' : '自訂的背景圖片或影片要按「套用並重壓」才看得到')
    return
  }
  if (S.bgLiveShown === key) return                       // 已經是這一組了
  const id = encodeURIComponent(S.songId)
  // ① 先蓋上靜態畫面 —— 零點幾秒，使用者一點下去就看得到換了
  const q = new URLSearchParams({
    background: sel.background, cover: sel.show_cover ? '1' : '0',
    colors: (sel.bg_colors || []).map(c => String(c).replace('#', '')).join(','),
  })
  // ★先收掉上一款的過渡層★ 上一款的循環短片排在靜態層上面，不收的話會蓋住這一款的靜態畫面
  hideBgStill()
  const img = $('#bgStill')
  if (img) {
    img.onload = () => { if (req === S.bgLiveReq) img.classList.remove('hidden') }
    img.onerror = () => img.classList.add('hidden')
    img.src = `/api/jobs/${id}/bg-still?${q}`
  }
  setBgLive(`正在做「${style.label}」的動態預覽…（只是預覽，成品不會變）`,
            `背景預覽：${style.label}（產生動態中…）`)
  // ② 約 1 秒：10 秒的循環短片，讓背景先動起來（2026-10-05 使用者回報「載入有點久」）
  //   整首底片要 6–25 秒，時間幾乎都花在合成；短片只要 0.5–1.3 秒。
  //   ★音樂頻譜要畫目前播放位置那一段★ 所以帶上 at（其他款式後端會忽略）
  const loop = $('#bgLoop')
  if (loop) {
    wireBgLoop()
    loop.onloadeddata = () => {
      if (req !== S.bgLiveReq) return
      loop.classList.remove('hidden')
      if (img) img.classList.add('hidden')
      if (!$('#video').paused) loop.play().catch(() => {})
      setBgLive(`畫面上先用 10 秒的片段循環示意，整首做好會自動換上（只是預覽，成品不會變）`,
                `背景預覽：${style.label}（整首產生中…）`)
    }
    // ★0.25 秒內整首還沒回來才要短片★ 看過的款式整首是現成的、立刻就回來，
    //   那時再做短片是白燒 CPU（而且會比整首晚到）
    const at = Math.floor($('#video').currentTime || 0)
    S.bgClipTimer = setTimeout(() => {
      if (req === S.bgLiveReq) loop.src = `/api/jobs/${id}/bg-clip?${q}&at=${at}`
    }, 250)
  }
  // ③ 再換上整首的動態底片（跟音樂、字幕的時間才對得上）
  let r
  try {
    r = await api(`/api/jobs/${id}/bg-footage`, { method: 'POST', body: sel })
  } catch (e) {
    if (req !== S.bgLiveReq) return                       // 已經改選別張（含後端回的 409）
    // 畫面上可能是靜態圖、也可能是 10 秒短片在循環 —— 兩者都只是示意
    setBgLive(`整首的動態預覽做不出來：${e.message}（畫面上是這款背景的示意畫面）`,
              `背景預覽：${style.label}（示意）`, 'warn')
    return
  }
  if (req !== S.bgLiveReq) return
  await swapVideoSrc(r.url)
  if (req !== S.bgLiveReq) return
  S.bgLiveShown = key
  hideBgStill()
  setBgLive(`右邊預覽是「${style.label}」的實際樣子 —— 這只是預覽，成品要按「套用並重壓」才會換`,
            `背景預覽：${style.label}（還沒壓進成品）`)
}

export { hideBgStill, initBgSection, previewUrl, updateBgPreview }
