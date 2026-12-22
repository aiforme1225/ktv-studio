/* 初次使用導覽：畫面變暗、一次亮出一個地方、旁邊說明（2026-10-23 使用者看過三種示意圖選 C）
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 怎麼運作 ★★                                                          ║
 * ║                                                                          ║
 * ║ · 每一頁第一次打開時自動跑一次（maybeAutoTour）；看完或按「略過」就記住， ║
 * ║   之後不再自己跳出。設定頁「使用導覽」可以全部重看（resetTours）。        ║
 * ║ · 步驟寫在下面的 TOURS（★五頁的內容只在這一份★）。目標找不到或沒顯示    ║
 * ║   （例如還沒做過歌、工作區清單是空的）就自動跳過那一步，不會亮一塊空白。  ║
 * ║ · 只是「告訴你東西在哪、做什麼」—— 亮起來的地方不能點（蓋一層透明擋板）， ║
 * ║   免得導覽還開著就誤觸開始製作；按「完成」之後一切照常。                  ║
 * ║ · 鍵盤：→／Enter 下一個、← 上一個、Esc 略過。焦點放在「下一個」，關掉後  ║
 * ║   還給原本的元素。                                                        ║
 * ║                                                                          ║
 * ║ ★「看過了」記在這台瀏覽器（localStorage）★ 只是個人便利：清掉瀏覽器資料  ║
 * ║   就再跑一次，不影響任何製作。讀不到 localStorage 時當作看過（不打擾）。  ║
 * ║                                                                          ║
 * ║ ★自動化測試不自動跳出★ headless Chrome 的 user agent 帶 HeadlessChrome；   ║
 * ║   測試全靠點按鈕驗功能，蓋一層導覽會讓它們全部點不到。要看導覽本身就在    ║
 * ║   網址加 ?tour=1（強制跑一次）。                                           ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */

const KEY = page => `ktv.tour.${page}.seen`
const PAGES = ['index', 'style', 'timeline', 'queue', 'settings']

/* 每一步：sel＝要亮的元素；card＝改亮它所在的整張卡片（.card／details）；title＋text＝說明。
 * ★文字講「這裡做什麼」，不講技術名詞★（PRODUCT.md：一般使用者不懂 S1–S9、CTC、ASS） */
const TOURS = {
  index: [
    { sel: '#envLine', title: '缺東西會在這裡提醒',
      text: '這台電腦還少了製作需要的程式或 AI 模型。點這一行到設定頁按「全部補齊」，裝好就不會再出現。' },
    { sel: '.topbar nav', title: '五個頁面',
      text: '製作 → 做好之後到「樣式設定」調字幕外觀、到「字幕時間軸」對時間。「批次佇列」看所有歌的進度，「設定」裝環境與模型。' },
    { sel: '#mode', card: true, title: '① 選製作方式',
      text: '原片已經有歌詞就選「極速雙音軌」（只做伴奏）；要逐字變色的 KTV 字幕選「完整 KTV」。' },
    { sel: '#pickFiles', card: true, title: '② 選歌',
      text: '選音樂檔、影片檔，或貼一個 YouTube 連結。一次選很多首就會排隊一首一首做。' },
    { sel: '#cardLyrics', title: '③ 歌詞',
      text: '預設會自動上網找歌詞；找不到或想用自己的，可以貼上或選歌詞檔。' },
    { sel: '#themes', card: true, title: '④ 字幕樣式',
      text: '先挑一個喜歡的就好。顏色、字型、位置做完之後到「樣式設定」頁一邊看預覽一邊調。' },
    { sel: '#advGroup', title: '進階設定（可以不管）',
      text: '運算裝置、AI 模型、輸出格式都有預設值，一般不用動。' },
    { sel: '#start', title: '⑤ 開始製作',
      text: '按下去就開始。一首歌要幾分鐘到幾十分鐘，可以去做別的事 —— 做完分頁標題會顯示，也可以開桌面通知。' },
    { sel: '#jobList', card: true, title: '做過的歌都在這裡',
      text: '點一首可以把它的設定帶回上面；也能從這裡前往樣式設定、字幕時間軸，或打開成品資料夾。' },
  ],
  style: [
    { sel: '#songSwitch', title: '正在調哪一首',
      text: '點這裡換歌。樣式設定與字幕時間軸兩頁看的是同一首。' },
    { sel: '#secNav', title: '區塊目錄',
      text: '主題、文字、顏色、位置、背景、資訊卡…… 點一下跳過去，不用一路捲。' },
    { sel: '#stage', title: '預覽就是成品',
      text: '左邊每改一項，這裡馬上看到；成品用的是同一份字幕，看到什麼就做出什麼。' },
    { sel: '#styleSaveAsBtn', title: '存成主題',
      text: '調好的樣子可以存起來，下一首在製作頁直接選它。' },
    { sel: '#applyRender', title: '產生成品',
      text: '滿意了按這裡壓出影片（不必重跑 AI）。做好的檔案在「輸出」資料夾。' },
  ],
  timeline: [
    { sel: '#lineList', card: true, title: '歌詞行',
      text: '點一行跳到那裡播放；雙擊改字；右鍵標男聲／女聲或刪除。AI 沒把握的行會寫「待聽 N 字」，聽過沒問題就按「標為看過」。' },
    { sel: '#qcStart', title: '快速檢查',
      text: '一行一行自動播，播完一行就停，按 Enter 標看過並跳下一行 —— 最省時間的檢查方式。' },
    { sel: '#tlScroll', title: '時間軸',
      text: '每個字是一塊：① 點一下選取（Ctrl＋點可以多選）② 拖曳方塊或邊緣、或用工具列的 ◀ ▶ 微調時間 '
        + '③ 按「▶ 試聽」聽那幾個字對不對。紅框是 AI 沒把握的字。' },
    { sel: '#issueNext', closest: '.tl-grp', title: '跳到下一個待確認',
      text: '有問題的地方排成一串，按箭頭一個一個跳過去看。數字越修越少，修完就是 0。' },
    { sel: '#modeTap', title: '打點模式',
      text: '對得太亂時可以改用打點：邊聽邊按空白鍵，每按一下就是一句的開頭，AI 再照你的節奏重新對。' },
    { sel: '#undoBtn', title: '改錯了就復原',
      text: '任何修改都可以復原（也可以按 Ctrl＋Z）。改動會自動存檔。' },
    { sel: '#applyRender', title: '產生成品',
      text: '字幕都對了就按這裡壓出影片。' },
  ],
  queue: [
    { sel: '#btnPause', closest: '.row', title: '整個佇列的控制',
      text: '暫停、清掉做完的、把失敗的全部重試一次。' },
    { sel: '#jobTable', title: '每一首的狀態',
      text: '「狀態」看做到哪一步、下一步要你做什麼；「品質」是還有幾處待確認；最右邊可以直接前往樣式、時間軸或打開成品。' },
  ],
  settings: [
    { sel: '#envCheck', title: '環境檢查',
      text: '列出這台電腦缺什麼。按「全部補齊」會依序下載安裝勾選的項目，第一次使用先來這裡。' },
    { sel: '#updCard', title: '版本與更新',
      text: '按「檢查新版」看看有沒有更新，有的話一鍵更新。' },
    { sel: '#secModels', title: 'AI 模型',
      text: '各種模型的下載狀態與佔用空間；不需要的可以刪掉。' },
    { sel: '#tourReset', card: true, title: '想再看一次導覽',
      text: '按這裡，五個頁面的導覽都會在下次打開時再跑一次。' },
  ],
}


/** 目標元素（找不到或沒顯示回 null）。card／closest：改亮外面那一層。 */
function targetOf (step) {
  let el = document.querySelector(step.sel)
  if (!el) return null
  if (step.card) el = el.closest('.card, details.adv-group, details') || el
  else if (step.closest) el = el.closest(step.closest) || el
  if (el.closest('.hidden') || getComputedStyle(el).visibility === 'hidden') return null
  const r = el.getBoundingClientRect()
  return r.width > 0 && r.height > 0 ? el : null
}

function seen (page) {
  try { return localStorage.getItem(KEY(page)) === '1' } catch { return true }   // 讀不到就不打擾
}

function markSeen (page) {
  try { localStorage.setItem(KEY(page), '1') } catch { /* 存不了就下次再跑一次 */ }
}

/** 設定頁「重新看導覽」：清掉五頁的「看過了」。 */
export function resetTours () {
  for (const p of PAGES) {
    try { localStorage.removeItem(KEY(p)) } catch { /* 無妨 */ }
  }
}


let active = null      // 正在跑的導覽：{page, steps, i, els, prevFocus}

/** 跑一次某頁的導覽。只留找得到的步驟；一個都沒有就不跑。 */
export function startTour (page) {
  if (active) return
  const steps = (TOURS[page] || []).filter(s => targetOf(s))
  if (!steps.length) return
  const block = document.createElement('div')
  block.className = 'tour-block'
  const hole = document.createElement('div')
  hole.className = 'tour-hole'
  const tip = document.createElement('div')
  tip.className = 'tour-tip'
  tip.setAttribute('role', 'dialog')
  tip.setAttribute('aria-modal', 'true')
  tip.setAttribute('aria-labelledby', 'tourTitle')
  tip.setAttribute('aria-describedby', 'tourText')
  tip.innerHTML = '<b id="tourTitle"></b><p id="tourText"></p>'
    + '<div class="tour-foot"><span class="tour-n"></span>'
    + '<span class="tour-btns"><button type="button" class="btn tiny" data-t="skip">略過導覽</button>'
    + '<button type="button" class="btn tiny" data-t="prev">上一個</button>'
    + '<button type="button" class="btn tiny primary" data-t="next">下一個</button></span></div>'
  document.body.append(block, hole, tip)
  // 導覽開著時在 body 標 touring：頁面自己的浮動提示可以靠它先收起來，免得兩個導引同時講話
  document.body.classList.add('touring')
  active = { page, steps, i: 0, els: [block, hole, tip], prevFocus: document.activeElement }
  tip.addEventListener('click', e => {
    const t = e.target.closest('button')?.dataset.t
    if (t === 'next') go(1)
    else if (t === 'prev') go(-1)
    else if (t === 'skip') endTour()
  })
  addEventListener('keydown', onKey, true)
  addEventListener('resize', place)
  addEventListener('scroll', place, true)
  show()
}

/** 頁面第一次打開時自動跑（看過、headless 測試就不跑；?tour=1 強制跑）。
 *  ready：回傳 true 才開始（例如樣式／時間軸頁要等歌載入完）；等不到就算了，下次再說。 */
export function maybeAutoTour (page, { ready = () => true, delay = 700 } = {}) {
  const force = new URLSearchParams(location.search).get('tour') === '1'
  if (!force && (seen(page) || /HeadlessChrome/.test(navigator.userAgent))) return
  const t0 = Date.now()
  const tick = () => {
    if (active || document.hidden) return setTimeout(tick, 1000)
    if (ready()) return startTour(page)
    if (Date.now() - t0 < 20000) setTimeout(tick, 500)
  }
  setTimeout(tick, delay)
}


function go (d) {
  const n = active.i + d
  if (n < 0) return
  if (n >= active.steps.length) { endTour(); return }
  active.i = n
  show()
}

function show () {
  const { steps, i, els: [, , tip] } = active
  const s = steps[i]
  const el = targetOf(s)
  if (!el) {                       // 目標中途消失了（例如清單重畫成空的）→ 跳過這一步
    if (i < steps.length - 1) go(1)
    else endTour()
    return
  }
  tip.querySelector('#tourTitle').textContent = s.title
  tip.querySelector('#tourText').textContent = s.text
  tip.querySelector('.tour-n').textContent = `${i + 1}／${steps.length}`
  tip.querySelector('[data-t="prev"]').disabled = i === 0
  tip.querySelector('[data-t="next"]').textContent = i === steps.length - 1 ? '完成' : '下一個'
  // 捲到看得到的地方（太高的卡片就把頂端捲進來）
  const r = el.getBoundingClientRect()
  if (r.top < 70 || r.bottom > innerHeight - 20) {
    el.scrollIntoView({ block: r.height > innerHeight * 0.6 ? 'start' : 'center', behavior: 'instant' })
  }
  place()
  tip.querySelector('[data-t="next"]').focus()
}

/** 把亮框與說明框放到目標旁邊（捲動、縮放視窗時重算）。 */
function place () {
  if (!active) return
  const [, hole, tip] = active.els
  const el = targetOf(active.steps[active.i])
  if (!el) return
  const pad = 6, top0 = 0
  const r = el.getBoundingClientRect()
  // 亮框夾在畫面內（工作區清單這種很長的卡片，只亮看得到的那段）
  const x = Math.max(4, r.left - pad), y = Math.max(top0 + 4, r.top - pad)
  const w = Math.min(innerWidth - 8, r.right + pad) - x
  const h = Math.min(innerHeight - 8, r.bottom + pad) - y
  Object.assign(hole.style, { left: `${x}px`, top: `${y}px`, width: `${w}px`, height: `${h}px` })
  // 說明框：下面放得下就放下面，否則上面，再不行就疊在亮框裡面靠上
  const tw = Math.min(340, innerWidth - 24)
  tip.style.width = `${tw}px`
  const th = tip.offsetHeight
  let ty = y + h + 10
  if (ty + th > innerHeight - 8) ty = y - th - 10
  if (ty < 8) ty = Math.min(innerHeight - th - 8, y + 12)
  const tx = Math.max(12, Math.min(innerWidth - tw - 12, x))
  Object.assign(tip.style, { left: `${tx}px`, top: `${ty}px` })
}

function onKey (e) {
  if (!active) return
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); endTour() }
  else if (e.key === 'ArrowRight' || (e.key === 'Enter' && !e.target.closest?.('[data-t="skip"], [data-t="prev"]'))) {
    e.preventDefault(); e.stopPropagation(); go(1)
  } else if (e.key === 'ArrowLeft') { e.preventDefault(); e.stopPropagation(); go(-1) }
  else if (e.key === 'Tab') {
    // 焦點只在說明框的三顆按鈕之間轉（aria-modal）
    const bs = [...active.els[2].querySelectorAll('button:not(:disabled)')]
    const k = bs.indexOf(document.activeElement)
    e.preventDefault()
    bs[(k + (e.shiftKey ? bs.length - 1 : 1)) % bs.length]?.focus()
  }
}

function endTour () {
  if (!active) return
  markSeen(active.page)
  removeEventListener('keydown', onKey, true)
  removeEventListener('resize', place)
  removeEventListener('scroll', place, true)
  for (const el of active.els) el.remove()
  document.body.classList.remove('touring')
  const back = active.prevFocus
  active = null
  if (back && document.contains(back)) back.focus?.()
}

export const TOUR_PAGES = PAGES
export { TOURS }
