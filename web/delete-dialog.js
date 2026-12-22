/* 刪除工作區的確認對話框與刪除流程 —— 製作頁與批次佇列頁共用（2026-10-15 自 index.js 抽出）
 *
 * ★為什麼抽出來★ 使用者要求批次佇列頁也能刪除工作區、也能多選刪除。對話框要講清楚
 *   「工作區會刪哪些檔、多大」「成品預設保留」「製作中的會跳過」—— 這些規則抄兩份，
 *   遲早一頁改了另一頁沒改（本專案「同一個功能只寫一份」）。頁面各自不同的事
 *   （製作頁：刪的正好是預覽中的那首要先放掉預覽；刪完要更新表單）由呼叫端傳 hooks 進來。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 刪除不可逆，不能只跳一句「確定嗎」★★                              ║
 * ║                                                                      ║
 * ║ 工作區裡的 `instrumental.flac` 是幾十秒 GPU 算出來的，刪掉要重跑；    ║
 * ║ 成品則是**完全不可重生**。兩者的風險差很多，所以分成兩個選項，        ║
 * ║ 而且成品那項預設不勾 —— 危險的選項不該是預設值。                      ║
 * ║                                                                      ║
 * ║ 批次時更要講清楚：一次刪十首，錯了就是十首。所以逐首列出，並把        ║
 * ║ 「製作中會被跳過」的那幾首單獨點名。                                  ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 *
 * 對話框的 HTML 由這裡產生（第一次用時掛到 <body>），兩頁的 HTML 都不必各寫一份。
 */
import { $, api, esc, toast } from '/static/common.js'

// 明細最多列幾筆。超過的用「…另外 N 個」交代，而且摘要那行永遠是全部的數量。
const MAX_LIST = 100
export const fmtMB = b => b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB`
  : `${Math.max(1, Math.round(b / 1024))} KB`

/* 對話框本體。
 * ★不要用 <form method="dialog"> 送出★（2026-09-07 實測）那條路會關掉對話框、`returnValue`
 *   也正確設成 "ok"，但**`close` 事件不一定會送到**，於是使用者按了「確定刪除」、視窗關了、
 *   什麼事都沒發生 —— 而且完全沒有錯誤訊息。改成兩顆 type="button"，動作寫在 click 裡。
 * ★數量與總大小要放在「不會被捲走」的地方★（2026-09-07 使用者回報）摘要固定在上面
 *   （#delSummary），明細放進可捲動的框（#delBody）；兩者對不上就是有問題。
 * ★成品那項預設不勾★ 2026-09-16 起刪除改走資源回收桶，誤刪救得回來 —— 但成品本身
 *   仍然不可重生。 */
const DIALOG_HTML = `
<dialog id="delDlg" class="dlg" aria-labelledby="delTitle">
  <h3 id="delTitle">刪除工作區</h3>
  <div id="delSummary" class="dlg-sum"></div>
  <div id="delBody" class="dlg-body"></div>
  <label class="dlg-check">
    <input type="checkbox" id="delOutput">
    <span>連同已完成的成品檔一起刪除（成品<b>不可重生</b>，但會先進資源回收桶）</span>
  </label>
  <div class="row" style="justify-content:flex-end;margin-top:14px">
    <button class="btn" type="button" id="delCancel">取消</button>
    <button class="btn danger" type="button" id="delConfirm">確定刪除</button>
  </div>
</dialog>`

let pending = null        // 對話框正在問的那幾首：[{song_id}]
let hooks = {}            // 這一次刪除的 beforeDelete／afterDelete

function dialog () {
  let dlg = $('#delDlg')
  if (!dlg) {
    document.body.insertAdjacentHTML('beforeend', DIALOG_HTML)
    dlg = $('#delDlg')
    $('#delConfirm').onclick = doDelete
    $('#delCancel').onclick = () => { pending = null; dlg.close() }
  }
  return dlg
}

/** 先問後端會刪掉什麼，列給使用者看，確認後才動手。
 *
 * @param {Array} jobs 要刪的工作（{song_id, title, artist}；單首就傳長度 1 的陣列）
 * @param {object} opts
 *   beforeDelete(jobs)  送出刪除「之前」呼叫（製作頁：刪的是預覽中的那首就先放掉預覽）
 *   afterDelete(result, jobs)  刪完之後呼叫（各頁自己重新整理清單）
 */
export async function askDeleteJobs (jobs, opts = {}) {
  if (!jobs?.length) return
  const single = jobs.length === 1
  let info
  try {
    info = single
      ? await api(`/api/jobs/${encodeURIComponent(jobs[0].song_id)}/delete-preview`)
      : await api('/api/jobs/batch-delete-preview',
                  { method: 'POST', body: { song_ids: jobs.map(j => j.song_id) } })
  } catch (e) { toast(e.message, 'err'); return }

  const dlg = dialog()
  hooks = opts
  $('#delOutput').checked = false
  const li = f => `<li>${esc(f.name)}　${fmtMB(f.bytes)}</li>`

  if (single) {
    const j = jobs[0]
    $('#delTitle').textContent =
      `刪除「${j.artist ? j.artist + ' — ' : ''}${j.title ?? j.song_id}」`
    $('#delSummary').innerHTML =
      `<div>工作區　<b>${info.workspace.count}</b> 個檔案，`
      + `共 <b>${fmtMB(info.workspace.bytes)}</b>　→ 會刪除</div>`
      + (info.outputs.count
          ? `<div>成品　　<b>${info.outputs.count}</b> 個檔案，`
            + `共 <b>${fmtMB(info.outputs.bytes)}</b>　→ 預設<b>保留</b></div>`
          : '<div class="hint">這首還沒有成品檔。</div>')
    $('#delBody').innerHTML =
      `<p><b>工作區</b>的 ${info.workspace.count} 個檔案：</p>`
      + `<ul>${info.workspace.files.map(li).join('')}`
      + `${info.workspace.count > info.workspace.files.length
            ? `<li>…另外 ${info.workspace.count - info.workspace.files.length} 個檔案（清單只列前 ${MAX_LIST}）</li>` : ''}</ul>`
      + (info.outputs.count
          ? `<p><b>成品</b>的 ${info.outputs.count} 個檔案：</p>`
            + `<ul>${info.outputs.files.map(li).join('')}</ul>`
          : '')
      + '<p class="hint">刪掉工作區之後這首要重做就得從頭跑一次 AI 階段'
      + '（人聲分離與對齊約需數分鐘）。</p>'
    $('#delOutput').closest('.dlg-check')
      .classList.toggle('hidden', !info.outputs.count)
    pending = jobs
  } else {
    const n = info.items.length
    $('#delTitle').textContent = `刪除 ${n} 個工作區`
    $('#delSummary').innerHTML =
      `<div>工作區　<b>${n}</b> 個，`
      + `共 <b>${fmtMB(info.workspace_bytes)}</b>　→ 會刪除</div>`
      + (info.output_count
          ? `<div>成品　　<b>${info.output_count}</b> 個檔案，`
            + `共 <b>${fmtMB(info.output_bytes)}</b>　→ 預設<b>保留</b></div>`
          : '<div class="hint">這幾首都還沒有成品檔。</div>')
      // ★製作中的會被跳過，要先講★ 否則使用者以為刪了、回頭才發現還在
      + (info.blocked?.length
          ? `<div class="hint err">${info.blocked.length} 個正在製作中，會跳過不刪</div>`
          : '')
    $('#delBody').innerHTML =
      `<p>將刪除這 ${n} 個工作區：</p><ul>`
      + info.items.map(it =>
          `<li>${esc(it.title)}　${fmtMB(it.workspace_bytes)}`
          + (it.output_names.length
              ? `　＋成品 ${fmtMB(it.output_bytes)}` : '')
          + '</li>').join('')
      + '</ul>'
      + (info.blocked?.length
          ? `<p class="hint err">製作中（跳過）：${info.blocked.map(esc).join('、')}</p>` : '')
      + (info.missing?.length
          ? `<p class="hint">已不存在：${info.missing.map(esc).join('、')}</p>` : '')
      + '<p class="hint">刪掉之後這些歌要重做就得從頭跑一次 AI 階段。</p>'
    $('#delOutput').closest('.dlg-check')
      .classList.toggle('hidden', !info.output_count)
    pending = info.items.map(it => ({ song_id: it.song_id }))
  }

  dlg.showModal()
  // ★焦點放「取消」，不要放在核取方塊或刪除鈕上★
  //   showModal() 預設聚焦第一個可聚焦元素 —— 那正好是「連同成品一起刪除」，
  //   一個 Enter 或空白鍵就可能勾到它。而且瀏覽器為了把焦點捲進視野，
  //   會把對話框內容往下捲，害清單最上面那筆看不到（使用者實際回報）。
  $('#delCancel').focus()
  $('#delBody').scrollTop = 0
}

/** 真正執行刪除。由對話框的「確定刪除」按鈕呼叫。 */
async function doDelete () {
  const jobs = pending
  const { beforeDelete, afterDelete } = hooks
  $('#delDlg').close()
  if (!jobs?.length) return
  pending = null
  const withOutput = $('#delOutput').checked
  // ★送出之前先讓頁面放手★（製作頁：要刪的正好是預覽中的那首 → 先放掉預覽，2026-10-03）
  //   預覽的伴奏一路串流，伺服器開著檔案時 Windows 不讓它進回收桶
  beforeDelete?.(jobs)
  try {
    const r = await api('/api/jobs/batch-delete', {
      method: 'POST',
      body: { song_ids: jobs.map(j => j.song_id), include_output: withOutput },
    })
    // ★失敗的要點名★ 十首裡有一首刪不掉時，只報「已刪除」會讓使用者
    //   以為都乾淨了，下次看到它還在才發現。
    if (r.failed) {
      const why = r.results.filter(x => !x.ok)
        .map(x => `${x.song_id}：${x.error}`).join('；')
      toast(`刪除 ${r.ok} 個，${r.failed} 個失敗 —— ${why}`, 'err')
    } else {
      // ★不要再說「釋出 N MB」★ 走了回收桶的話空間根本還沒還回來 ——
      //   實際情況由後端的 trash_note 如實交代（見 app/core/trash.py）。
      toast(`已刪除 ${r.ok} 個工作區、${r.removed_files} 個檔案（${r.freed_mb} MB）`
            + (r.trash_note ? `　${r.trash_note}` : ''), 'ok')
    }
    // 工作區刪了、但成品送不進回收桶（多半是播放器正開著它）：另外講，不混進成功訊息
    const warns = (r.results ?? []).filter(x => x.ok && x.warning)
      .map(x => `${x.song_id}：${x.warning}`)
    if (warns.length) toast(warns.join('；'), 'err')
    await afterDelete?.(r, jobs)
  } catch (e) { toast(`刪除失敗：${e.message}`, 'err') }
}
