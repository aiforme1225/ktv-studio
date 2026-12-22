/* 歌曲工作台：頁首換歌、兩頁切換、選歌清單（2026-10-12，規格書 §7.3）
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 為什麼要有這支 ★★                                                ║
 * ║                                                                      ║
 * ║ 樣式設定頁與字幕時間軸頁都是「針對某一首歌」在調。改版前想換一首：    ║
 * ║   頁面上沒有換歌的地方 → 點導覽列 → 一張只有歌名的清單（看不到哪首    ║
 * ║   預覽好了、還有幾處待確認）→ 點了整頁重載、播放位置歸零。            ║
 * ║ 現在：                                                               ║
 * ║   · 頁首的歌名就是換歌選單，每首附狀態與待確認數，點了直接換過去      ║
 * ║   · 「🎨 樣式設定｜⏱ 字幕時間軸」一組切換，換頁時帶著播放位置（&t=）  ║
 * ║   · 從導覽列點進來（沒指定哪首歌）直接開上次那首                      ║
 * ║   · 真的要看清單時（第一次用、上次那首被刪了），清單有狀態與搜尋      ║
 * ╚══════════════════════════════════════════════════════════════════════╝
 *
 * 狀態文字讀 common.js 的 PHASES（與批次佇列頁、製作頁同一份）；判準在後端
 * jobstore.phase_of。「上次那首」只記在這個瀏覽器（localStorage）。
 */
import { $, $$, PHASES, api, esc, fmtWhen } from '/static/common.js'
import { leaveTo } from '/static/editor-save.js'
import { S, isTimeline } from '/static/editor-state.js'
import { seekToMs, videoMetadataReady } from '/static/editor-preview.js'

const LAST_KEY = 'ktv-last-song'
const SEARCH_MIN = 7            // 超過這麼多首才放搜尋框（三五首時搜尋框只是多一行）

/** 記下這個瀏覽器最後打開的那首。 */
function rememberSong (id) {
  try { localStorage.setItem(LAST_KEY, id) } catch { /* 隱私模式等：不記就算了 */ }
}

/** 從導覽列進來、網址沒帶 ?song= 時：上次那首還在（而且有歌詞）就直接開它。
 *  回傳 song_id，或 null（第一次用、上次那首被刪了 → 照舊顯示選歌清單）。
 *  ★網址補上 ?song=★（replaceState，不多一筆上一頁）—— 重新整理、跨頁連結都靠它。 */
async function resolveLastSong () {
  let last = null
  try { last = localStorage.getItem(LAST_KEY) } catch { return null }
  if (!last) return null
  try {
    const { jobs } = await api('/api/jobs')
    if (!jobs.some(j => j.song_id === last && j.has_lyrics)) return null
  } catch { return null }
  const u = new URL(location.href)
  u.searchParams.set('song', last)
  history.replaceState(null, '', u)
  return last
}

/** 一首歌的列（換歌選單與選歌清單共用）。 */
function songRowHtml (j, current) {
  const ph = PHASES[j.phase]
  const chip = j.running
    ? '<span class="phase-chip running">● 製作中</span>'
    : ph ? `<span class="phase-chip ${ph.cls}" title="${esc(ph.next)}">${ph.word}</span>` : ''
  const q = j.quality
  const qual = !q ? '<span class="hint">—</span>'
    // 以「行」講（2026-10-23 critique P1，與批次佇列、時間軸工具列同一個數字）
    : q.issues ? `<span class="sm-q warn" title="${esc(q.text)}">${q.issue_lines ? `聽 ${q.issue_lines} 行` : `待確認 ${q.issues}`}</span>`
      : '<span class="sm-q ok" title="沒有待確認的地方">✓</span>'
  return `<button type="button" class="sm-item${current ? ' cur' : ''}" data-song="${esc(j.song_id)}"`
    + `${current ? ' aria-current="true"' : ''} role="option">`
    + `<span class="sm-name">${esc(j.title)}${j.artist ? `<span class="hint"> · ${esc(j.artist)}</span>` : ''}</span>`
    + chip + qual
    + `<span class="hint sm-when">${fmtWhen(j.updated_at)}</span></button>`
}

/** 依搜尋字過濾（歌名、歌手、song_id，不分大小寫）。 */
function matches (j, q) {
  if (!q) return true
  const s = `${j.title} ${j.artist} ${j.song_id}`.toLowerCase()
  return q.toLowerCase().split(/\s+/).filter(Boolean).every(w => s.includes(w))
}

/** 畫一份清單到 box：搜尋框（首數多時）＋每首一列。點了就換到那首（同一頁）。 */
function renderList (box, jobs, { current = null, onPick }) {
  box.innerHTML = (jobs.length >= SEARCH_MIN
    ? '<input type="search" class="sm-search" placeholder="搜尋歌名或歌手" aria-label="搜尋歌名或歌手">' : '')
    + '<div class="sm-list" role="listbox"></div>'
  const list = box.querySelector('.sm-list')
  const draw = (q = '') => {
    const hit = jobs.filter(j => matches(j, q))
    list.innerHTML = hit.length ? hit.map(j => songRowHtml(j, j.song_id === current)).join('')
      : '<p class="hint" style="margin:8px 12px">沒有符合的歌。</p>'
  }
  draw()
  box.querySelector('.sm-search')?.addEventListener('input', e => draw(e.target.value.trim()))
  list.addEventListener('click', e => {
    const b = e.target.closest('.sm-item')
    if (b) onPick(b.dataset.song)
  })
}

const goSong = id => leaveTo(`${location.pathname}?song=${encodeURIComponent(id)}`)

/** 選歌清單（網址沒有 ?song=、也沒有上次那首時）。 */
async function renderPickList (jobs) {
  const withLyrics = jobs.filter(j => j.has_lyrics)
  if (!withLyrics.length) {
    $('#pickHint').textContent = '目前沒有任何工作區有歌詞資料。先到製作頁做一首模式二的歌吧。'
    $('#pickList').innerHTML = ''
    return
  }
  $('#pickHint').textContent = `共 ${withLyrics.length} 首可以調整：`
  renderList($('#pickList'), withLyrics, { onPick: goSong })
}

/** 頁首：換歌選單＋兩頁切換。loadSong() 拿到工作清單之後呼叫。 */
function initSongBar (jobs) {
  rememberSong(S.songId)
  const btn = $('#songSwitch')
  const menu = $('#songMenu')
  if (!btn || !menu) return
  const withLyrics = jobs.filter(j => j.has_lyrics)
  const open = on => {
    menu.classList.toggle('hidden', !on)
    btn.setAttribute('aria-expanded', String(on))
    if (on) {
      renderList(menu, withLyrics, { current: S.songId, onPick: id => { open(false); if (id !== S.songId) goSong(id) } })
      ;(menu.querySelector('.sm-search') || menu.querySelector('.sm-item.cur') || menu.querySelector('.sm-item'))?.focus()
    }
  }
  btn.onclick = e => { e.stopPropagation(); open(menu.classList.contains('hidden')) }
  document.addEventListener('click', e => {
    if (!menu.classList.contains('hidden') && !menu.contains(e.target)) open(false)
  })
  menu.addEventListener('keydown', e => {
    // ★選單裡的按鍵不要傳到頁面★ 空白鍵是播放／暫停、方向鍵是推字的快捷鍵
    e.stopPropagation()
    if (e.key === 'Escape') { open(false); btn.focus(); return }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault()
      const items = $$('.sm-item', menu)
      const i = items.indexOf(document.activeElement)
      const n = e.key === 'ArrowDown' ? Math.min(i + 1, items.length - 1) : Math.max(i - 1, 0)
      items[i < 0 ? 0 : n]?.focus()
    }
  })
}

/** 從另一頁切過來時（網址帶 &t=秒），跳回同一個播放位置。預覽底片載好之後呼叫。
 *
 *  ★樣式設定頁沒帶位置時，停在第一句歌詞★（2026-10-17 再評估）原本停在 00:00 —— 多半是前奏，
 *  預覽裡一個字都沒有，在「調字幕樣式」的頁面卻看不到字幕，新手以為壞了。
 *  字幕時間軸頁照舊從頭（那一頁是要從頭聽著對時間的）。 */
async function restorePlayhead () {
  const t = Number(new URLSearchParams(location.search).get('t'))
  let ms = t > 0 ? t * 1000 : null
  if (ms == null && !isTimeline) {
    const first = (S.doc?.lines ?? []).flatMap(l => l.words ?? []).find(w => w.start_ms != null)
    if (first) ms = first.start_ms + 300          // 進到第一個字裡面一點，畫面上已經有字
  }
  if (ms == null) return
  if (await videoMetadataReady($('#video'), 15000)) seekToMs(ms)
}

export { initSongBar, renderPickList, resolveLastSong, restorePlayhead }
