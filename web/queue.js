/**
 * 頁面三：批次佇列與工作日誌（規格書 §7.4）
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 清單的資料來自兩個不同性質的來源，必須合併，不能二選一 ★★             ║
 * ║                                                                          ║
 * ║   · `/api/jobs`   —— 磁碟上的工作區。**重開伺服器仍在**，但不知道         ║
 * ║                      現在有沒有東西在跑。                                ║
 * ║   · `/api/queue`  —— worker 記憶體裡的票。知道排隊／進行中／耗時，        ║
 * ║                      但**重開伺服器就清空**，而且剛送出的工作在 S1        ║
 * ║                      跑完之前連 song_id 都還沒有。                        ║
 * ║                                                                          ║
 * ║ 只看票 → 重開後整頁空白，明明有一堆做到一半的歌。                        ║
 * ║ 只看工作區 → 正在跑的那首看不出進度，剛送出的那首根本不出現。            ║
 * ║ 所以以 song_id 為鍵合併，沒有 song_id 的票單獨排在最前面。               ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */
import { $, api, toast, initTheme, initIconLabels, STAGE_LABELS, fmtDuration, sourceLabel, esc,
  PROFILE_LABEL, MODE_LABEL, renderUnreadable, initRestoreBanner, fmtWhen, PHASES, chipMotion, fmtWarning } from '/static/common.js'
// 製作進度寫在分頁標題、做完跳通知（2026-10-12，五頁共用）
import { initJobWatch } from '/static/notify.js'
import { maybeAutoTour } from '/static/tour.js'   // 初次使用導覽（2026-10-23）
// 刪除工作區的確認對話框（與製作頁共用，2026-10-15）
import { askDeleteJobs } from '/static/delete-dialog.js'

const S = {
  chosen: new Set(),    // 勾選要刪的工作區（song_id）
  tickets: [],
  jobs: [],
  counts: {},
  paused: false,
  policy: null,
  // 「清除已完成」的確認對話框按下確定之後要做什麼（設定頁另有自己的一份）
  pendingAction: null,
  lastError: '',        // 日誌對話框的「複製錯誤訊息」用
}

const STATUS_WORD = {
  queued: '排隊中', running: '製作中', cancelling: '停止中',
  done: '完成', failed: '失敗', cancelled: '已取消',
  unknown: '—',
}
// 工作日誌裡各「階段」的狀態（後端 StageStatus）。跟上面分開：階段有「略過」、「還沒做」，票沒有。
const STAGE_WORD = {
  pending: '還沒做', running: '製作中', done: '完成', failed: '失敗', skipped: '略過',
}
// 沒在跑的列顯示「這首歌現在在哪一步」（後端 phase，文字在 common.js 的 PHASES 一份）。
// ★票的 done 與歌的 done 不同★ 上面那排統計算的是票（「完成」＝跑完了，含停在預覽），
//   一列的狀態講的是歌（「成品完成」）。所以只有還活著的票用 STATUS_WORD。
const ROW_WORD = { ...STATUS_WORD, ...Object.fromEntries(Object.entries(PHASES).map(([k, p]) => [k, p.word])) }

// ── 佇列狀態列 ────────────────────────────────────────────────────────
function renderStats () {
  const order = ['queued', 'running', 'done', 'failed', 'cancelled']
  $('#qStats').innerHTML = order.map(k => {
    const n = S.counts[k] ?? 0
    return `<div class="qstat${n ? ' on' : ''}" data-k="${k}">`
      + `<b>${n}</b><span>${STATUS_WORD[k]}</span></div>`
  }).join('')

  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 這五個數字算的是「票」，不是「歌」★★（2026-09-11 使用者回報）    ║
  // ║                                                                      ║
  // ║ 同一首歌重壓三次就是三張票，但工作清單只會有一列 —— 於是出現         ║
  // ║ 「完成 3、清單卻只有 2 筆，而且其中一筆還寫著待重壓」。兩邊都沒錯，   ║
  // ║ 只是單位不同：上面是**這次啟動後送出的工作**，下面是**磁碟上的      ║
  // ║ 工作區**。不寫清楚的話，只會讓人以為有一筆憑空冒出來。               ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  const total = Object.values(S.counts).reduce((a, b) => a + b, 0)
  // 還沒送出任何工作時，五格 0 只是一排沒通電的儀表 —— 收起來，只留下面那一句（2026-10-16 polish）
  $('#qStats').classList.toggle('hidden', total === 0)
  $('#qStatsNote').textContent = total
    ? `本次啟動後送出的 ${total} 筆工作（重壓也算一筆），與下方工作區的數量不一定相同。`
    : '本次啟動後還沒有送出工作。'

  const p = S.policy
  $('#policyHint').textContent = p
    ? (p.max_concurrent > 1 || p.overlap_cpu_stages
        ? `排程：同時 ${p.max_concurrent} 首${p.overlap_cpu_stages ? '、CPU 階段可重疊' : ''}`
        : '排程：完全序列（同時 1 首）· GPU 同時只跑一個子行程')
    : ''

  const b = $('#btnPause')
  b.textContent = S.paused ? '▶ 全部開始' : '⏸ 全部暫停'
  b.classList.toggle('primary', S.paused)
  $('#pausedHint').textContent = S.paused
    ? '已暫停：手上這首會跑完，之後不再取下一首'
    : ''
}

// ── 工作清單 ──────────────────────────────────────────────────────────
const isLive = t => ['queued', 'running', 'cancelling'].includes(t.status)

function buildRows () {
  const byId = new Map()
  for (const j of S.jobs) byId.set(j.song_id, { job: j, ticket: null })

  const loose = []                     // 還沒跑到 S1 結束、連 song_id 都還沒有
  for (const t of S.tickets) {
    if (!t.song_id) { loose.push({ job: null, ticket: t }); continue }
    const row = byId.get(t.song_id)
    // ★同一首可能有多張票★（重壓過好幾次）——正在跑的那張優先顯示，
    //   否則佇列列會停在上一輪已完成的舊票上。
    if (row) { if (!row.ticket || isLive(t)) row.ticket = t }
    else byId.set(t.song_id, { job: null, ticket: t })
  }

  const rank = r => ({ running: 0, cancelling: 0, queued: 1 }[statusOf(r)] ?? 2)
  return [...loose, ...byId.values()].sort((a, b) =>
    rank(a) - rank(b)
    || String(b.job?.updated_at ?? '').localeCompare(String(a.job?.updated_at ?? '')))
}

/** 這一列現在是什麼狀態。★票優先，但只在它還活著的時候★
 *  已結束的票留在清單上是歷史紀錄，磁碟上的狀態才是現況。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 現況由後端判斷（jobstore.phase_of 的 phase）★★（2026-10-12）     ║
 * ║                                                                      ║
 * ║ 原本在這裡用「完成幾個階段」自己湊，兩種情況講錯：剛停在預覽的歌     ║
 * ║ 被叫成「完成」（其實還沒有成品），停在預覽後改過樣式的歌叫「未完成   ║
 * ║ 67%」，還給一顆按了只會再做一次預覽的「續跑」。等待打點、待重壓的     ║
 * ║ 判準也一起收進 phase_of —— 製作頁的工作區清單與完成通知讀同一份。   ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
function statusOf (r) {
  if (r.ticket && isLive(r.ticket)) return r.ticket.status
  if (r.job?.phase) return r.job.phase
  return r.ticket?.status ?? 'unknown'
}

/** 沒在跑的那些列，「目前階段」要顯示**下一個要做的**，不是 job.json 的
 *  current_stage —— 那個是上一輪跑到哪的指標，待重壓的歌會顯示成
 *  「S9 清理」，看起來像已經做完了。 */
function nextStage (j) {
  const hit = Object.entries(j?.stages || {})
    .find(([, x]) => !['done', 'skipped'].includes(x.status))
  return hit ? hit[0] : null
}

/** 沒有票的列（例如重開伺服器之後）也要看得到耗時 —— 把各階段加起來。 */
function totalElapsed (j) {
  return Object.values(j?.stages || {})
    .reduce((a, x) => a + (x.elapsed_s || 0), 0)
}

/* 「操作」欄（2026-10-13 重排）
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 分三段：動作｜前往｜移除 ★★                                      ║
 * ║                                                                      ║
 * ║ 使用者回報「看起來很亂」：產生成品／續跑／重壓 這些「會做事」的按鈕， ║
 * ║ 和 樣式設定／字幕時間軸／工作區／成品／日誌 這些「打開看」的按鈕     ║
 * ║ 混在一排，而且每列的動作數量不同（0–2 顆），後面的圖示跟著左右錯位。  ║
 * ║   · 動作：固定寬度的一格，每列最多兩顆、有字；沒有就留空              ║
 * ║   · 前往：五顆同寬的圖示連成一組，★每列同樣五顆、位置固定★ ——        ║
 * ║     用不到的停用並在說明寫原因（不讓它消失，消失就對不齊）            ║
 * ║   · 移除：✕ 單獨放最右邊，離其他按鈕遠一點，免得誤按                 ║
 * ╚══════════════════════════════════════════════════════════════════════╝ */
function rowActions (r, status) {
  const j = r.job
  const t = r.ticket
  const live = t && isLive(t)
  const sid = j ? encodeURIComponent(j.song_id) : null
  const acts = []          // 動作
  const navs = []          // 前往／打開

  // ── 動作 ──────────────────────────────────────────────────────────────
  if (live) {
    acts.push(`<button class="btn tiny danger" data-act="cancel" title="停止這一首">✕ 取消</button>`)
  }
  // 🎹 等待打點：這一列唯一該做的事
  if (status === 'awaiting_tap') {
    acts.push(`<a class="btn tiny primary" href="/timeline.html?song=${sid}&mode=tap"`
      + ` title="到字幕時間軸頁的打點模式，聽歌敲鍵盤標出每句開頭">🎹 打點</a>`)
  }
  // 預覽好了：確認後產生成品（2026-10-12）
  if (j && !live && status === 'preview') {
    acts.push(`<button class="btn tiny primary" data-act="final"`
      + ` title="樣式與時間軸都確認過了：壓出成品（不重跑 AI）">產生成品</button>`)
  }
  if (j && !live && ['partial', 'failed'].includes(status)) {
    acts.push(`<button class="btn tiny" data-act="resume" title="已完成的階段會跳過，不重跑 AI">▶ 續跑</button>`)
  }
  // ★預覽好了的歌不給「重壓」★ 按了只會再做一次預覽，要的是「產生成品」。
  //   等待打點的歌還沒有字幕可壓（後端會回 409）。成品要更新時它是主按鈕。
  if (j && !live && j.progress > 0 && !['preview', 'awaiting_tap'].includes(status)) {
    acts.push(`<button class="btn tiny${status === 'stale' ? ' primary' : ''}" data-act="render"`
      + ` title="只重跑字幕與壓制，不重跑 AI${status === 'stale' ? '（成品會換成改過的樣式／歌詞）' : ''}">⟳ 重壓</button>`)
  }

  // ── 前往／打開：五顆、位置固定 ────────────────────────────────────────
  // 用不到的停用、原因寫在說明裡（2026-09-11、09-15 使用者回報過：按鈕憑空消失
  //   整排會往左移、跟其他列對不齊，看起來像壞掉）
  // ★圖示底下加兩個字★（2026-10-16 impeccable critique，使用者選方案 B）只有圖示時要一顆顆滑過去
  //   看說明才知道是什麼。位置與數量照舊（每列一樣五顆），只是每顆多一行小字。
  // data-en：英文模式的短版小字（web/i18n.js；按鈕固定 46px，「Workspace」「Final video」放不下）
  const SHORT_EN = { 工作區: 'Folder', 成品: 'Video', 時間軸: 'Timing' }
  const ic = (icon, label) => `${icon}<small${SHORT_EN[label] ? ` data-en="${SHORT_EN[label]}"` : ''}>${label}</small>`
  const off = (icon, label, why) => `<button class="btn tiny" disabled title="${why}">${ic(icon, label)}</button>`
  if (j?.has_lyrics) {
    navs.push(`<a class="btn tiny" href="/editor.html?song=${sid}" title="樣式設定">${ic('🎨', '樣式')}</a>`)
    navs.push(`<a class="btn tiny" href="/timeline.html?song=${sid}" title="字幕時間軸">${ic('⏱', '時間軸')}</a>`)
  } else {
    const why = !j ? '還不知道是哪一首（剛送出）'
      : j.mode === 'fast' ? '極速雙音軌不燒字幕，沒有字幕可以調' : '這一首還沒有歌詞資料'
    navs.push(off('🎨', '樣式', why), off('⏱', '時間軸', why))
  }
  // ★兩個資料夾按鈕的圖示要分得開★（2026-09-14）📁 專案工作區（中間產物）／🎬 KTV 成品
  navs.push(j ? `<button class="btn tiny" data-act="reveal-ws" title="開啟專案工作區資料夾（中間產物）">${ic('📁', '工作區')}</button>`
    : off('📁', '工作區', '還不知道是哪一首（剛送出）'))
  navs.push(j?.output ? `<button class="btn tiny" data-act="reveal" title="開啟 KTV 成品所在的資料夾">${ic('🎬', '成品')}</button>`
    : off('🎬', '成品', '還沒有成品檔，產生成品之後才有'))
  navs.push(j ? `<button class="btn tiny" data-act="logs" title="工作日誌：每個階段的狀態、耗時與錯誤">${ic('📄', '日誌')}</button>`
    : off('📄', '日誌', '還不知道是哪一首（剛送出）'))

  // ── 移除 ──────────────────────────────────────────────────────────────
  // ★停用而不是不畫★（2026-09-11）這一列不在本次佇列裡（或正在製作）時講原因
  const rm = t && !live
    ? `<button class="btn tiny" data-act="drop" title="從佇列清單拿掉這筆紀錄（不刪任何檔案；要刪工作區請按 🗑）">${ic('✕', '拿掉')}</button>`
    : `<button class="btn tiny" disabled title="${live ? '製作中：要停下來請按左邊的「取消」'
        : '這一筆不在本次佇列中（佇列會在重開伺服器後清空），沒有紀錄可移除。要刪掉工作區檔案請到製作頁'}">${ic('✕', '拿掉')}</button>`

  // 🗑 刪除工作區（2026-10-15）—— 與 ✕（只從佇列清單拿掉這筆紀錄、不刪檔）並排在最右邊，
  //   兩顆的說明講清楚差別。製作中的不給刪（後端也會擋）
  const del = !j ? `<button class="btn tiny" disabled title="還不知道是哪一首（剛送出）">${ic('🗑', '刪除')}</button>`
    : live ? `<button class="btn tiny" disabled title="製作中，無法刪除：要停下來請按左邊的「取消」">${ic('🗑', '刪除')}</button>`
    : `<button class="btn tiny danger" data-act="delete" title="刪除這首的工作區（會先列出要刪的檔案；成品預設保留）">${ic('🗑', '刪除')}</button>`

  return `<div class="acts-wrap"><span class="act-main">${acts.join('')}</span>`
    + `<span class="act-nav" role="group" aria-label="前往">${navs.join('')}</span>`
    + `<span class="act-rm">${del}${rm}</span></div>`
}

/** 「狀態」欄徽章底下那一行（2026-10-16 impeccable critique：「目前階段」欄併進來）。
 *
 * ★原本兩欄會互相打架★ 停在預覽後改過樣式的歌，「目前階段」寫「下一步 S7 產生字幕」、
 * 「狀態」寫「預覽好了」—— 兩句都對，但放在一起看不懂到底要做什麼。現在只講一件事：
 *   · 製作中／排隊中：正在做哪個階段（S1–S9 代號照舊）
 *   · 其他：下一步該做什麼（PHASES 的 next，與製作頁、完成通知同一份文字）
 * 都沒有就不畫（「成品完成」不需要第二行）。 */
function statusLine (status, stage, live) {
  const text = live
    ? (stage ? `${status === 'queued' ? '排隊中，從' : '正在'} ${STAGE_LABELS[stage] ?? stage}${status === 'queued' ? ' 開始' : ''}` : '')
    : (PHASES[status]?.next ?? '')
  return text ? `<span class="st-line">${esc(text)}</span>` : ''
}

/** 「進度」欄。★做到預覽、做到成品講出來，不要只給百分比★（2026-10-12）
 *  百分比是「完成幾個階段」：停在預覽後改過樣式的歌是 6/9＝67%，看起來像卡在
 *  一半，其實預覽早就好了、只差按「產生成品」。製作中與做到一半的才用進度條。 */
function progressCell (status, pct, live) {
  const step = (ok, label) => `<span class="step${ok ? ' ok' : ''}">${label} ${ok ? '✓' : '—'}</span>`
  if (!live && status === 'preview') return step(true, '預覽') + step(false, '成品')
  if (!live && status === 'done') return step(true, '成品')
  if (!live && status === 'stale') return step(true, '成品') + '<span class="step warn">要更新</span>'
  return `<div class="bar"><i style="width:${pct}%"></i></div><span class="hint">${pct}%</span>`
}

/** 狀態改變時唸出來（2026-10-16 harden）：比對每首歌上一次的狀態，有變的寫進 #qLive。
 *  ★第一次畫表不唸★ 一打開頁面就把整張表唸一遍只是噪音。 */
const lastStatus = new Map()
let announcedOnce = false
function announceChanges (rows) {
  const msgs = []
  for (const r of rows) {
    const id = r.job?.song_id ?? r.ticket?.ticket_id
    if (!id) continue
    const st = statusOf(r)
    const word = ROW_WORD[st] ?? st
    if (announcedOnce && lastStatus.get(id) !== word) {
      msgs.push(`${r.job?.title ?? r.job?.song_id ?? '新工作'}：${word}`)
    }
    lastStatus.set(id, word)
  }
  announcedOnce = true
  if (msgs.length) $('#qLive').textContent = msgs.join('；')
}

// 每一首上一次的狀態：徽章「換狀態」時亮燈用（common.js 的 chipMotion，2026-10-17）
const chipMemo = new Map()

// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 逐列差異更新，不整表重畫 ★★（2026-10-17，impeccable optimize）    ║
// ║                                                                      ║
// ║ 原本每次更新都 innerHTML = '' 再整表重建，兩個問題（audit 實測）：     ║
// ║   ① 鍵盤焦點掉回 body —— 焦點停在「產生成品」時來一則進度，按鈕就沒了  ║
// ║   ② 成本跟歌曲數成正比：排 50 首時，每則進度都重建 50 列              ║
// ║ 現在每一列用 key（song_id，還沒有的用票號）記住自己的 <tr> 與上次的    ║
// ║ HTML：內容沒變就完全不碰，變了只換那一列；順序變了才搬動。             ║
// ║ 換掉的那一列如果正好有焦點，換完把焦點放回同一顆按鈕（data-act／勾選框）。║
// ║ 點擊與勾選都用 #jobRows 上的事件委派，不用逐列重綁。                    ║
// ╚══════════════════════════════════════════════════════════════════════╝
const rowEls = new Map()        // key → <tr>（tr._html 是上次寫進去的內容）

/** 焦點所在的元素在「同一列重畫後」要怎麼找回來。找不到規則就回 null（不還原）。 */
function focusKey (el) {
  if (el.dataset?.act) return `[data-act="${el.dataset.act}"]`
  if (el.classList?.contains('q-pick')) return '.q-pick'
  const href = el.getAttribute?.('href')
  return href ? `a[href="${CSS.escape(href)}"]` : null
}

function renderTable () {
  const rows = buildRows()
  announceChanges(rows)
  const box = $('#jobRows')
  $('#rowCount').textContent = rows.length ? `共 ${rows.length} 筆` : ''
  $('#tblEmpty').classList.toggle('hidden', rows.length > 0)
  if (!rows.length) {
    box.innerHTML = ''; rowEls.clear()
    $('#tblEmpty').textContent = '還沒有任何工作。到製作頁加一首吧。'
    renderSelBar()
    return
  }
  // 重畫前記下焦點在哪一列的哪一顆
  const fa = document.activeElement
  const ftr = fa && fa !== box && box.contains(fa) ? fa.closest('tr') : null
  const fRow = ftr?.dataset.key
  const fSel = ftr ? focusKey(fa) : null
  const seen = new Set()
  let prev = null

  for (const r of rows) {
    const j = r.job
    const t = r.ticket
    const status = statusOf(r)
    const pct = t && isLive(t) ? Math.round(t.percent ?? 0) : (j?.progress ?? 0)
    const stage = (t && isLive(t) ? t.stage : nextStage(j)) || ''
    const elapsed = t?.elapsed_s ? fmtDuration(t.elapsed_s)
      : (totalElapsed(j) ? fmtDuration(totalElapsed(j)) : '')
    const name = j?.title || sourceLabel(t?.input_ref) || t?.song_id || '—'

    // 狀態真的變了才動（重畫不重播；做完成「預覽好了／成品完成」時亮燈）
    const mo = chipMotion(chipMemo, j?.song_id ?? t?.ticket_id ?? name, status)

    const key = j?.song_id ? `s:${j.song_id}` : `t:${t?.ticket_id}`
    let tr = rowEls.get(key)
    if (!tr) { tr = document.createElement('tr'); tr.dataset.key = key; rowEls.set(key, tr) }
    seen.add(key)
    // 值沒變就不寫（寫同樣的值也會觸發一次屬性變動）
    const song = j?.song_id ?? '', tid = t?.ticket_id ?? ''
    if (tr.dataset.song !== song) tr.dataset.song = song
    if (tr.dataset.ticket !== tid) tr.dataset.ticket = tid
    // 勾選欄：只有磁碟上有工作區的列才能選（剛送出、還不知道是哪一首的票沒有東西可刪）。
    //   製作中的照樣選得起來 —— 後端會跳過它並在對話框裡點名（與製作頁同一個規則）
    const pick = j ? `<input type="checkbox" class="q-pick" data-song="${esc(j.song_id)}"`
      + `${S.chosen.has(j.song_id) ? ' checked' : ''} aria-label="選取 ${esc(name)}">` : ''
    tr.classList.toggle('chosen', !!j && S.chosen.has(j.song_id))
    const html =
      `<td class="pick-col">${pick}</td>`
      + `<td class="nm" title="${esc(j?.song_id ?? name)}">${esc(name)}</td>`
      + `<td>${esc(j?.artist ?? '')}</td>`
      + `<td>${esc(MODE_LABEL[j?.mode] ?? MODE_LABEL[t?.mode] ?? t?.mode ?? '')}</td>`
      + `<td>${(p => esc(PROFILE_LABEL[p] ?? p ?? ''))(j?.profile ?? t?.profile)}</td>`
      + `<td>${progressCell(status, pct, t && isLive(t))}</td>`
      + `<td class="hint">${elapsed}</td>`
      + `<td><span class="pill ${PHASES[status]?.cls ?? status}${mo.cls}"${mo.style}`
        + ` title="${esc(PHASES[status]?.next ?? '')}">${ROW_WORD[status] ?? status}</span>`
        + `${statusLine(status, stage, t && isLive(t))}</td>`
      + `<td>${qualityCell(j)}</td>`
      + `<td class="acts">${rowActions(r, status)}</td>`
    if (tr._html !== html) { tr.innerHTML = html; tr._html = html }      // 沒變就不碰
    // 順序：只有不在該在的位置時才搬
    const want = prev ? prev.nextSibling : box.firstChild
    if (want !== tr) box.insertBefore(tr, want)
    prev = tr
  }
  for (const [k, tr] of rowEls) if (!seen.has(k)) { tr.remove(); rowEls.delete(k) }
  // 焦點那顆按鈕被換掉了 → 放回同一列的同一顆（那顆不見了就算了，不硬搶焦點）
  if (fRow && fSel && !box.contains(fa)) rowEls.get(fRow)?.querySelector(fSel)?.focus()
  renderSelBar()
}

/* ── 多選刪除（2026-10-15）──────────────────────────────────────────────── */
function renderSelBar () {
  // 已經不在清單上的（被刪了、或換了一批）從勾選裡拿掉，數字才不會多算
  const present = new Set(S.jobs.map(j => j.song_id))
  for (const id of [...S.chosen]) if (!present.has(id)) S.chosen.delete(id)
  const n = S.chosen.size
  $('#qSelBar').classList.toggle('hidden', !n)
  $('#qSelCount').textContent = `已選 ${n} 個工作區`
  const all = $('#qPickAll')
  all.checked = n > 0 && n === present.size
  all.indeterminate = n > 0 && n < present.size
}

/** 叫出共用的刪除確認對話框；刪完重新整理清單。 */
function askDelete (songIds) {
  const jobs = songIds.map(id => S.jobs.find(j => j.song_id === id) ?? { song_id: id })
  return askDeleteJobs(jobs, {
    afterDelete: async r => {
      for (const x of r.results ?? []) if (x.ok) S.chosen.delete(x.song_id)
      await refresh()
    },
  })
}

function wireSelection () {
  $('#jobRows').addEventListener('change', ev => {
    const cb = ev.target.closest('.q-pick')
    if (!cb) return
    cb.checked ? S.chosen.add(cb.dataset.song) : S.chosen.delete(cb.dataset.song)
    cb.closest('tr').classList.toggle('chosen', cb.checked)
    renderSelBar()
  })
  // ★全選的範圍＝表上看得到、有工作區的列★（與製作頁 visibleJobs 同一個道理：
  //   不可以選到使用者沒看到的東西）
  $('#qPickAll').addEventListener('change', ev => {
    const ids = [...document.querySelectorAll('#jobRows .q-pick')].map(c => c.dataset.song)
    if (ev.target.checked) ids.forEach(id => S.chosen.add(id)); else S.chosen.clear()
    renderTable()
  })
  $('#qSelClear').onclick = () => { S.chosen.clear(); renderTable() }
  $('#qSelDelete').onclick = () => askDelete([...S.chosen])
}

/* 「品質」欄（2026-10-11）：還有幾處待確認。
 *
 * ★數字與字幕時間軸頁的「◀ k／N ▶」相同★ 後端用同一個判準從目前的 lyrics.json
 *   現算（app/core/quality.py），修好、鎖定過的就不算 —— 點進去按 ▶ 剛好跳這麼多次。
 * ★有待確認的直接連到時間軸頁★ 看到數字的下一步就是去修，不必再找按鈕。
 * 沒對齊過（模式一、還沒跑到 S6）顯示「—」。 */
function qualityCell (j) {
  const q = j?.quality
  if (!q) return '<span class="hint">—</span>'
  if (!q.issues) return '<span class="q-ok" title="沒有待確認的地方">✓</span>'
  const href = `/timeline.html?song=${encodeURIComponent(j.song_id)}`
  // 看過幾行（整行鎖定＝在時間軸頁按過「標為看過」，2026-10-12）—— 看得出這首檢查到哪裡
  const seen = q.lines ? `<span class="hint" style="display:block">看過 ${q.reviewed_lines ?? 0}／${q.lines} 行</span>` : ''
  // ★以「行」計★（2026-10-23 critique P1）原本「待確認 53 處」—— 一行裡五個紅框算五處，35 行的歌寫 53 處，
  //   看起來像做壞了。改成「建議聽 9／35 行」，講的是要做的事；有人聲卻沒字幕的洞不屬於任何一行，另外寫。
  //   細項（信心度低幾段、字擠在一起幾行…）在滑鼠停留的說明裡。數字怎麼看寫在表格上方那一行（#qualityNote）
  const n = q.issue_lines ?? q.issues
  const label = n ? `建議聽 ${n}／${q.lines} 行` : ''
  const holes = q.holes ? `${n ? '，' : ''}${q.holes} 處有人聲沒字幕` : ''
  return `<a class="q-warn" href="${href}" title="${esc(q.text)}（點一下到字幕時間軸頁）">`
    + `${label}${holes} →</a>${seen}`
}

// ── 每列操作 ──────────────────────────────────────────────────────────
async function onTableClick (ev) {
  const btn = ev.target.closest('button[data-act]')
  if (!btn) return
  const tr = btn.closest('tr')
  const song = tr.dataset.song
  const ticket = tr.dataset.ticket
  const act = btn.dataset.act
  // ★處理中不用 disabled★（2026-10-20 使用者回報：按下去游標變成 ⛔ 禁止符號）
  //   disabled 的按鈕套 `cursor: not-allowed`，看起來像「不能按」；這裡只是在等回應。
  //   改標成忙碌中（aria-busy＋.busy＝等待游標），處理完之前再按一次直接忽略（防連點）。
  if (btn.classList.contains('busy')) return
  btn.classList.add('busy')
  btn.setAttribute('aria-busy', 'true')
  try {
    if (act === 'resume') {
      await api(`/api/jobs/${encodeURIComponent(song)}/resume`, { method: 'POST' })
      toast('已排入佇列，會從沒做完的階段接著跑', 'ok')
    } else if (act === 'render') {
      await api(`/api/jobs/${encodeURIComponent(song)}/render`, { method: 'POST' })
      toast('已排入重新壓制', 'ok')
    } else if (act === 'final') {
      // 與樣式設定頁、製作頁的「產生成品」同一個端點（final：關掉停在預覽再壓）
      await api(`/api/jobs/${encodeURIComponent(song)}/render`, { method: 'POST', body: { final: true } })
      toast('已排入產生成品', 'ok')
    } else if (act === 'reveal') {
      await api('/api/reveal', { method: 'POST', body: { song_id: song, what: 'output' } })
      return          // 開資料夾不會改變任何狀態，不用重抓整張清單（原本要多等一次 refresh）
    } else if (act === 'reveal-ws') {
      await api('/api/reveal', { method: 'POST', body: { song_id: song, what: 'workspace' } })
      return
    } else if (act === 'logs') {
      await showLogs(song)
    } else if (act === 'delete') {
      await askDelete([song])
    } else if (act === 'cancel') {
      const r = await api(`/api/tickets/${ticket}/cancel`, { method: 'POST' })
      toast(r.message ?? '已送出取消', 'ok')
    } else if (act === 'drop') {
      await api(`/api/tickets/${ticket}`, { method: 'DELETE' })
    }
    await refresh()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    btn.classList.remove('busy')
    btn.removeAttribute('aria-busy')
  }
}

// ── 失敗詳情／日誌（§7.4）─────────────────────────────────────────────
async function showLogs (songId) {
  const d = await api(`/api/jobs/${encodeURIComponent(songId)}/logs`)
  $('#logTitle').textContent = `工作日誌 — ${songId}`
  S.lastError = d.error || d.stages.filter(s => s.error)
    .map(s => `${s.name}: ${s.error}`).join('\n') || '（沒有錯誤訊息）'

  const stageRows = d.stages.map(s =>
    `<div class="log-line ${s.status}">`
    + `<b>${esc(STAGE_LABELS[s.name] ?? s.name)}</b>`
    + `<span class="hint"><span>${esc(STAGE_WORD[s.status] ?? s.status)}</span>${s.elapsed_s ? ` · ${s.elapsed_s.toFixed(1)}s` : ''}</span>`
    + (s.error ? `<div class="hint err">${esc(s.error)}</div>` : '')
    + '</div>').join('')

  // ── 總耗時（2026-10-11 使用者要求）── 後端算好（routes/jobs.py 的 job_logs），
  //   ★是各階段處理時間的加總★ 不含排隊、停在預覽等你調、打點這些「等人」的時間。
  //   還有階段沒做完時講明是「目前累計」，免得以為整首就花這麼久。
  const done = !d.unfinished?.length
  const totalRow =
    `<div class="log-line total"><b>總耗時</b>`
    + `<span><b>${fmtDuration(d.total_s)}</b>`
    + `<span class="hint">${done
        ? (d.finished_at ? `　完成於 ${fmtWhen(d.finished_at)}` : '')
        : `　目前累計（還有 ${d.unfinished.length} 個階段沒做）`}</span></span>`
    + `<div class="hint">各階段處理時間相加，不含排隊與停在預覽、打點等你操作的時間；`
    + `重做過的階段只算最近那一次。</div>`
    + '</div>'

  $('#logBody').innerHTML =
    stageRows
    + totalRow
    + (d.warnings?.length
        ? `<div class="log-sep">警告</div>`
          + d.warnings.map(w => `<div class="hint warn">${fmtWarning(w)}</div>`).join('')
        : '')
    + (d.failures?.length
        ? `<div class="log-sep">命令列失敗紀錄（logs/failures.jsonl）</div>`
          + d.failures.map(f =>
              `<div class="hint">${esc(f.time)}　${esc(f.error)}</div>`).join('')
        : '')
    + `<div class="log-sep">路徑</div>`
    + `<div class="hint">工作區　${esc(d.work_dir)}</div>`
    + (d.output ? `<div class="hint">成品　　${esc(d.output)}</div>` : '')
  $('#logDlg').showModal()
}

// ── 批次控制 ──────────────────────────────────────────────────────────
async function onPause () {
  try {
    await api(`/api/queue/${S.paused ? 'resume' : 'pause'}`, { method: 'POST' })
    await refresh()
    toast(S.paused ? '已暫停佇列' : '已繼續', 'ok')
  } catch (e) { toast(e.message, 'err') }
}

/** 🧹 清除已完成 —— 先列出會移除哪幾筆再確認。
 *
 * ★它旁邊三個按鈕都會刪檔案，只有這個不會★ 四顆長得一模一樣、又排在
 *   同一排，唯獨這顆按下去立刻執行、沒有任何確認 —— 使用者無從分辨自己
 *   按到的是哪一種。所以這裡也走同一個對話框，並在警告區明講「不刪檔案」，
 *   把「這顆比較安全」這件事講出來，而不是靠使用者自己記得。
 */
function askClearFinished () {
  const FINISHED = ['done', 'failed', 'cancelled']      // 與 worker.clear_finished() 同一組
  const gone = S.tickets.filter(t => FINISHED.includes(t.status))

  // ★沒有東西可清就不開對話框★（2026-09-23 使用者回報）
  //   舊版照樣開，裡面只有一顆反灰的「確定清理」加一顆「取消」——
  //   反灰的那顆按了本來就不會動，看起來跟壞掉一模一樣。
  //   ★要講清楚這顆只管佇列紀錄★ 使用者按它的當下，下方工作清單正列著
  //   一首「完成」的歌；只說「沒有已完成的」會讓人以為那首沒被算到。
  if (!gone.length) {
    toast('佇列裡沒有已結束的工作紀錄。這顆只清上方的佇列紀錄，'
          + '不會動下方工作清單的工作區。', 'ok')
    return
  }

  $('#cleanTitle').textContent = '清除已完成的佇列紀錄'
  $('#cleanSummary').textContent =
    `共 ${gone.length} 筆（完成／失敗／已取消）會從佇列清單移除`
  $('#cleanBody').innerHTML = gone.slice(0, 100).map(t => {
    const j = S.jobs.find(x => x.song_id === t.song_id)
    const nm = j?.title || sourceLabel(t.input_ref) || t.song_id || '—'
    return `<div class="hint">${esc(nm)}　${STATUS_WORD[t.status] ?? t.status}</div>`
  }).join('')
    + (gone.length > 100
        ? `<div class="hint">…另外 ${gone.length - 100} 筆（只列前 100）</div>` : '')
  // ★這則警告要自己設★ 對話框是共用的，上一次開的人可能留下別的文字
  $('#cleanWarn').textContent =
    '只移除佇列清單上的紀錄，工作區與成品檔案都會保留。'
  $('#cleanWarn').classList.remove('hidden')
  $('#cleanConfirm').disabled = false
  openConfirm({ kind: 'clearFinished' })
}

/** 確認對話框。★設定頁也有一份★ 它處理的是硬碟清理／刪模型／刪 API，
 *  這裡只管「清除已完成的佇列紀錄」—— 兩頁各自只留自己用得到的分支，
 *  免得拆頁之後還要跨頁共用一份 switch。 */
function openConfirm (action) {
  S.pendingAction = action
  $('#cleanDlg').showModal()
  $('#cleanCancel').focus()      // ★焦點不要落在「確定」上★ 一個 Enter 就刪了
}

async function doConfirm () {
  const act = S.pendingAction
  $('#cleanDlg').close()
  S.pendingAction = null
  if (act?.kind === 'clearFinished') await onClearFinished()
}

async function onClearFinished () {
  try {
    const r = await api('/api/queue/clear-finished', { method: 'POST' })
    await refresh()
    toast(r.removed ? `已移除 ${r.removed} 筆已完成的紀錄` : '沒有已完成的紀錄', 'ok')
  } catch (e) { toast(e.message, 'err') }
}

async function onRetryFailed () {
  try {
    const r = await api('/api/queue/retry-failed', { method: 'POST' })
    await refresh()
    toast(r.count ? `已重新排入 ${r.count} 筆` : '沒有失敗的工作', 'ok')
  } catch (e) { toast(e.message, 'err') }
}

// ── 載入與即時更新 ────────────────────────────────────────────────────
async function refresh () {
  const [q, j] = await Promise.all([api('/api/queue'), api('/api/jobs')])
  S.tickets = q.tickets ?? []
  S.counts = q.counts ?? {}
  S.paused = !!q.paused
  S.policy = q.policy
  S.jobs = j.jobs ?? []
  renderUnreadable($('#unreadableRow'), j.unreadable)
  renderStats()
  renderTable()
}

function connectWs () {
  // 斷線自動重連（與製作頁同一套寫法）
  const connect = () => {
    const ws = new WebSocket(`ws://${location.host}/ws/queue`)
    ws.onmessage = e => {
      const m = JSON.parse(e.data)
      // ★進度事件只改那一張票，不去拉 API★（2026-10-17 optimize）
      //   進度很密集（ffmpeg 每前進 1% 一則、0.2 秒一次）。原本每則都重拉 /api/queue＋/api/jobs
      //   （後端每次重掃全部工作區）再整表重畫。現在：同一階段內只更新票上的百分比、重畫有變的
      //   那一列；換階段或還不認得這張票時，才（節流地）重拉一次，把 job.json 的階段狀態帶回來。
      //   其他事件（開始、完成、取消…）照舊馬上重拉 —— 那些才會改到磁碟上的狀態。
      if (m.type === 'stage_progress') {
        const t = S.tickets.find(x => x.ticket_id === m.ticket_id)
        const sameStage = t && t.stage === m.stage && t.song_id === m.song_id
        if (t) Object.assign(t, { stage: m.stage || t.stage, percent: m.percent, message: m.message,
                                  song_id: m.song_id ?? t.song_id })
        if (t) scheduleRender()
        if (!sameStage) scheduleRefresh(400)
      } else scheduleRefresh(0)
    }
    ws.onclose = () => setTimeout(connect, 3000)
  }
  connect()
}

// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 節流，不是防抖 ★★（2026-10-17，impeccable optimize）              ║
// ║                                                                      ║
// ║ 原本每來一則就 clearTimeout 再等 400ms —— 事件間隔小於 400ms 時       ║
// ║ 計時器永遠被重設，整個階段跑完前一次都不更新（audit 實測：每 150ms    ║
// ║ 一則、連續 3 秒，0 次）。現在：已經排了一次就不再排（那一次跑的時候     ║
// ║ 自然拿到最新資料）；兩次之間至少隔 minGap；minGap 為 0 的事件（開始、  ║
// ║ 完成）會把排好的那次提前到馬上。                                       ║
// ╚══════════════════════════════════════════════════════════════════════╝
let refreshTimer = null
let refreshDue = 0              // 已排的那一次預計何時跑
let lastRefresh = 0
function scheduleRefresh (minGap) {
  const due = Math.max(Date.now(), lastRefresh + minGap)
  if (refreshTimer) {
    if (due >= refreshDue) return          // 已經排了更早的一次，它會拿到最新資料
    clearTimeout(refreshTimer)
  }
  refreshDue = due
  refreshTimer = setTimeout(() => {
    refreshTimer = null
    lastRefresh = Date.now()
    refresh().catch(() => {})
  }, due - Date.now())
}

// 只重畫、不拉資料（進度事件用）：同一格畫面內來好幾則只畫一次
let renderQueued = false
function scheduleRender () {
  if (renderQueued) return
  renderQueued = true
  requestAnimationFrame(() => { renderQueued = false; renderTable() })
}

function wireButtons () {
  $('#jobRows').addEventListener('click', onTableClick)
  wireSelection()
  $('#btnPause').onclick = onPause
  $('#btnClear').onclick = askClearFinished
  $('#btnRetry').onclick = onRetryFailed
  // ╔══════════════════════════════════════════════════════════════════════╗
  // ║ ★★ 確認對話框的兩顆按鈕，這一頁要自己綁 ★★（2026-09-23 補回）       ║
  // ║                                                                      ║
  // ║ 2026-09-14 拆出設定頁時，這兩行跟著整段搬去 settings.js，這一頁只留  ║
  // ║ 下 openConfirm／doConfirm —— 對話框開得起來、按鈕卻一顆都不會動，    ║
  // ║ 只能按 Esc 關掉。doConfirm 從那天起就沒有任何人呼叫。               ║
  // ║ `scripts/test_dialog_wiring.py` 會逐頁檢查對話框裡的每顆按鈕。       ║
  // ╚══════════════════════════════════════════════════════════════════════╝
  $('#cleanCancel').onclick = () => { $('#cleanDlg').close(); S.pendingAction = null }
  $('#cleanConfirm').onclick = doConfirm
  $('#logClose').onclick = () => $('#logDlg').close()
  $('#logCopy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(S.lastError)
      toast('已複製錯誤訊息', 'ok')
    } catch { toast('複製失敗，請手動選取', 'err') }
  }
}

async function init () {
  initTheme()
  initIconLabels()   // 只有圖示的按鈕補上無障礙名稱（取自 title）
  initJobWatch()
  wireButtons()
  try { await refresh() } catch (e) { toast(`載入失敗：${e.message}`, 'err') }
  // 伺服器重開前沒做完的歌（見 common.js）；接著做之後佇列有新票，重整一次
  initRestoreBanner()
  document.addEventListener('queue-restore-done', () => scheduleRefresh(0))
  connectWs()
  maybeAutoTour('queue')
}

init()
