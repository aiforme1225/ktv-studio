/* 存檔：樣式與歌詞草稿的自動儲存、多分頁衝突、離開頁面前的保護
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, api, toast } from '/static/common.js'
import { renderSelInfo } from '/static/editor-edit.js'
import { renderLineList } from '/static/editor-lines.js'
import { schedulePreview } from '/static/editor-preview.js'
import { S, isTimeline } from '/static/editor-state.js'
import { initTapAligned, renderTapPanel } from '/static/editor-tap.js'
import { drawTimeline, sizeCanvases } from '/static/editor-timeline.js'


let saveTimer = null

let styleTimer = null


/** 換頁前先把還在 debounce 裡的草稿與樣式寫出去。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 拆成兩頁之後才出現的風險：改完立刻換頁，變更會消失 ★★             ║
 * ║                                                                      ║
 * ║ 歌詞草稿是 1.5s debounce、樣式是 500ms。使用者拖完最後一個字就去點    ║
 * ║ 「樣式設定」，那一筆根本還沒送出去 —— 而它是手動對出來的，            ║
 * ║ 丟了就得重對。所以攔下跨頁連結，先 flush 再跳。                        ║
 * ║                                                                      ║
 * ║ 另外掛 beforeunload 只擋歌詞（關分頁／上一頁那條路攔不到 click）；     ║
 * ║ 樣式不擋 —— 500ms 早就寫完了，為它跳確認視窗只會惹人厭。              ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function wireLeaveGuard () {
  for (const a of $$('a[data-keep-song]')) {
    a.addEventListener('click', async ev => {
      const href = withPlayhead(a)
      // 沒有待寫的東西、也不必帶播放位置 → 照常跳頁
      if (!saveTimer && !styleTimer && href === a.href) return
      ev.preventDefault()
      await leaveTo(href)
    })
  }
  window.addEventListener('beforeunload', ev => {
    if (!saveTimer) return
    ev.preventDefault()
    ev.returnValue = ''        // 舊版瀏覽器要這個才會跳確認
  })
}


/** 先把還在 debounce 裡的樣式與草稿寫出去，再換頁。跨頁連結與換歌選單共用（2026-10-12）。 */
async function leaveTo (href) {
  if (styleTimer) { clearTimeout(styleTimer); styleTimer = null; await saveStyle() }
  if (saveTimer) { clearTimeout(saveTimer); saveTimer = null; await saveDraft() }
  location.href = href
}


/** 樣式設定 ⇄ 字幕時間軸的切換連結（data-keep-t）帶上目前的播放位置（`&t=秒`），
 *  到了另一頁從同一個地方接著看（2026-10-12，歌曲工作台）。其他連結原樣。 */
function withPlayhead (a) {
  const v = $('#video')
  if (!('keepT' in a.dataset) || !v || !(v.currentTime > 0.5)) return a.href
  const u = new URL(a.href, location.href)
  u.searchParams.set('t', v.currentTime.toFixed(1))
  return u.href
}


function scheduleStyleSave () {
  clearTimeout(styleTimer)
  styleTimer = setTimeout(saveStyle, 500)
}


async function saveStyle () {
  try {
    await api(`/api/jobs/${encodeURIComponent(S.songId)}/style`, { method: 'POST', body: S.style })
    // ★這個提示只有樣式頁有★ 時間軸頁按「套用並重壓」也會 flush 樣式，
    //   不檢查就會拋 Cannot set properties of null，而且是在成功之後才炸 ——
    //   使用者看到「樣式儲存失敗」卻其實已經存好了（2026-09-11 回報）。
    const hint = $('#styleSaveHint')
    if (hint) hint.textContent = '樣式已儲存'
  } catch (e) { toast(`樣式儲存失敗：${e.message}`, 'err') }
}


// ── 草稿自動儲存 ＋ 多分頁衝突（規格書 §7.3）──────────────────────────
function draftKey (songId) { return `ktv-draft-${songId}` }


function localDraft () {
  try {
    const raw = localStorage.getItem(draftKey(S.songId))
    return raw ? JSON.parse(raw) : null
  } catch { return null }
}


function checkDraftOnEntry () {
  const local = localDraft()
  const serverIsDraft = S.doc?.edit_state?.is_draft
  if (!serverIsDraft && !local) return
  const dlg = $('#draftDlg')
  dlg.showModal()
  $('#draftRestore').onclick = () => {
    if (local?.doc) S.doc = local.doc
    dlg.close()
    onDocReplaced()
  }
  $('#draftDiscard').onclick = () => {
    localStorage.removeItem(draftKey(S.songId))
    if (S.doc.edit_state) S.doc.edit_state.is_draft = false
    dlg.close()
    onDocReplaced()
  }
}


function onDocReplaced () {
  S.multi.clear()          // 同 undo()：整份 doc 換掉了，舊參考全是孤兒
  S.selected = null
  // 行的選取存的是 index，不會變孤兒；但換進來的是另一個版本（草稿／
  // 伺服器版），沿用舊選取容易讓人對著看不懂的反白按下批次標註。
  S.lineSel.clear()
  if (isTimeline) { sizeCanvases(); drawTimeline(); renderLineList(); renderSelInfo() }
  // 換進來的是另一個版本（草稿／伺服器版）：照重新整理的規則判斷哪幾句已經對過
  if (isTimeline) initTapAligned()
  if (S.tapMode) renderTapPanel()
  schedulePreview()
}


function showConflictDialog (detail) {
  const dlg = $('#conflictDlg')
  dlg.showModal()
  $('#conflictReload').onclick = () => {
    dlg.close()
    S.doc = detail.server
    S.etag = detail.server_etag
    onDocReplaced()
    toast('已載入伺服器版本', 'ok')
  }
  $('#conflictOverwrite').onclick = async () => {
    dlg.close()
    try {
      await putLyrics({ isDraft: S.pendingIsDraft, force: true })
      toast('已用本機版本覆蓋', 'ok')
    } catch (e) { toast(`覆蓋失敗：${e.message}`, 'err') }
  }
}


async function putLyrics ({ isDraft = true, force = false } = {}) {
  S.pendingIsDraft = isDraft
  const url = `/api/jobs/${encodeURIComponent(S.songId)}/lyrics?is_draft=${isDraft}&force=${force}`
  const headers = { 'Content-Type': 'application/json' }
  if (!force) headers['If-Match'] = S.etag || ''
  const r = await fetch(url, { method: 'PUT', headers, body: JSON.stringify(S.doc) })
  if (r.status === 409) {
    const body = await r.json().catch(() => ({}))
    showConflictDialog(body.detail || {})
    throw new Error('conflict')
  }
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try {
      const j = await r.json()
      if (j.detail) msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* 非 JSON 回應就沿用狀態碼 */ }
    throw new Error(msg)
  }
  S.etag = r.headers.get('ETag') || S.etag
  localStorage.setItem(draftKey(S.songId), JSON.stringify({ doc: S.doc, ts: Date.now() }))
  return r.json()
}


function markDirty (dirty) {
  $('#draftState').textContent = dirty ? '● 有未儲存的變更' : '已自動儲存'
}


function scheduleAutosave () {
  markDirty(true)
  clearTimeout(saveTimer)
  saveTimer = setTimeout(saveDraft, 1500)
}


async function saveDraft () {
  try {
    await putLyrics({ isDraft: true })
    markDirty(false)
  } catch (e) {
    if (e.message !== 'conflict') toast(`自動儲存失敗：${e.message}`, 'err')
  }
}

export { checkDraftOnEntry, draftKey, leaveTo, markDirty, putLyrics, saveStyle, saveTimer, scheduleAutosave,
         scheduleStyleSave, styleTimer, wireLeaveGuard }
