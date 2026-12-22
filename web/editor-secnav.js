/* 樣式設定頁的區塊目錄（2026-10-12，規格書 §7.3）
 *
 * 左欄有二十幾個設定、五個收合區塊，要找「資訊卡」或「提示燈」得一路往下捲，
 * 收合的還要自己點開。表單頂端放一排目錄（捲動時釘在上面），點了就捲到那一區，
 * 收合的區塊順手打開。
 *
 * ★目錄由頁面上的標記自動產生，不在這裡手寫清單★ 來源有兩種：
 *   · <h3 class="sec-h" data-sec="…">   平鋪的區段（主題、文字、顏色、外觀與位置…）
 *   · <details data-sec="…">            收合的區塊（聲部、原片模糊、背景、資訊卡、提示燈）
 * 加一個區塊只要在 HTML 標上 data-sec，目錄自己會多一顆。
 * 被藏起來的區塊（例如影片來源沒有「背景」）不出現在目錄裡，顯示出來時自動補上。
 */
import { $, $$, prefersReducedMotion } from '/static/common.js'
import { srcText } from '/static/i18n.js'

/** 畫目錄。每次區塊顯示／隱藏有變時重畫。 */
function render (nav) {
  // ★只看區塊自己有沒有被藏★ 不能用 el.closest('.hidden')：這支在 loadSong() 裡跑，
  //   那時整個 #editView 還是 hidden（載入完才顯示），每一區都會被當成看不到（實測目錄全空）
  const targets = $$('.sec-h[data-sec], details[data-sec]')
    .filter(el => !el.classList.contains('hidden'))
  nav.innerHTML = ''
  for (const el of targets) {
    const b = document.createElement('button')
    b.type = 'button'
    b.className = 'sec-chip'
    b.textContent = el.dataset.sec
    b.onclick = () => {
      if (el.tagName === 'DETAILS') el.open = true
      // 捲到那一區；scroll-margin-top（app.css）留出釘住的目錄列與頁首的高度
      el.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth', block: 'start' })
      markActive(nav, el.dataset.sec)
    }
    nav.appendChild(b)
  }
}

function markActive (nav, name) {
  for (const b of nav.querySelectorAll('.sec-chip')) b.classList.toggle('on', srcText(b) === name)   // 比中文原文（英文模式按鈕上是英文）
}

/** 捲動時標出目前看到的是哪一區（最後一個捲過目錄列底下的區塊）。回傳 update，給 render 之後補判一次。 */
function watchScroll (nav) {
  let ticking = false
  const update = () => {
    ticking = false
    // ★目錄列自己看不到時不判斷★（2026-10-16 harden）initSecNav 在 #editView 還藏著時就跑了，
    //   那時每一區的 top 都是 0、全部算「已捲過」，結果一打開頁面就把最後一區「只套用這首歌」
    //   標成目前位置（實心），看起來像一個被選中的設定
    if (!nav.offsetParent) return
    const line = nav.getBoundingClientRect().bottom + 16   // 比 scroll-margin-top（app.css）多留一點
    let cur = null
    for (const el of $$('.sec-h[data-sec], details[data-sec]')) {
      if (el.classList.contains('hidden')) continue
      if (el.getBoundingClientRect().top <= line) cur = el.dataset.sec
    }
    markActive(nav, cur)
  }
  window.addEventListener('scroll', () => {
    if (!ticking) { ticking = true; requestAnimationFrame(update) }
  }, { passive: true })
  update()
  return update
}

export function initSecNav () {
  const nav = $('#secNav')
  if (!nav) return
  render(nav)
  const update = watchScroll(nav)
  // 「背景」只有純音訊來源才顯示（initBgSection 非同步決定）—— 區塊的 hidden 變了就重畫
  const mo = new MutationObserver(() => { render(nav); requestAnimationFrame(update) })
  for (const el of $$('details[data-sec], .sec-h[data-sec]')) {
    mo.observe(el, { attributes: true, attributeFilter: ['class'] })
  }
  // #editView 載入完才顯示 —— 顯示出來的那一刻補判一次「目前在哪一區」
  const view = $('#editView')
  if (view) {
    new MutationObserver(() => requestAnimationFrame(update))
      .observe(view, { attributes: true, attributeFilter: ['class'] })
  }
}
