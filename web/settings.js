/**
 * 頁面五：設定（硬碟使用狀況／AI 模型／線上 API）
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 為什麼從批次佇列頁拆出來 ★★（2026-09-14 使用者要求）                  ║
 * ║                                                                          ║
 * ║ 這三個區塊原本擠在批次佇列頁的下半部，但它們跟「這批工作跑得怎麼樣」     ║
 * ║ 沒有關係 —— 硬碟用量、模型下載、API 金鑰都是**整個工具的設定**，         ║
 * ║ 一年可能只動幾次，卻天天佔著佇列頁的版面。                               ║
 * ║                                                                          ║
 * ║ 拆開之後，佇列頁只剩「佇列狀態」與「工作清單」兩塊，一眼看完。           ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */
import { $, $$, api, esc, toast, initTheme, initIconLabels, renderEnvList } from '/static/common.js'
// 製作進度寫在分頁標題、做完跳通知（2026-10-12，五頁共用）
import { initJobWatch, notifyPrefs, setNotifyPrefs, permissionState, askPermission, chime } from '/static/notify.js'
import { srcText } from '/static/i18n.js'      // 先記下原文、之後放回去的地方取中文原文（中英切換）
import { maybeAutoTour, resetTours } from '/static/tour.js'   // 初次使用導覽（2026-10-23）

const S = {
  // 確認對話框是三種刪除共用的（硬碟清理／刪模型／刪殘留目錄），
  // 這裡記著按下「確定」之後真正要做什麼
  pendingAction: null,
  models: null,
  providers: null,
  dlTimer: null,        // 有下載進行中才輪詢
  updates: null,        // 按過「檢查更新」之後才有：{key: {status, local, remote}}
}

/** 位元組轉人看得懂的單位。★用 1024 進位★ 與檔案總管一致，免得使用者
 *  對不上數字（「明明說 8.1 GB，總管寫 7.5 GB」）。
 *  ★原封不動從 queue.js 搬過來★ 拆頁時順手「改良」成 B/KB/MB/GB/TB 的話，
 *  同一份硬碟數字在拆頁前後會長得不一樣（2 MB 變成 2.0 MB）。 */
function fmtBytes (n) {
  if (!n) return '0 MB'
  const gb = n / 1024 ** 3
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${Math.round(n / 1024 ** 2)} MB`
}

// ── 硬碟儀表板（§9.4）────────────────────────────────────────────────
const BUCKETS = [
  ['instrumental', '伴奏音檔', '之後微調字幕、重壓要用'],
  ['vocals', '人聲音檔', '可安全清理'],
  ['preview', '預覽底片', '可安全清理'],
  ['source', '原始來源', '線上影片刪了要重新下載'],
  ['other', '其他', '含波形／歌詞／字幕，必留'],
]

function bar (part, whole) {
  const pct = whole > 0 ? Math.min(100, part / whole * 100) : 0
  return `<div class="bar"><i style="width:${pct}%"></i></div>`
}

async function loadDisk () {
  let d
  try { d = await api('/api/disk') } catch (e) { toast(e.message, 'err'); return }
  S.disk = d
  // ★最大值有下限 100 MB★（2026-12-21 筆電實測）全新安裝時，最大的一項只是幾 KB 的
  //   模型清單檔 —— 顯示「0 MB」長條卻是滿的。有下限後，什麼都還沒有時長條就是空的。
  const big = Math.max(d.workspace.total, d.models.total, d.outputs.total, 100 * 1024 ** 2)

  const line = (label, bytes, note, cls = '') =>
    `<div class="disk-row ${cls}"><span class="dk">${label}</span>`
    + `<b>${fmtBytes(bytes)}</b>${bar(bytes, big)}`
    + `<span class="hint">${note ?? ''}</span></div>`

  $('#diskRows').innerHTML =
    line('專案工作區', d.workspace.total, `${d.workspace.songs} 首`)
    + BUCKETS.map(([k, label, note]) =>
        line('　├ ' + label, d.workspace.buckets[k] ?? 0, note, 'sub')).join('')
    + line('AI 模型', d.models.total, '')
    // 模型分兩個家：專案內的 AI模型/ 與 HuggingFace 快取。分開列，
    // 否則使用者對不上模型管理區那個總和（差距可能有 10 GB 以上）
    + line('　├ 專案內 AI模型/', d.models.local, '人聲分離模型', 'sub')
    + line('　├ HuggingFace 快取', d.models.hf_cache,
           '辨識與對齊模型（刻意放在專案外）', 'sub')
    // ★HF 快取要再拆一層★（2026-09-17 使用者回報兩個數字對不起來）
    //   這裡的「AI 模型」是硬碟上的總量，下方模型區的「本專案登錄的模型
    //   已佔用」只算登錄清單內的 —— 差額全在「其他工具留下的」那一列。
    //   不拆開的話，兩個數字擺在同一頁只會讓人覺得其中一個在騙人。
    + (d.models.hf_known == null ? '' :
        line('　│　├ 本專案登錄的', d.models.hf_known,
             `＋上面的「專案內」＝下方模型區的 ${fmtBytes(d.models.local + d.models.hf_known)}`,
             'sub')
      + line('　│　└ 其他工具留下的', d.models.hf_other,
             '不在本專案的登錄清單內，下方模型區可展開看是哪些', 'sub'))
    // ★成品不一定都在預設輸出區★ 輸出資料夾是每首各自指定的，
    //   不講的話，使用者打開 輸出/ 只看到三個檔案，卻被這行告知「五個檔案」。
    + line('輸出成品', d.outputs.total,
           `${d.outputs.files} 個檔案`
           + (d.outputs.elsewhere ? `（其中 ${d.outputs.elsewhere} 個在別的資料夾）` : ''))

  $('#driveHint').textContent = d.drive
    ? `磁碟 ${d.drive.root} 剩餘 ${fmtBytes(d.drive.free)} / ${fmtBytes(d.drive.total)}`
    : ''
  $('#btnCleanTemp').textContent =
    `清理可安全刪除項目（${fmtBytes(d.reclaimable.temp)}）`
}

// 頁面載入時先記下原始的警告文字（HTML 裡寫的那一段），供 askClean 還原
const CLEAN_WARN_TEXT = srcText($('#cleanWarn'))

/** 清理一律「先列出會刪什麼、再確認」——跟工作區刪除同一套原則。 */
async function askClean (scope, title) {
  let info
  try {
    info = await api(`/api/disk/cleanup-preview?scope=${scope}`)
  } catch (e) { toast(e.message, 'err'); return }

  $('#cleanTitle').textContent = title
  $('#cleanSummary').textContent = info.count
    ? `共 ${info.count} 個檔案，合計 ${fmtBytes(info.bytes)}`
    : '沒有符合條件的檔案，不會刪除任何東西。'
  $('#cleanBody').innerHTML = info.files.map(f =>
    `<div class="hint">${esc(f.name)}　${fmtBytes(f.bytes)}</div>`).join('')
    + (info.count > info.files.length
        ? `<div class="hint">…另外 ${info.count - info.files.length} 個（只列前 100）</div>` : '')
  // ★警告文字要復原★ 這個對話框三種刪除共用，刪模型那條會改寫 #cleanWarn；
  //   不還原的話，下次開硬碟清理會看到「刪掉模型要重新下載」這種不相干的警告。
  $('#cleanWarn').textContent = CLEAN_WARN_TEXT
  $('#cleanWarn').classList.toggle('hidden', scope !== 'all_intermediate')
  $('#cleanConfirm').disabled = !info.count
  openConfirm({ kind: 'clean', scope })
}

/** 三種刪除共用同一個對話框：內容由呼叫端先填好，這裡只負責開與聚焦。
 *  ★確定鈕的文字與顏色每次都重設★（2026-09-24 加了「更新 yt-dlp」之後）
 *  更新不是刪除 —— 紅色的「確定清理」會讓人以為要刪東西；而每次都重設，
 *  上一次改過的文字才不會殘留到下一個刪除對話框。 */
function openConfirm (action, { label = '確定清理', danger = true } = {}) {
  S.pendingAction = action
  const ok = $('#cleanConfirm')
  ok.textContent = label
  ok.classList.toggle('danger', danger)
  ok.classList.toggle('primary', !danger)
  $('#cleanDlg').showModal()
  $('#cleanCancel').focus()      // ★焦點不要落在「確定」上★ 一個 Enter 就刪了
}

/** 按下「確定」——依 pendingAction 分派到真正的動作。 */
async function doConfirm () {
  const act = S.pendingAction
  $('#cleanDlg').close()
  S.pendingAction = null
  if (!act) return
  try {
    // 註：`clearFinished`（清除佇列紀錄）留在批次佇列頁，那是它自己的動作。
    if (act.kind === 'clean') {
      const r = await api('/api/disk/cleanup', { method: 'POST', body: { scope: act.scope } })
      let msg = `已清理 ${r.removed} 個檔案，釋出 ${fmtBytes(r.freed)}`
      if (r.skipped?.length) msg += `（${r.skipped.length} 首製作中，已跳過）`
      if (r.failed?.length) msg += `；${r.failed.length} 個刪不掉`
      toast(msg, r.failed?.length ? 'err' : 'ok')
    } else if (act.kind === 'model') {
      const r = await api(`/api/models/${encodeURIComponent(act.key)}`, { method: 'DELETE' })
      toast(`已刪除「${act.name}」，釋出 ${fmtBytes(r.freed)}`, 'ok')
      await loadModels()
    } else if (act.kind === 'ytdlp-update') {
      await runYtdlpUpdate()
      return                   // 跟硬碟用量無關，不必重算
    } else if (act.kind === 'custom-model') {
      const r = await api(`/api/models/custom/${encodeURIComponent(act.key)}`
                          + (act.withWeights ? '?with_weights=1' : ''), { method: 'DELETE' })
      toast(`已從清單移除「${act.name}」` + (r.freed ? `，釋出 ${fmtBytes(r.freed)}` : ''), 'ok')
      await loadModels()
    } else if (act.kind === 'provider') {
      await api(`/api/providers/${encodeURIComponent(act.id)}`, { method: 'DELETE' })
      toast(`已刪除「${act.name}」`, 'ok')
      await loadProviders()
      await loadModels()
    } else if (act.kind === 'stale') {
      const r = await api(`/api/models/stale/${encodeURIComponent(act.name)}`, { method: 'DELETE' })
      toast(`已刪除殘留目錄，釋出 ${fmtBytes(r.freed)}`, 'ok')
      await loadModels()
    }
    await loadDisk()
  } catch (e) { toast(e.message, 'err') }
}

// ── 模型管理（§7.4「模型管理」）────────────────────────────────────────
// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ 模型分散在兩個地方，這裡刻意把「在哪裡」也印出來 —— 使用者看到          ║
// ║ 「AI 模型 1.6 GB」卻發現硬碟少了 20 GB 時，要有辦法自己對得起來：        ║
// ║   · 人聲分離 → AI模型/人聲分離/                                          ║
// ║   · 辨識與對齊 → HuggingFace 快取（刻意不放專案內，中文路徑會讓          ║
// ║     PyTorch 在 Windows 拋 Illegal byte sequence，見 models_mgr.py）      ║
// ╚══════════════════════════════════════════════════════════════════════════╝
// voice：合唱歌依聲音判斷聲部用的男女聲分離模型（§6.4.15）—— 製作頁「這首是合唱歌」要用
// backing：主唱／和聲分離（§4.4.3）—— 製作頁「伴奏保留和聲」「對齊時只聽主唱」要用
const GROUP_LABEL = { separator: '人聲分離', asr: '語音辨識', aligner: '歌詞對齊', voice: '聲部判斷',
                      backing: '主唱／和聲分離' }

function modelRow (r, dl) {
  const meta = [
    r.profiles?.length ? `${r.profiles.join('／')} 檔預設` : '',
    r.implemented ? '' : '未實作（執行時自動降級）',
    r.license,
    r.sdr ? `SDR ${r.sdr}` : '',
  ].filter(Boolean).join(' · ')

  // ★這一行要在 acts 之前★ 下面的「有沒有新版」要用它決定給不給更新鈕
  const upd = S.updates?.[r.key]

  let acts = ''
  if (dl?.status === 'downloading') {
    acts = '<span class="hint">下載中…</span>'
  } else if (!r.downloadable) {
    acts = '<span class="hint">無可下載來源</span>'
  } else if (r.installed) {
    // ╔══════════════════════════════════════════════════════════════════╗
    // ║ ★★ 有新版就多給一顆「更新」★★（2026-09-15 使用者回報）           ║
    // ║                                                                  ║
    // ║ 已安裝的原本只有「刪除」，想更新只能先刪再裝 —— 而 Breeze 是      ║
    // ║ 5.8 GB、Qwen3 是 3.8 GB，中間那段時間模型根本不存在，跑到需要它   ║
    // ║ 的歌就會失敗。                                                    ║
    // ║                                                                  ║
    // ║ ★技術上不必先刪★ `snapshot_download(repo)` 不帶 revision 時本來   ║
    // ║   就會解析最新 commit、發現本地沒有就抓新的 —— 所以「更新」就是    ║
    // ║   再呼叫一次既有的下載端點，後端一行都不用改。                    ║
    // ║                                                                  ║
    // ║ ★鎖定中不給這顆★ 鎖定的意思就是「不要換版本」，並存是自相矛盾的。 ║
    // ╚══════════════════════════════════════════════════════════════════╝
    const upBtn = (upd?.status === 'outdated' && !r.pinned)
      ? `<button class="btn tiny" data-act="update" data-key="${r.key}"`
        + ` title="抓 HuggingFace 上的最新版。不必先刪除；舊版會留在快取裡，`
        + `要回收空間得整個刪掉再下載">⬆ 更新</button> `
      : ''
    acts = upBtn
      + `<button class="btn tiny danger" data-act="del" data-key="${r.key}"
             data-name="${esc(r.display_name)}">🗑 刪除</button>`
  } else {
    acts = `<button class="btn tiny" data-act="dl" data-key="${r.key}">⬇ 下載</button>`
  }

  // 下載中：進度條橫跨整列下方。★總量未知就不畫百分比★ 只報已下載量，
  //   假的百分比比沒有更糟（見 models_mgr.py 的 DownloadTask）。
  const prog = dl?.status === 'downloading'
    ? `<div class="mprog"><div class="bar" style="flex:1"><i style="width:${
        dl.total ? Math.min(100, dl.done_bytes / dl.total * 100) : 100}%${
        dl.total ? '' : ';opacity:.45'}"></i></div>`
      + `<span class="hint">已下載 ${fmtBytes(dl.done_bytes)}　${dl.elapsed_s}s</span></div>`
    : (dl?.status === 'failed'
        ? `<div class="mprog"><span class="hint err">下載失敗：${esc(dl.error ?? '')}</span></div>`
        : '')

  // 📂 開啟模型所在的資料夾。★只在「真的有本機目錄」時才給★
  //   · 線上 API 的 location 是 endpoint 不是資料夾
  //   · 沒下載來源的（WhisperX／MFA）根本沒有目錄
  //   · 還沒下載的，開了也只是空資料夾
  // ╔══════════════════════════════════════════════════════════════════╗
  // ║ ★★ 版本資訊 ★★（2026-09-15 使用者提問「模型的更新機制為何？」）    ║
  // ║                                                                  ║
  // ║ 查下去發現程式碼相依鎖得死死的（uv.lock），模型權重卻完全沒鎖 ——  ║
  // ║ 所有 HF 下載都沒帶 revision。這裡把「裝的是哪一版」攤開來，        ║
  // ║ 並提供鎖定，讓兩台電腦有辦法對齊（Phase 5 的雙機驗證會用到）。     ║
  // ║                                                                  ║
  // ║ ★鎖定管兩件事★（2026-09-27 擴大，見規格書 §6.1.2）：             ║
  // ║   ① 下一次**下載**抓哪一版                                        ║
  // ║   ② 每次**載入**用哪一版 —— 原本只有 ①，而載入端呼叫              ║
  // ║      `from_pretrained(repo)` 沒帶 revision，上游一動、連著網的     ║
  // ║      下一次製作就自動換版本，鎖了等於裝飾。                        ║
  // ║                                                                  ║
  // ║ ★但「已經裝好的那一份不會因為按了鎖就改變」★ 鎖的是「以後要用      ║
  // ║   哪一版」；要換成別版仍得重新下載。這一點一定要寫在 tooltip 上，   ║
  // ║   不然使用者會以為按了就換好了。                                   ║
  // ╚══════════════════════════════════════════════════════════════════╝
  const verBits = []
  if (r.installed && r.revision) verBits.push(`版本 ${esc(r.revision.slice(0, 12))}`)
  if (r.pinned) verBits.push(`🔒 鎖定 ${esc(r.pinned.slice(0, 12))}`)
  if (upd?.status === 'outdated') verBits.push('🔔 有新版')
  else if (upd?.status === 'current') verBits.push('✓ 已是最新')
  else if (upd?.status === 'unknown') verBits.push('查不到遠端版本')
  const verLine = verBits.length
    ? `<div class="mver"><span class="hint${upd?.status === 'outdated' ? ' warn' : ''}">`
      + verBits.join('　') + '</span></div>'
    : ''

  // 鎖定鈕：只對「裝好了、而且查得到版本」的模型給 —— 沒裝的鎖了也沒意義
  const pinBtn = (r.installed && r.revision && r.downloadable)
    ? `<button class="btn tiny" data-act="pin" data-key="${r.key}"`
      + ` data-rev="${esc(r.revision)}" data-pinned="${r.pinned ? '1' : ''}"`
      + ` title="${r.pinned
          ? '目前鎖在這一版：製作時一律載入這一版，重新下載也抓同一版。按一下解除'
          : '鎖定目前這一版：之後製作與重新下載都用同一版（兩台電腦靠它對齊）'}">`
      + `${r.pinned ? '🔒' : '🔓'}</button> `
    : ''

  const canOpen = r.installed && !r.remote && r.downloadable
  const openBtn = canOpen
    ? `<button class="btn tiny" data-act="open" data-key="${r.key}"`
      + ` title="開啟模型所在的資料夾">📂</button> `
    : ''

  // 使用者從「＋ 新增模型」加進來的：標出來，並給「從清單移除」
  //   ★內建的沒有這顆★ 那些是檔位預設在用的（後端也會擋）
  const badge = r.user ? '<span class="mbadge" title="從「＋ 新增模型」加入的（記在 AI模型/models_user.yaml）">自訂</span>' : ''
  const rmBtn = r.user
    ? ` <button class="btn tiny" data-act="remove-custom" data-key="${r.key}"`
      + ` data-name="${esc(r.display_name)}" title="從模型清單移除（已下載的權重會一起刪掉）">✕ 移除</button>`
    : ''
  return `<div class="model-row">`
    + `<span class="mname">${esc(r.display_name)}${badge}</span>`
    + `<span class="hint">${esc(meta)}</span>`
    + `<span class="msize">${r.installed ? fmtBytes(r.bytes) : '—'}</span>`
    + `<span class="macts">${pinBtn}${openBtn}${acts}${rmBtn}</span>${verLine}${prog}</div>`
}

/** 問後端「這些模型有沒有新版」，結果存進 S.updates 供 modelRow 顯示。
 *
 * ★分離模型查不了★ audio-separator 沒有這種 API（後端的 can_check_update
 *   已經標出來），所以回傳裡本來就不會有它們 —— 不要在這裡假裝查過。
 */
async function checkUpdates () {
  const btn = $('#btnCheckUpdates')
  const label = srcText(btn)
  btn.disabled = true
  btn.textContent = '查詢中…'
  try {
    const r = await api('/api/models/check-updates', { method: 'POST', body: {} })
    S.updates = Object.fromEntries((r.items || []).map(it => [it.key, it]))
    const n = (r.items || []).filter(it => it.status === 'outdated').length
    const unknown = (r.items || []).filter(it => it.status === 'unknown').length
    toast(n ? `${n} 個模型有新版本` : (unknown ? '查不到遠端版本（離線？）' : '全部都是最新的'),
          n ? 'ok' : undefined)
    await loadModels()
  } catch (e) {
    toast(`檢查更新失敗：${e.message}`, 'err')
  } finally {
    btn.disabled = false
    btn.textContent = label
  }
}

async function loadModels () {
  let m
  try { m = await api('/api/models') } catch (e) { toast(e.message, 'err'); return }
  S.models = m
  const dls = m.downloads ?? {}

  let html = ''
  let total = 0
  for (const [key, label] of Object.entries(GROUP_LABEL)) {
    html += `<div class="log-sep">${label}</div>`
    for (const r of m[key] ?? []) {
      total += r.installed ? r.bytes : 0
      html += modelRow(r, dls[r.key])
    }
  }

  // Silero VAD：內建在 pip 套件裡，沒有下載／刪除的概念（見 models_mgr.py）
  html += `<div class="log-sep">人聲活動偵測</div>`
    + `<div class="model-row"><span class="mname">Silero VAD</span>`
    + `<span class="hint">隨 silero-vad 套件安裝，不需另外下載</span>`
    + `<span class="msize">${m.silero?.installed ? fmtBytes(m.silero.bytes) : '—'}</span>`
    + `<span class="macts"><span class="hint">${m.silero?.installed ? '已安裝' : '未安裝'}</span></span></div>`

  if (m.stale?.length) {
    html += `<div class="log-sep">已無人使用的殘留目錄</div>`
    for (const d of m.stale) {
      html += `<div class="model-row"><span class="mname">${esc(d.name)}</span>`
        + `<span class="hint">${esc(d.why)}</span>`
        + `<span class="msize">${fmtBytes(d.bytes)}</span>`
        // 殘留目錄更該讓人先看一眼再決定刪不刪
        + `<span class="macts"><button class="btn tiny" data-act="open-stale"`
        + ` data-name="${esc(d.name)}" title="開啟這個資料夾">📂</button> `
        + `<button class="btn tiny danger" data-act="stale"`
        + ` data-name="${esc(d.name)}">🗑 刪除</button></span></div>`
    }
  }

  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ 這些不是本專案登錄的模型，預設收起來只留一行 —— 攤開列在模型清單裡  ║
  // ║ 會讓人以為是本專案要用的（2026-09-11 使用者回報）。                  ║
  // ║ 但**不能整段拿掉**：它們佔的是同一顆硬碟，而這一頁的主題就是空間。   ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  if (m.other_cache?.length) {
    const sum = m.other_cache.reduce((a, x) => a + x.bytes, 0)
    html += `<details style="margin-top:10px"><summary class="hint" style="cursor:pointer">`
      + `HuggingFace 快取裡另有 ${m.other_cache.length} 個模型不在本專案的登錄清單內，`
      + `共 ${fmtBytes(sum)}　—— 展開看是哪些</summary>`
      + m.other_cache.map(r =>
          `<div class="model-row"><span class="mname">${esc(r.repo_id)}</span>`
          + `<span class="hint"></span>`
          + `<span class="msize">${fmtBytes(r.bytes)}</span>`
          // 這一區沒有刪除鈕（沒有判斷依據能確定誰還在用），但「看一眼是什麼」
          // 正是使用者盯著這 10 GB 時最想做的事
          + `<span class="macts"><button class="btn tiny" data-act="open-hf"`
          + ` data-name="${esc(r.repo_id)}" title="開啟這個快取資料夾">📂</button></span></div>`
        ).join('')
      + `<p class="hint" style="margin-top:8px">本工具沒有用到這些（多半是其他程式留下的），`
      + `這裡不提供刪除；要清理請用 <code>huggingface-cli delete-cache</code>。</p></details>`
  }

  $('#modelRows').innerHTML = html
  $('#modelTotal').textContent = `本專案登錄的模型已佔用 ${fmtBytes(total)}`

  // 有下載進行中就持續輪詢，沒有就停 —— 平常不該為此每秒發請求
  const busy = Object.values(dls).some(d => d.status === 'downloading')
  clearTimeout(S.dlTimer)
  if (busy) S.dlTimer = setTimeout(loadModels, 1500)
}

async function onModelClick (ev) {
  const btn = ev.target.closest('button[data-act]')
  if (!btn) return
  const { act, key, name } = btn.dataset
  try {
    // ★路徑由後端算★ 前端只給識別碼（見 /api/models/reveal 的說明）
    if (act === 'open' || act === 'open-stale' || act === 'open-hf') {
      const body = act === 'open' ? { key }
        : act === 'open-stale' ? { stale: name }
          : { hf: name }
      await api('/api/models/reveal', { method: 'POST', body })
    } else if (act === 'update') {
      btn.disabled = true
      // 與「下載」走同一支端點 —— 沒帶 revision 就是抓最新版
      await api(`/api/models/${encodeURIComponent(key)}/download`, { method: 'POST' })
      toast('已開始更新，完成前可以照常使用其他功能。'
            + '★舊版仍留在快取裡★ 要回收那份空間得整個刪掉再下載', 'ok')
      await loadModels()
    } else if (act === 'dl') {
      btn.disabled = true
      await api(`/api/models/${encodeURIComponent(key)}/download`, { method: 'POST' })
      toast('已開始下載，完成前可以照常使用其他功能', 'ok')
      await loadModels()
    } else if (act === 'pin') {
      // ★切換式★ 已經鎖了就解除，沒鎖就鎖在「目前裝的這一版」。
      //   ★鎖定管「以後用哪一版」，不是「現在換成哪一版」★ 已裝好的那一份
      //   不會因為按了就改變 —— toast 要講明白，不然使用者會以為按下去就
      //   換版本了。
      const { rev, pinned } = btn.dataset
      await api(`/api/models/${encodeURIComponent(key)}/pin`,
                { method: 'POST', body: { revision: pinned ? '' : rev } })
      toast(pinned
        ? '已解除鎖定 —— 之後製作與重新下載都會跟著上游的最新版'
        : '已鎖定目前這一版 —— 之後製作一律載入這一版，重新下載也抓同一版', 'ok')
      await loadModels()
    } else if (act === 'del') {
      const info = await api(`/api/models/${encodeURIComponent(key)}/delete-preview`)
      $('#cleanTitle').textContent = `刪除模型「${info.display_name}」`
      $('#cleanSummary').textContent = info.count
        ? `會刪掉 ${info.count} 項，釋出 ${fmtBytes(info.bytes)}`
        : '磁碟上找不到這款模型的檔案。'
      $('#cleanBody').innerHTML = info.files.map(f =>
        `<div class="hint">${esc(f.name)}　${fmtBytes(f.bytes)}</div>`).join('')
      $('#cleanWarn').classList.remove('hidden')
      $('#cleanWarn').textContent =
        '⚠️ 刪掉之後，任何用到這款模型的檔位都要重新下載才能製作。'
      $('#cleanConfirm').disabled = !info.count
      openConfirm({ kind: 'model', key, name: info.display_name })
    } else if (act === 'remove-custom') {
      const row = Object.values(S.models || {}).flat().find(m => m?.key === key)
      $('#cleanTitle').textContent = `從清單移除「${name}」`
      $('#cleanSummary').textContent = row?.installed
        ? `已下載的 ${fmtBytes(row.bytes)} 權重會一起刪除（不進資源回收桶；之後想用可以再加入、重新下載）`
        : '這款還沒下載，只會從清單拿掉。'
      $('#cleanBody').innerHTML = ''
      $('#cleanWarn').classList.remove('hidden')
      // ★兩類的後果不一樣，要各說各的★（2026-09-24 實測時抓到寫錯）
      //   分離模型是直接把檔名交給 audio-separator —— 它的目錄裡本來就有這款，
      //   舊工作重新製作時會**自動重新下載同一款**，不會換掉。
      //   語音辨識則會在 resolve_asr 被判定「不在清單」而降級成內建 Whisper。
      $('#cleanWarn').textContent = row?.kind === 'separation'
        ? '⚠️ 已經做好的成品不受影響；之前選了這款的歌若重新製作，仍會用這款（執行時自動重新下載）。'
        : '⚠️ 已經做好的成品不受影響；之前選了這款的歌若重新製作，會改用內建的 Whisper（畫面上會提示）。'
      $('#cleanConfirm').disabled = false
      openConfirm({ kind: 'custom-model', key, name, withWeights: !!row?.installed })
    } else if (act === 'stale') {
      const row = S.models?.stale?.find(d => d.name === name)
      $('#cleanTitle').textContent = `刪除殘留目錄「${name}」`
      $('#cleanSummary').textContent = `會釋出 ${fmtBytes(row?.bytes ?? 0)}`
      $('#cleanBody').innerHTML = `<div class="hint">${esc(row?.path ?? '')}</div>`
        + `<div class="hint">${esc(row?.why ?? '')}</div>`
      $('#cleanWarn').classList.add('hidden')
      $('#cleanConfirm').disabled = false
      openConfirm({ kind: 'stale', name })
    }
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    btn.disabled = false
  }
}

// ── 線上 API（§6.6）──────────────────────────────────────────────────
const CAT_LABEL = { asr: '語音辨識', separation: '人聲分離', alignment: '歌詞對齊', voice_parts: '聲部判斷',
                    backing: '主唱／和聲分離' }
// ★每個 ProviderConfig.TYPES 都要有標籤★ 少了會在清單上露出內部代號
//   （2026-09-29 之前 ElevenLabs 那列就顯示「eleven_forced_alignment」）
const TYPE_LABEL = {
  openai_compatible: 'OpenAI 相容',
  custom_http: '自訂 HTTP',
  eleven_forced_alignment: 'ElevenLabs 對齊',
}

async function loadProviders () {
  let d
  try { d = await api('/api/providers') } catch (e) { toast(e.message, 'err'); return }
  S.providers = d.providers ?? []
  // 每個類別能選哪些型別 —— 後端的 ProviderConfig.COMPATIBLE，不在這裡另抄一份
  S.provCompat = d.compatible ?? null
  const box = $('#providerRows')
  if (!S.providers.length) {
    box.innerHTML = '<p class="hint">還沒有設定任何線上 API。'
      + '本工具預設全程離線，這是可選功能。</p>'
    return
  }
  box.innerHTML = S.providers.map(p => {
    // ★「已啟用但跑不了」要單獨講★ 否則使用者只會發現製作頁選單裡沒有它，
    //   完全不知道是金鑰沒填還是網址打錯。
    const state = p.problems?.length
      ? `<span class="pill failed">設定有問題</span>`
      : !p.enabled ? `<span class="pill">未啟用</span>`
      : p.usable ? `<span class="pill done">可用</span>`
      : `<span class="pill failed">缺金鑰</span>`
    const key = p.api_key_set ? esc(p.api_key_masked)
      : (p.api_key_env ? `<span class="hint err">${esc(p.api_key_env)} 未設定</span>` : '不需金鑰')
    return `<div class="model-row" data-id="${esc(p.id)}">`
      + `<span class="mname">${esc(p.display_name)}　${state}</span>`
      + `<span class="hint">${CAT_LABEL[p.category] ?? p.category}`
        + ` · ${TYPE_LABEL[p.type] ?? p.type} · ${esc(p.endpoint)}`
        + (p.model ? ` · ${esc(p.model)}` : '')
        + `<br>金鑰：${key}`
        + (p.problems?.length ? `<br><span class="hint err">${esc(p.problems.join('；'))}</span>` : '')
      + `</span>`
      + `<span class="msize"></span>`
      + `<span class="macts">`
        + `<button class="btn tiny" data-pact="edit">編輯</button> `
        + `<button class="btn tiny" data-pact="test">測試</button> `
        // ★刪除跟編輯／測試隔開、寫上字★（2026-10-17 polish）原本一顆紅色 🗑 緊貼在「測試」旁邊，容易誤按；
        //   模型清單的刪除本來就寫「🗑 刪除」，兩處一致
        + `<button class="btn tiny danger" data-pact="del" title="刪除這個服務" style="margin-left:10px">🗑 刪除</button>`
      + `</span></div>`
  }).join('')
}

/** 把表單欄位讀成 provider 設定。金鑰單獨回傳 —— 它不進 config。 */
function readProvForm () {
  const v = id => $(id).value.trim()
  return {
    body: {
      id: v('#provId'), display_name: v('#provName'),
      category: $('#provCategory').value, type: $('#provType').value,
      endpoint: v('#provEndpoint'), model: v('#provModel') || null,
      api_key_env: v('#provKeyEnv') || null,
      timeout_s: Number($('#provTimeout').value) || 120,
      max_file_mb: Number($('#provMaxMb').value) || 25,
      enabled: $('#provEnabled').checked,
    },
    api_key: $('#provKey').value,      // 不 trim：金鑰前後空白也是金鑰的一部分
  }
}

function openProvDlg (p) {
  $('#provTitle').textContent = p ? `編輯「${p.display_name}」` : '新增線上 API'
  $('#provName').value = p?.display_name ?? ''
  $('#provId').value = p?.id ?? ''
  $('#provId').disabled = !!p          // ★識別碼不給改★ 改了等於新增一筆
  $('#provCategory').value = p?.category ?? 'asr'
  syncProvType(p?.type)
  $('#provEndpoint').value = p?.endpoint ?? ''
  $('#provModel').value = p?.model ?? ''
  $('#provKeyEnv').value = p?.api_key_env ?? ''
  $('#provKey').value = ''
  $('#provKey').placeholder = p?.api_key_set
    ? `目前：${p.api_key_masked}（留空表示不變更）` : '留空表示不設定'
  $('#provTimeout').value = p?.timeout_s ?? 120
  $('#provMaxMb').value = p?.max_file_mb ?? 25
  $('#provEnabled').checked = !!p?.enabled
  $('#provErr').classList.add('hidden')
  $('#provDlg').showModal()
  $('#provName').focus()
}

/**
 * 型別選單只開放這個類別接得上的選項（表來自後端 ProviderConfig.COMPATIBLE）。
 *
 * ★執行期的分派只看類別★ 線上對齊一律交給 ElevenLabs 那支、線上辨識一律走
 *   OpenAI 相容 —— 選錯的組合存得進去也跑不起來，所以在這裡就不給選。
 * @param {string} [want] 想選的型別（編輯既有設定時帶它原本的值）
 */
function syncProvType (want) {
  const sel = $('#provType')
  const allowed = S.provCompat?.[$('#provCategory').value]
  for (const opt of sel.options) {
    // 表還沒載到（例如 /api/providers 失敗）時全部開放，由後端驗證把關
    opt.disabled = !!allowed && !allowed.includes(opt.value)
  }
  const pick = want ?? sel.value
  const ok = [...sel.options].some(o => o.value === pick && !o.disabled)
  sel.value = ok ? pick : ([...sel.options].find(o => !o.disabled)?.value ?? pick)
}

/** 識別碼留空時依顯示名稱自動產一個（只留 ASCII 英數與底線）。 */
function autoProvId () {
  const el = $('#provId')
  if (el.value.trim() || el.disabled) return
  const base = $('#provName').value.trim().toLowerCase()
    .replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '')
  el.value = base || `api_${Date.now().toString(36)}`
}

async function saveProvider () {
  autoProvId()
  const { body, api_key } = readProvForm()
  const payload = api_key ? { ...body, api_key } : body
  try {
    const r = await api('/api/providers', { method: 'POST', body: payload })
    $('#provDlg').close()
    toast(`已儲存「${body.display_name}」`
      + (api_key ? `，金鑰寫入 ${r.api_key_env}` : ''), 'ok')
    await loadProviders()
    await loadModels()          // 製作頁的選單來源也要跟著更新
  } catch (e) {
    $('#provErr').textContent = e.message
    $('#provErr').classList.remove('hidden')
  }
}

async function testProvider (id) {
  toast('測試中…送出一段 0.3 秒的合成無聲音檔（不會用到你的歌）', '')
  try {
    const r = await api(`/api/providers/${encodeURIComponent(id)}/test`, { method: 'POST' })
    toast(`連線成功（${r.elapsed_s}s）——${r.detail}`, 'ok')
  } catch (e) { toast(`連線失敗：${e.message}`, 'err') }
}

async function onProviderClick (ev) {
  const btn = ev.target.closest('button[data-pact]')
  if (!btn) return
  const id = btn.closest('.model-row').dataset.id
  const p = S.providers?.find(x => x.id === id)
  if (btn.dataset.pact === 'edit') { openProvDlg(p); return }
  if (btn.dataset.pact === 'test') {
    // 還沒存檔的表單測不了 —— 測試端點讀的是設定檔
    if (!p?.enabled) { toast('請先啟用並儲存，才能測試連線', 'err'); return }
    await testProvider(id); return
  }
  if (btn.dataset.pact === 'del') {
    $('#cleanTitle').textContent = `刪除線上 API「${p?.display_name ?? id}」`
    $('#cleanSummary').textContent = '只移除這筆設定，不會動到 .env 裡的金鑰。'
    $('#cleanBody').innerHTML = `<div class="hint">${esc(p?.endpoint ?? '')}</div>`
    $('#cleanWarn').classList.add('hidden')
    $('#cleanConfirm').disabled = false
    openConfirm({ kind: 'provider', id, name: p?.display_name ?? id })
  }
}

// ── 新增模型（2026-09-24 使用者要求）─────────────────────────────────
// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 前端只負責「挑」與「顯示」，能不能加由後端判斷 ★★                     ║
// ║   人聲分離：清單來自 audio-separator 的目錄，後端已經濾掉非人聲模型；    ║
// ║             按「加入」時後端再用自己的目錄查一次分軌（不信這裡送的）。   ║
// ║   語音辨識：「檢查」問的是 HuggingFace 的公開資訊；「加入」時後端會      ║
// ║             **重新檢查一次** —— 不能拿前端的「檢查通過」當通行證。       ║
// ║   歌詞對齊：只有說明，見 settings.html 的對應區塊。                      ║
// ╚══════════════════════════════════════════════════════════════════════════╝
const ADDM = { catalog: null, fetchedAt: null, source: null, inspected: null, loading: false }

function wireAddModel () {
  const dlg = $('#addModelDlg')
  if (!dlg) return
  $('#btnAddModel').onclick = () => {
    showAddmErr('')
    dlg.showModal()
    // 第一次打開才載入目錄（要跑子行程、可能要連網），之後沿用
    if (!ADDM.catalog && !ADDM.loading) loadCatalog(false)
  }
  $('#addmClose').onclick = () => dlg.close()
  for (const b of $$('.addm-tabs [data-tab]')) {
    b.onclick = () => {
      for (const x of $$('.addm-tabs [data-tab]')) x.setAttribute('aria-pressed', String(x === b))
      for (const pane of $$('.addm-pane')) pane.classList.toggle('hidden', pane.dataset.pane !== b.dataset.tab)
      showAddmErr('')
    }
  }
  $('#catSearch').oninput = renderCatalog
  $('#catArch').onchange = renderCatalog
  $('#catRefresh').onclick = () => loadCatalog(true)
  $('#catList').addEventListener('click', onCatalogClick)
  $('#asrInspect').onclick = inspectAsr
  // Enter 直接檢查 —— 貼上代號後最自然的下一個動作
  $('#asrRepo').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); inspectAsr() } })
  // 代號一改，上一次的檢查結果就不算數了（避免「檢查 A、加入 B」）
  $('#asrRepo').addEventListener('input', () => {
    ADDM.inspected = null
    $('#asrForm').classList.add('hidden')
    $('#asrResult').classList.add('hidden')
  })
  $('#asrAdd').onclick = addAsr
}

function showAddmErr (msg) {
  const el = $('#addmErr')
  el.textContent = msg
  el.classList.toggle('hidden', !msg)
}

async function loadCatalog (refresh) {
  ADDM.loading = true
  $('#catInfo').textContent = refresh
    ? '正在向 audio-separator 抓最新的模型目錄（需要連網，約 5 秒）…'
    : '載入模型目錄中（第一次需要連網，約 5 秒）…'
  $('#catRefresh').disabled = true
  try {
    const r = await api(`/api/models/catalog${refresh ? '?refresh=1' : ''}`)
    ADDM.catalog = r.items || []
    ADDM.fetchedAt = r.fetched_at
    ADDM.source = r.source
    renderCatalog()
  } catch (e) {
    $('#catInfo').textContent = `取不到模型目錄：${e.message}`
  } finally {
    ADDM.loading = false
    $('#catRefresh').disabled = false
  }
}

function renderCatalog () {
  const items = ADDM.catalog
  if (!items) return
  const q = $('#catSearch').value.trim().toLowerCase()
  const arch = $('#catArch').value
  const shown = items.filter(it =>
    (!arch || it.arch === arch)
    && (!q || `${it.name} ${it.filename}`.toLowerCase().includes(q)))
  const when = ADDM.fetchedAt ? new Date(ADDM.fetchedAt).toLocaleString('zh-TW') : '—'
  $('#catInfo').textContent = `可加入的人聲分離模型 ${items.length} 款`
    + (shown.length !== items.length ? `（符合條件 ${shown.length} 款）` : '')
    + `　清單更新於 ${when}${ADDM.source === 'cache' ? '（本機快取）' : ''}`
  const fmt = v => (v == null ? '—' : v.toFixed(2))
  $('#catList').innerHTML = shown.length
    ? shown.map(it => {
        const act = it.builtin ? '<span class="hint">內建</span>'
          : it.registered ? '<span class="hint">✓ 已加入</span>'
            : `<button class="btn tiny" data-add-sep="${esc(it.filename)}">＋ 加入</button>`
        return `<div class="cat-row">`
          + `<span class="cname">${esc(it.name.replace(/^[^:]+:\s*/, ''))}`
          + `<small>${esc(it.filename)}　分軌：${esc(it.stems.join('／'))}</small></span>`
          + `<span class="carch hint">${esc(it.arch)}</span>`
          + `<span class="csdr" title="SDR（越高越乾淨）">人聲 ${fmt(it.sdr_vocals)}｜伴奏 ${fmt(it.sdr_instrumental)}</span>`
          + `<span class="cact">${act}</span></div>`
      }).join('')
    : '<p class="hint">沒有符合條件的模型。</p>'
}

async function onCatalogClick (ev) {
  const btn = ev.target.closest('button[data-add-sep]')
  if (!btn) return
  const filename = btn.dataset.addSep
  const it = ADDM.catalog?.find(x => x.filename === filename)
  btn.disabled = true
  showAddmErr('')
  try {
    const r = await api('/api/models/custom', {
      method: 'POST',
      body: { kind: 'separation', filename, display_name: it?.name.replace(/^[^:]+:\s*/, '') },
    })
    if (it) it.registered = true
    renderCatalog()
    toast(`已加入「${r.model.display_name}」—— 製作頁的「人聲分離」選單就看得到；`
          + '第一次使用時會自動下載，也可以在模型清單先按 ⬇ 下載', 'ok')
    await loadModels()
  } catch (e) {
    btn.disabled = false
    showAddmErr(`加入失敗：${e.message}`)
  }
}

async function inspectAsr () {
  const repo = $('#asrRepo').value.trim()
  const box = $('#asrResult')
  showAddmErr('')
  if (!repo) { showAddmErr('請先輸入 HuggingFace 的模型代號（格式：組織/名稱）'); return }
  const btn = $('#asrInspect')
  btn.disabled = true
  box.className = 'addm-result'
  box.textContent = '正在向 HuggingFace 查詢…'
  $('#asrForm').classList.add('hidden')
  try {
    const r = await api('/api/models/inspect-asr', { method: 'POST', body: { repo } })
    ADDM.inspected = r.ok ? r : null
    if (r.ok) {
      box.className = 'addm-result ok'
      const saved = r.repo_bytes - r.download_bytes
      box.innerHTML = `✓ <b>${esc(r.repo)}</b> 是 Whisper 架構，可以加入。<br>`
        + `授權：${esc(r.license || '未標示')}　`
        + `下載大小：約 ${fmtBytes(r.download_bytes)}`
        + (saved > 1024 ** 2 ? `（整包 ${fmtBytes(r.repo_bytes)}，其餘是用不到的其他格式，不會下載）` : '')
      $('#asrName').value = r.repo.split('/').pop()
      $('#asrForm').classList.remove('hidden')
    } else {
      box.className = 'addm-result bad'
      box.innerHTML = `✗ <b>${esc(r.repo)}</b> 不能加入：<ul style="margin:4px 0 0 18px">`
        + r.problems.map(p => `<li>${esc(p)}</li>`).join('') + '</ul>'
    }
  } catch (e) {
    box.className = 'addm-result bad'
    box.textContent = `查詢失敗：${e.message}`
  } finally {
    btn.disabled = false
  }
}

async function addAsr () {
  const info = ADDM.inspected
  if (!info) { showAddmErr('請先按「檢查」'); return }
  const langs = $$('#asrLangs input:checked').map(x => x.value)
  const btn = $('#asrAdd')
  btn.disabled = true
  showAddmErr('')
  try {
    const r = await api('/api/models/custom', {
      method: 'POST',
      body: { kind: 'asr', repo: info.repo, display_name: $('#asrName').value.trim(), languages: langs },
    })
    toast(`已加入「${r.model.display_name}」—— 製作頁的「語音辨識」選單就看得到；`
          + '第一次使用時會自動下載，也可以在模型清單先按 ⬇ 下載', 'ok')
    ADDM.inspected = null
    $('#asrRepo').value = ''
    $('#asrForm').classList.add('hidden')
    $('#asrResult').classList.add('hidden')
    await loadModels()
  } catch (e) {
    showAddmErr(`加入失敗：${e.message}`)
  } finally {
    btn.disabled = false
  }
}

// ── 線上影片下載工具：yt-dlp（2026-09-24 使用者要求）─────────────────
// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 先講清楚「實際在用的是哪一份」★★                                    ║
// ║ 這台電腦實測就有兩份：pip 裝的（PATH 在前，真正被用到）與 winget 裝的    ║
// ║ （被擋在後面）。只顯示一個版本號的話，使用者照著網路教學跑 winget        ║
// ║ upgrade，更新的是沒在用的那一份，問題照舊。                              ║
// ╚══════════════════════════════════════════════════════════════════════════╝
const YT = { status: null, check: null }

async function loadYtdlp () {
  try {
    YT.status = await api('/api/tools/ytdlp')
  } catch (e) {
    $('#ytdlpRows').textContent = `讀不到 yt-dlp 的狀態：${e.message}`
    return
  }
  renderYtdlp()
}

function renderYtdlp () {
  const a = YT.status?.active
  const btn = $('#ytdlpUpdate')
  if (!a) {
    $('#ytdlpRows').innerHTML = '<p class="hint err">找不到 yt-dlp —— 貼上影片連結需要它。'
      + '安裝方式：在終端機執行 <code>pip install -U yt-dlp</code>，裝好後重新啟動本工具。</p>'
    btn.disabled = true
    $('#ytdlpUpdateHint').textContent = ''
    return
  }
  const row = (r, main) => `<div class="model-row">`
    + `<span class="mname">${main ? '目前使用' : '另一份（沒有在用）'}</span>`
    + `<span class="hint">${esc(r.kind_label)}　${esc(r.path)}</span>`
    + `<span class="msize">${esc(r.version ?? '讀不到版本')}</span>`
    + `<span class="macts"></span></div>`
  let html = row(a, true)
  for (const o of YT.status.others || []) {
    html += row(o, false)
      + `<p class="hint" style="margin:2px 0 6px">↑ 這一份排在 PATH 後面，<b>下載時不會用到它</b>，`
      + `更新它也不會改善下載問題。想更新它請在終端機執行 <code>${esc(o.manual_command)}</code>；`
      + `用不到的話也可以移除，免得以後搞混。</p>`
  }
  $('#ytdlpRows').innerHTML = html

  const c = YT.check
  btn.disabled = !a.can_auto_update
  btn.classList.toggle('primary', c?.outdated === true && a.can_auto_update)
  $('#ytdlpUpdateHint').innerHTML = a.can_auto_update
    ? `會執行 <code>${esc(a.manual_command)}</code>（需要連網，約 10–30 秒）`
    : `這一份是${esc(a.kind_label)}的，請在終端機自己執行：<code>${esc(a.manual_command)}</code>`
      + '（這類套件管理員可能要你同意條款或系統管理員權限，不適合由本工具代為執行）'
}

async function checkYtdlp () {
  const btn = $('#ytdlpCheck')
  btn.disabled = true
  $('#ytdlpCheckInfo').textContent = '正在向 PyPI 查詢最新版本…'
  try {
    YT.check = await api('/api/tools/ytdlp/check', { method: 'POST' })
    const { current, latest, outdated } = YT.check
    $('#ytdlpCheckInfo').className = `hint${outdated ? ' warn' : ''}`
    $('#ytdlpCheckInfo').textContent = outdated === true
      ? `🔔 有新版：${latest}（目前 ${current}）—— 建議更新`
      : outdated === false
        ? `✓ 已是最新（PyPI 最新正式版 ${latest}，目前 ${current}）`
        : `查不到最新版本${latest ? `（PyPI：${latest}）` : '（離線？）'}`
    renderYtdlp()
  } catch (e) {
    $('#ytdlpCheckInfo').textContent = `查詢失敗：${e.message}`
  } finally {
    btn.disabled = false
  }
}

function askYtdlpUpdate () {
  const a = YT.status?.active
  if (!a?.can_auto_update) return
  $('#cleanTitle').textContent = '更新 yt-dlp'
  $('#cleanSummary').textContent = `會執行：${a.manual_command}`
  $('#cleanBody').innerHTML = `<div class="hint">目前版本 ${esc(a.version ?? '?')}　`
    + `${YT.check?.latest ? `PyPI 最新 ${esc(YT.check.latest)}` : '（還沒檢查新版）'}</div>`
  $('#cleanWarn').classList.add('hidden')
  $('#cleanConfirm').disabled = false
  openConfirm({ kind: 'ytdlp-update' }, { label: '確定更新', danger: false })
}

async function runYtdlpUpdate () {
  const btn = $('#ytdlpUpdate')
  const log = $('#ytdlpLog')
  btn.disabled = true
  btn.textContent = '更新中…'
  log.classList.add('hidden')
  try {
    const r = await api('/api/tools/ytdlp/update', { method: 'POST' })
    log.textContent = `$ ${r.command}\n${r.output}`
    log.classList.remove('hidden')
    if (!r.ok) toast(`更新失敗（結束碼 ${r.returncode}），詳情見下方輸出`, 'err')
    else if (r.changed) toast(`已更新 yt-dlp：${r.before} → ${r.after}`, 'ok')
    else toast(`yt-dlp 已經是最新的（${r.after}）`, 'ok')
    YT.check = null
    $('#ytdlpCheckInfo').textContent = ''
    await loadYtdlp()
  } catch (e) {
    toast(`更新失敗：${e.message}`, 'err')
  } finally {
    btn.textContent = '⬆ 更新 yt-dlp'
    renderYtdlp()
  }
}

// ── 進場 ──────────────────────────────────────────────────────────────
function wireButtons () {
  $('#btnCheckUpdates').onclick = checkUpdates
  wireAddModel()
  $('#ytdlpCheck').onclick = checkYtdlp
  $('#ytdlpUpdate').onclick = askYtdlpUpdate
  $('#btnCleanTemp').onclick = () => askClean('temp', '清理可安全刪除項目')
  $('#btnCleanLogs').onclick = () => askClean('logs', '清理 30 天前的日誌')
  $('#btnCleanAll').onclick = () => askClean('all_intermediate', '進階清理')
  $('#cleanCancel').onclick = () => { $('#cleanDlg').close(); S.pendingAction = null }
  $('#cleanConfirm').onclick = doConfirm
  $('#modelRows').addEventListener('click', onModelClick)
  $('#providerRows').addEventListener('click', onProviderClick)
  $('#addProvider').onclick = () => openProvDlg(null)
  $('#provCancel').onclick = () => $('#provDlg').close()
  $('#provSave').onclick = saveProvider
  $('#provCategory').onchange = () => syncProvType()
  $('#provName').addEventListener('blur', autoProvId)
  $('#provTest').onclick = async () => {
    const id = $('#provId').value.trim()
    if (!id) { toast('請先填識別碼並儲存', 'err'); return }
    await testProvider(id)
  }
}

// ── 製作偏好（§7.5）──────────────────────────────────────────────────
// ★只影響之後新建立的工作★ 每首歌建立時就把偏好抄進自己的 spec，
//   否則改一次設定會讓佇列裡所有歌的行為跟著變。
// 兩組設定各自對應一個偏好欄位。★做成表而不是寫兩份幾乎一樣的程式碼★
//   抄第二份的結果一定是其中一份先修好、另一份留著同樣的 bug。
const FLOW_GROUPS = [
  { key: 'single_stop_at_preview', full: '#singleFull', preview: '#singlePreview', what: '單首' },
  { key: 'batch_stop_at_preview', full: '#batchFull', preview: '#batchPreview', what: '批次' },
]

function flowHintText (p) {
  const one = (v) => v
    ? '先停在預覽，調完再按「產生成品」'
    : '直接出成品'
  return `目前：單首 ${one(p.single_stop_at_preview)}；批次 ${one(p.batch_stop_at_preview)}。`
}

function paintPrefs (p) {
  for (const g of FLOW_GROUPS) {
    const el = $(p[g.key] ? g.preview : g.full)
    if (el) el.checked = true
  }
  const hint = $('#flowHint')
  if (hint) hint.textContent = flowHintText(p)
  // 預設下載畫質（2026-10-08）。★伺服器還是舊版時沒有這個欄位★ —— 停用選單並說明，
  //   不要讓使用者選了卻存不進去（舊版會把未知的偏好安靜丟掉）
  // 歌詞爬蟲來源（2026-10-19，預設關）。舊版伺服器沒有這個欄位時停用並說明，同下載畫質
  const ls = $('#prefLyricsScrapers')
  if (ls) {
    ls.disabled = !('lyrics_scrapers' in p)
    ls.checked = !!p.lyrics_scrapers
    if (!('lyrics_scrapers' in p)) ls.title = '伺服器還是舊版：請關掉「ktv-studio.bat」的視窗再重新開一次'
  }
  const dq = $('#prefDlQuality')
  if (dq) {
    dq.disabled = !('download_quality' in p)
    if ('download_quality' in p) dq.value = p.download_quality
    else dq.title = '伺服器還是舊版：請關掉「ktv-studio.bat」的視窗再重新開一次'
  }
}

async function loadPrefs () {
  try {
    paintPrefs(await api('/api/prefs'))
  } catch (e) {
    toast(`偏好讀取失敗：${e.message}`, 'err')
  }
}

function wirePrefs () {
  for (const g of FLOW_GROUPS) {
    for (const sel of [g.full, g.preview]) {
      $(sel)?.addEventListener('change', async ev => {
        if (!ev.target.checked) return
        const stop = ev.target.value === 'preview'
        try {
          // ★body 直接給物件★ api() 自己會 JSON.stringify 並設 Content-Type，
          //   再 stringify 一次的話後端收到的是一個字串、不是 dict（而且
          //   FastAPI 會回 422，症狀是「按了沒反應、設定沒存進去」）。
          // ★用回傳值重畫★ 後端才是真相；自己猜新狀態的話，被白名單擋掉
          //   或型別不符時畫面會停在一個不存在的設定上。
          paintPrefs(await api('/api/prefs', { method: 'POST', body: { [g.key]: stop } }))
          toast(`已儲存：${g.what} ${stop ? '先做到可預覽' : '一路做到成品'}`, 'ok')
        } catch (e) {
          toast(`儲存失敗：${e.message}`, 'err')
          await loadPrefs()    // 存不進去就把畫面拉回真實狀態，不要留著假的勾選
        }
      })
    }
  }
}

// 預設下載畫質：改了就存（與上面兩組開關同一個做法 —— 用回傳值重畫，存不進去就拉回真實狀態）
function wireLyricsScrapersPref () {
  const box = $('#prefLyricsScrapers')
  if (!box) return
  box.addEventListener('change', async () => {
    try {
      paintPrefs(await api('/api/prefs', { method: 'POST', body: { lyrics_scrapers: box.checked } }))
      toast(box.checked ? '已打開：之後新做的歌也會到 QQ 音樂、魔鏡歌詞網找歌詞' : '已關閉：只用 LRCLIB 找歌詞', 'ok')
    } catch (e) {
      toast(`儲存失敗：${e.message}`, 'err')
      await loadPrefs()
    }
  })
}

function wireDlQualityPref () {
  const sel = $('#prefDlQuality')
  if (!sel) return
  sel.addEventListener('change', async () => {
    try {
      paintPrefs(await api('/api/prefs', { method: 'POST', body: { download_quality: sel.value } }))
      toast(`已儲存：預設下載畫質 ${sel.selectedOptions[0]?.textContent ?? sel.value}`, 'ok')
    } catch (e) {
      toast(`儲存失敗：${e.message}`, 'err')
      await loadPrefs()
    }
  })
}

/* ── 完成通知（2026-10-12）── 設定只存在這台瀏覽器（notify.js 的 localStorage） */
function renderNotifyState () {
  const st = permissionState()
  const p = notifyPrefs()
  $('#ntDesktop').checked = p.desktop
  $('#ntSound').checked = p.sound
  $('#ntState').textContent = {
    granted: '✓ 這個瀏覽器已允許桌面通知。',
    denied: '✗ 這個瀏覽器封鎖了本站的通知 —— 要用的話，到網址列左邊的網站設定把「通知」改成允許。',
    default: '還沒允許桌面通知：按下面的按鈕（或第一次按「開始製作」時）瀏覽器會問你。',
    unsupported: '這個瀏覽器不支援桌面通知；仍會在頁內提示並播提示音。',
  }[st]
  $('#ntState').className = st === 'denied' ? 'hint warn' : 'hint'
  // ★停用的按鈕講不出原因★ 已允許／封鎖／不支援時直接收起來，原因寫在上面那行
  $('#ntAllow').classList.toggle('hidden', st !== 'default')
}

function wireNotify () {
  renderNotifyState()
  $('#ntDesktop').onchange = e => { setNotifyPrefs({ desktop: e.target.checked }); renderNotifyState() }
  $('#ntSound').onchange = e => { setNotifyPrefs({ sound: e.target.checked }); renderNotifyState() }
  $('#ntAllow').onclick = async () => { await askPermission(); renderNotifyState() }
  $('#ntTest').onclick = () => chime()
}

/** 環境檢查（2026-10-17，onboard 方案 B）：最上面那張卡片。項目怎麼畫在 common.js（製作頁共用判準）。 */
async function loadEnvCheck () {
  const btn = $('#envRecheck')
  btn.disabled = true
  $('#envSummary').textContent = '檢查中…'
  try {
    const r = await api('/api/system/checks')
    renderEnvList($('#envList'), r.items)
    // 全部補齊（2026-10-19）：清單跟著每次檢查更新；有一批在跑時不重畫（進行中畫面由 watchFill 負責），單項按鈕也先停用
    fillBatch = r.batch || []
    if (!fillPoll) renderFill()
    setEnvButtonsBusy(!!fillPoll)
    const c = r.count
    $('#envSummary').textContent = c.bad
      ? `有 ${c.bad} 項要先處理才能製作${c.warn ? `，另有 ${c.warn} 項可以之後再說` : ''}。`
      : c.warn ? `可以開始製作了；有 ${c.warn} 項可以之後再說。` : '都準備好了，可以開始製作。'
    $('#envSummary').className = c.bad ? 'hint err' : 'hint'
  } catch (e) {
    $('#envSummary').textContent = `檢查失敗：${e.message}`
  } finally { btn.disabled = false }
}

/* ── 版本與更新（2026-10-17，app/web/updater.py）──────────────────────────
 * 開頁面只讀本機版本（不連網）；「檢查新版」才問 GitHub；「更新」＝git pull --ff-only，
 * 完成後請使用者重開ktv-studio.bat（套件在那時由 uv 自動同步）。不能更新時後端回 409 並講原因。 */
function updNowText (s) {
  // 解壓 ZIP 的那一份（2026-10-19）：沒有 commit 可看，只有 pyproject 的版本號；新版看 GitHub Releases
  if (!s.git) return `目前版本：v${s.version}`
  return `目前版本：${s.commit}（${s.date}）${s.subject ? `「${s.subject}」` : ''}`
}
async function loadUpdateStatus () {
  try {
    const s = await api('/api/update/status')
    $('#updNow').textContent = updNowText(s)
  } catch (e) { $('#updNow').textContent = `讀不到版本資訊：${e.message}` }
}
async function onUpdateCheck () {
  const btn = $('#updCheck')
  btn.disabled = true
  $('#updResult').classList.remove('hidden')
  $('#updMsg').textContent = '正在問 GitHub…'
  $('#updList').innerHTML = ''
  $('#updApply').classList.add('hidden')
  $('#updApplyHint').textContent = ''
  try {
    const r = await api('/api/update/check', { method: 'POST' })
    $('#updNow').textContent = updNowText(r)
    if (!r.behind) {
      $('#updMsg').textContent = r.ahead ? `已經是最新版（這台電腦另有 ${r.ahead} 個還沒推上去的修改）。` : '已經是最新版了。'
    } else {
      // ZIP 版（mode=release）：一個新的 Release，列出它的名稱與說明；git 版列出新的 commit
      $('#updMsg').textContent = r.mode === 'release' ? `有新版 ${r.latest}：` : `有 ${r.behind} 個新版本：`
      $('#updList').innerHTML = r.commits.map(c => `<li>${esc(c.date)}　${esc(c.subject)}</li>`).join('')
        + (r.mode === 'release' && r.notes
          ? `<li class="hint" style="white-space:pre-line">${esc(r.notes.slice(0, 600))}${r.notes.length > 600 ? '…' : ''}</li>` : '')
        + (r.mode !== 'release' && r.behind > r.commits.length ? `<li>…另外還有 ${r.behind - r.commits.length} 個</li>` : '')
      const apply = $('#updApply')
      apply.classList.remove('hidden')
      // ★講得出原因的停用★ 有改過的檔案、有沒推的 commit 時按了會說明（後端也會擋）
      const why = r.dirty.length ? '有改過的程式檔還沒提交，自動更新可能會蓋掉它們 —— 請用 git 自己處理'
        : r.ahead ? '這台電腦有還沒推上去的修改 —— 請用 git 自己處理' : ''
      apply.classList.toggle('soft-disabled', !!why)
      apply.setAttribute('aria-disabled', why ? 'true' : 'false')
      $('#updApplyHint').textContent = why || '更新完要關掉伺服器視窗、再雙擊「ktv-studio.bat」才會生效。'
    }
  } catch (e) {
    $('#updMsg').textContent = e.message
  } finally { btn.disabled = false }
}
async function onUpdateApply () {
  const btn = $('#updApply')
  if (btn.classList.contains('soft-disabled')) { toast($('#updApplyHint').textContent, 'warn'); return }
  btn.disabled = true
  $('#updApplyHint').textContent = '更新中…'
  try {
    const r = await api('/api/update/apply', { method: 'POST' })
    $('#updMsg').textContent = r.message
    $('#updList').innerHTML = ''
    btn.classList.add('hidden')
    $('#updApplyHint').textContent = ''
    $('#updNow').textContent = updNowText(r)
    toast(r.message, 'ok')
  } catch (e) {
    $('#updApplyHint').textContent = e.message
    toast(e.message, 'err')
  } finally { btn.disabled = false }
}

/** 環境檢查某一項的「下載／安裝」（2026-10-17，app/web/installer.py）。
 *  後端在背景跑（一次一件），這裡每秒問一次進度，把最後幾行輸出畫在那一項底下；
 *  好了就重新檢查一次（按鈕會自己消失、變成 ✓）。 */
/** 正在做的這一項做到哪（後端 st.progress；沒有回報進度的項目回空字串）。
 *  「123／401 張・340 MB・大約還要 3 分鐘」 */
function progText (p) {
  if (!p) return ''
  const bits = [`${Math.floor(p.done)}／${Math.round(p.total)} ${p.unit}`]
  if (p.mb != null) bits.push(`${p.mb} MB`)
  if (p.eta_s) bits.push(p.eta_s < 60 ? '不到 1 分鐘' : `大約還要 ${Math.round(p.eta_s / 60)} 分鐘`)
  return bits.map(esc).join('・')
}

let envPoll = null
async function runEnvAction (id, btn) {
  const li = btn.closest('li')
  const log = li.querySelector('.env-log')
  $$('#envList [data-env-act]').forEach(b => { b.disabled = true })
  $$('#fillBox button, #fillBox input').forEach(b => { b.disabled = true })   // 後端只有一條佇列（全部補齊也走它）
  btn.textContent = '進行中…'
  log.classList.remove('hidden')
  log.textContent = '開始…'
  try {
    await api(`/api/system/install/${encodeURIComponent(id)}`, { method: 'POST' })
  } catch (e) {
    log.textContent = e.message
    toast(e.message, 'err')
    loadEnvCheck()
    return
  }
  clearInterval(envPoll)
  envPoll = setInterval(async () => {
    let st
    try { st = await api('/api/system/install') } catch { return }
    log.innerHTML = esc(st.lines.join('\n') || '…')
      + (st.progress ? `\n<span>${progText(st.progress)}</span>` : '') + `\n（${Math.round(st.elapsed)} 秒）`
    log.scrollTop = log.scrollHeight
    if (st.state === 'running') return
    clearInterval(envPoll)
    const ok = st.state === 'done'
    toast(ok ? '好了，重新檢查一次' : '沒有成功，看一下那一項底下的訊息', ok ? 'ok' : 'err')
    await loadEnvCheck()
    // 失敗時把最後的輸出留在畫面上（重新檢查會重畫清單）
    if (!ok) {
      const again = $(`#envList li[data-env="${CSS.escape(li.dataset.env)}"] .env-log`)
      if (again) { again.classList.remove('hidden'); again.textContent = st.lines.join('\n') }
    }
  }, 1000)
}

/* ── 全部補齊（2026-10-19，GitHub 公開版；使用者看過示意圖定案）────────────────
 * 三個狀態畫在 #fillBox：
 *   選擇（renderFillPick）：/api/system/checks 的 batch —— 必要的預設勾、選配的不勾，按鈕寫「勾了幾項、約多大」
 *   進行中（renderFillRun）：/api/system/install 的 order／results／id —— 每秒問一次
 *   做完（renderFillDone）：列出成功／失敗，失敗的可以「再試」；★重新檢查後還留著★，按「再檢查一次」才收起
 * ★後端只有一條佇列★ 單項按鈕（runEnvAction）也是走它：任何一邊在跑，另一邊的按鈕都停用。
 * ★重新打開頁面時接得上★ 進度在伺服器上（order＋titles），不是記在這一頁裡。 */
let fillBatch = []          // 上一次 /api/system/checks 的 batch（選擇畫面的資料）
let fillDone = null         // 做完的那一批（status 的快照）；有值時顯示「做完」畫面
let fillPoll = null

const fmtMB = mb => mb >= 1000 ? `約 ${(mb / 1000).toFixed(1)} GB` : `約 ${Math.max(1, Math.round(mb))} MB`

function fillLead (title, lead) {
  return `<h3 id="fillTitle">${esc(title)}</h3><p class="lead">${esc(lead)}</p>`
}

function renderFillPick () {
  const box = $('#fillBox')
  if (!fillBatch.length) { box.classList.add('hidden'); box.innerHTML = ''; return }
  // 有 winget／沒有 winget 的安裝方式（含「按下去＝同意條款」）一定要寫出來：全部補齊也是使用者自己按的。
  //   大小已經在右邊那一欄，說明裡的「（約 N MB）」拿掉免得講兩次
  const how = b => (b.note && /winget|同意/.test(b.note)) ? b.note.replace(/（約[^）]*）/g, '') : ''
  const row = b => `<li class="pick"><label>`
    + `<input type="checkbox" data-fill-id="${esc(b.id)}" data-mb="${Number(b.mb) || 0}"${b.required ? ' checked' : ''}>`
    + `<span class="t">${esc(b.title)}</span><span class="sz">${b.mb ? fmtMB(b.mb) : ''}</span>`
    + `<span class="n">${esc([b.desc, how(b)].filter(Boolean).join('。'))}</span>`
    + '</label></li>'
  const req = fillBatch.filter(b => b.required), opt = fillBatch.filter(b => !b.required)
  box.innerHTML = fillLead('全部補齊', '這台電腦還缺下面這些。勾好之後按一次，會依序自動下載或安裝。')
    + (req.length ? `<div class="fill-group">必要（建議都裝）</div><ul class="fill-list">${req.map(row).join('')}</ul>` : '')
    + (opt.length ? `<div class="fill-group">選配（用得到再勾）</div><ul class="fill-list">${opt.map(row).join('')}</ul>` : '')
    + '<div class="fill-foot"><button type="button" class="btn primary" id="fillGo"></button>'
    + '<span class="hint">一項一項來，可以先去做別的事；中途關掉網頁也會繼續（關掉「ktv-studio.bat」的視窗才會停）。</span></div>'
  box.classList.remove('hidden')
  updateFillGo()
}

/** 主按鈕的字跟著勾選變：「下載並安裝勾選的 N 項（約 X）」；一項都沒勾時講原因、不能按。 */
function updateFillGo () {
  const btn = $('#fillGo')
  if (!btn) return
  const on = $$('#fillBox input[data-fill-id]:checked')
  const mb = on.reduce((s, x) => s + Number(x.dataset.mb || 0), 0)
  const none = !on.length
  btn.textContent = none ? '⬇ 下載並安裝勾選的項目' : `⬇ 下載並安裝勾選的 ${on.length} 項（${fmtMB(mb)}）`
  btn.classList.toggle('soft-disabled', none)
  btn.setAttribute('aria-disabled', none ? 'true' : 'false')
  btn.title = none ? '先勾選至少一項' : ''
}

function fillState (st) {
  // 每一項現在是什麼狀態：ok／failed／now（正在做）／wait（還沒輪到）
  return (st.order || []).map(id => ({
    id, title: st.titles?.[id] || id,
    s: st.results?.[id] || (st.id === id ? 'now' : 'wait'),
  }))
}

function renderFillRun (st) {
  const box = $('#fillBox')
  const rows = fillState(st)
  const done = rows.filter(r => r.s === 'ok' || r.s === 'failed').length
  const now = rows.find(r => r.s === 'now')
  const word = { ok: '✓ 好了', failed: '✗ 沒成功', now: '⏳ 進行中', wait: '等待中' }
  // ★進度條＝做完的項數＋這一項做到幾成★（2026-12-23）只算項數的話，單獨下載風景照（1 項）
  //   從頭到尾都是 0%，使用者看不出來有沒有在動
  const p = now && st.progress
  const pct = rows.length ? Math.min(100, (done + (p ? p.done / p.total : 0)) / rows.length * 100) : 0
  box.innerHTML = fillLead('全部補齊', '正在依序下載或安裝，好了會自動重新檢查。')
    + '<ul class="fill-list">' + rows.map(r => `<li class="${r.s}"><input type="checkbox" checked disabled aria-hidden="true">`
      + `<span class="t">${esc(r.title)}</span><span class="st">${word[r.s]}</span></li>`).join('') + '</ul>'
    + '<div class="fill-prog">'
    + `<div class="lbl"><b>${now ? `第 ${done + 1}／${rows.length} 項：${esc(now.title)}` : '收尾中…'}</b>`
    + `<span class="hint">已經 ${Math.floor(st.elapsed / 60)} 分 ${Math.round(st.elapsed % 60)} 秒</span></div>`
    + `<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(pct)}"`
    + ` aria-label="全部補齊的進度"><i style="width:${pct.toFixed(1)}%"></i></div>`
    + (p ? `<div class="fill-now">${progText(p)}</div>` : '')
    + `<pre class="fill-log" aria-live="polite">${esc((st.lines || []).join('\n') || '…')}</pre></div>`
    + '<div class="fill-foot"><button type="button" class="btn" disabled>⏳ 進行中…</button>'
    + '<span class="hint">做完會自動重新檢查。其他下載／安裝按鈕暫時不能按。</span></div>'
  box.classList.remove('hidden')
  const log = box.querySelector('.fill-log')
  log.scrollTop = log.scrollHeight
}

function renderFillDone () {
  const box = $('#fillBox')
  const rows = fillState(fillDone)
  const ok = rows.filter(r => r.s === 'ok'), bad = rows.filter(r => r.s !== 'ok')
  box.innerHTML = fillLead('全部補齊', bad.length ? '做完了，有幾項沒成功。' : '做完了。')
    + '<ul class="fill-list">' + rows.map(r => `<li class="${r.s === 'ok' ? 'ok' : 'failed'}">`
      + '<input type="checkbox" checked disabled aria-hidden="true">'
      + `<span class="t">${esc(r.title)}</span><span class="st">${r.s === 'ok' ? '✓ 好了' : '✗ 沒成功'}</span></li>`).join('') + '</ul>'
    + `<p class="fill-done"><b>${bad.length ? `${ok.length} 項好了、${bad.length} 項沒成功。` : `${ok.length} 項都好了。`}</b> `
    + (bad.length ? '<span class="hint">多半是網路中斷或連線逾時：檢查網路後按「再試」。AI 模型沒成功也沒關係，第一次製作時會自動再下載。</span>' : '')
    + '</p><div class="fill-foot">'
    + (bad.length ? `<button type="button" class="btn primary" id="fillRetry">↻ 再試沒成功的 ${bad.length} 項</button>` : '')
    + '<button type="button" class="btn" id="fillLogBtn" aria-expanded="false">看完整訊息</button>'
    + '<button type="button" class="btn" id="fillClose">收起</button></div>'
    + '<pre class="fill-log full hidden" id="fillFullLog"></pre>'
  box.classList.remove('hidden')
}

/** 依目前狀態畫 #fillBox：有一批在跑 → 進行中；剛做完 → 做完；其他 → 選擇。 */
function renderFill () {
  if (fillDone) renderFillDone()
  else renderFillPick()
}

function setEnvButtonsBusy (busy) {
  $$('#envList [data-env-act]').forEach(b => { b.disabled = busy })
}

async function startFill (ids) {
  try {
    const st = await api('/api/system/install-batch', { method: 'POST', body: { ids } })
    fillDone = null
    renderFillRun(st)
    watchFill()
  } catch (e) {
    toast(e.message, 'err')
    loadEnvCheck()
  }
}

/** 每秒問一次進度，做完就停、記下結果、重新檢查。 */
function watchFill () {
  clearInterval(fillPoll)
  setEnvButtonsBusy(true)
  fillPoll = setInterval(async () => {
    let st
    try { st = await api('/api/system/install') } catch { return }
    if (st.state === 'running') { renderFillRun(st); return }
    clearInterval(fillPoll)
    fillPoll = null
    fillDone = st
    const bad = Object.values(st.results || {}).filter(v => v !== 'ok').length
    toast(bad ? `全部補齊做完了，有 ${bad} 項沒成功` : '全部補齊做完了', bad ? 'err' : 'ok')
    await loadEnvCheck()
  }, 1000)
}

function wireFill () {
  const box = $('#fillBox')
  box.addEventListener('change', e => { if (e.target.matches('input[data-fill-id]')) updateFillGo() })
  box.addEventListener('click', async e => {
    const b = e.target.closest('button')
    if (!b || b.disabled) return
    if (b.id === 'fillGo') {
      if (b.classList.contains('soft-disabled')) { toast('先勾選至少一項', 'warn'); return }
      startFill($$('#fillBox input[data-fill-id]:checked').map(x => x.dataset.fillId))
    } else if (b.id === 'fillRetry') {
      startFill(fillState(fillDone).filter(r => r.s !== 'ok').map(r => r.id))
    } else if (b.id === 'fillClose') {
      fillDone = null
      renderFill()
    } else if (b.id === 'fillLogBtn') {
      const pre = $('#fillFullLog')
      const open = pre.classList.contains('hidden')
      if (open) {
        try { pre.textContent = (await api('/api/system/install?full=1')).lines.join('\n') || '（沒有訊息）' } catch (err) { pre.textContent = err.message }
      }
      pre.classList.toggle('hidden', !open)
      b.setAttribute('aria-expanded', String(open))
      b.textContent = open ? '收起訊息' : '看完整訊息'
    }
  })
}

/** 打開頁面時：伺服器上如果有一批正在跑（例如剛才關掉網頁又打開），接著顯示進度。 */
async function resumeFill () {
  try {
    const st = await api('/api/system/install')
    if (st.state === 'running' && (st.order || []).length) { renderFillRun(st); watchFill() }
  } catch { /* 舊版伺服器沒有這些欄位：當作沒在跑 */ }
}

async function init () {
  initTheme()
  $('#envList').addEventListener('click', e => {
    const b = e.target.closest('[data-env-act]')
    if (b && !b.disabled) runEnvAction(b.dataset.envAct, b)
  })
  $('#updCheck').onclick = onUpdateCheck
  $('#updApply').onclick = onUpdateApply
  loadUpdateStatus()        // 只讀本機，不連網
  // 「再檢查一次」也把上一批「做完」的結果收起來（回到勾選畫面）
  $('#envRecheck').onclick = () => { if (!fillPoll) fillDone = null; loadEnvCheck() }
  wireFill()
  resumeFill().then(loadEnvCheck)   // 先看伺服器上有沒有一批正在跑，再畫檢查結果
  initIconLabels()   // 只有圖示的按鈕補上無障礙名稱（取自 title）
  initJobWatch()
  wireButtons()
  wirePrefs()
  wireDlQualityPref()
  wireLyricsScrapersPref()
  wireNotify()
  loadPrefs()
  loadDisk()
  loadModels()
  loadYtdlp()           // 只跑本機的 --version，不連網
  loadProviders()
  // 「使用導覽」卡片：清掉五頁的「看過了」，下次打開各頁時再跑一次（這一頁馬上重跑）
  $('#tourReset').onclick = () => {
    resetTours()
    toast('好了！各頁下次打開時會再跑一次導覽', 'ok')
    maybeAutoTour('settings', { delay: 200 })
  }
  maybeAutoTour('settings')
}

init()
