/* 預覽播放速度的彈出面板（2026-10-08 使用者要求，三個有預覽影片的頁面共用）
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 為什麼從下拉選單改成彈出面板 ★★                                       ║
 * ║                                                                          ║
 * ║ 控制列原本是 0.25／0.5／0.75… 的下拉選單，一格差 0.25 倍；打點面板在     ║
 * ║ 10-05 已經改成 YouTube 式（滑軌＋／−、每格 0.05×、常用值按鈕），兩處     ║
 * ║ 同一個「速度」卻一處能調 0.70×、一處只能選 0.75×。使用者要求兩處一致。  ║
 * ║                                                                          ║
 * ║ ★不能直接把打點面板那一整排搬進控制列★ 字幕時間軸頁的影片大小是由      ║
 * ║   「剩下的高度」決定的（見 editor.js 的版面說明）—— 控制列多長一排、    ║
 * ║   或因為變寬而折行，影片就跟著縮。所以照 YouTube 的做法：控制列上只留   ║
 * ║   一顆顯示目前速度的按鈕（跟原本的選單一樣大），按下去才彈出面板，      ║
 * ║   面板浮在畫面上（position: fixed），不佔版面、不推動任何東西。         ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 *
 * 計算（對齊 0.05、夾在 0.25–2）沿用 tapper.js —— 與打點面板同一套，不寫第二份。
 */

import { RATE_LIMITS, snapRate, stepRate, fmtRate } from '/static/tapper.js'

/* 面板上的常用值。★比打點面板多一個 0.25★ 2026-10-02 使用者要求「所有有預覽
 * 影片的頁面都要有 0.25×」；面板是直的、有地方放，打點面板那一排則已經擠到
 * 手機上要折行（見 app.css 的 .tap-rate）。 */
export const POPUP_PRESETS = Object.freeze([0.25, 0.5, 0.75, 1, 1.25, 1.5, 2])

/**
 * 某個速度在面板上該怎麼畫（純函式，node 測得到）。
 * 回傳 { value, label, downDisabled, upDisabled, pressed: [每顆常用值亮不亮] }。
 */
export function rateView (r, presets = POPUP_PRESETS) {
  const v = snapRate(r)
  return {
    value: v,
    label: fmtRate(v),
    downDisabled: v <= RATE_LIMITS.min,
    upDisabled: v >= RATE_LIMITS.max,
    // ★用誤差比對★ 0.7 與 0.7000000000000001 要算相等（snapRate 已經處理掉大部分）
    pressed: presets.map(p => Math.abs(p - v) < 1e-6),
  }
}

// 與打點面板的按鈕文字一致：整數補一位小數（1.0 正常、2.0）
const PRESET_TEXT = r => (r === 1 ? '1.0 正常' : Number.isInteger(r) ? r.toFixed(1) : String(r))

/**
 * 把速度控制掛在 `host`（一個空的 <span>）上。
 *
 *   getRate()   目前實際的速度（video.playbackRate）
 *   setRate(r)  設定速度（各頁自己的 setPreviewRate —— 要一併設 defaultPlaybackRate）
 *
 * 回傳 { render(r), close() }。★速度被別處改掉時要呼叫 render★（打點面板、
 * 原生控制列、換 src）—— 各頁在 video 的 ratechange 裡呼叫即可。
 */
export function mountRateControl (host, { getRate, setRate, title = '預覽播放速度（只影響預覽，不影響成品）' }) {
  if (!host) return { render () {}, close () {} }
  host.classList.add('rate-ctl')

  // 控制列上的那顆按鈕。★寬度固定★（等寬數字＋最小寬度），0.70× 換成 1.00×
  //   時按鈕不會變寬、整排不會被推動 —— 這一頁的影片大小對寬度一樣敏感。
  const btn = document.createElement('button')
  btn.type = 'button'
  btn.className = 'btn rate-btn'
  btn.title = title
  btn.setAttribute('aria-haspopup', 'dialog')
  btn.setAttribute('aria-expanded', 'false')
  host.appendChild(btn)

  // 面板掛在 <body> 底下、position: fixed —— 不受任何祖先的 overflow 裁切，
  //   也不會撐開控制列。
  const pop = document.createElement('div')
  pop.className = 'rate-pop hidden'
  pop.setAttribute('role', 'dialog')
  pop.setAttribute('aria-label', '播放速度')
  pop.innerHTML = `
    <div class="rate-pop-head">播放速度</div>
    <output class="rate-pop-val"></output>
    <div class="rate-pop-row">
      <button type="button" class="btn rate-step" data-step="-1"
              title="放慢 0.05×" aria-label="放慢 0.05 倍">−</button>
      <input type="range" min="${RATE_LIMITS.min}" max="${RATE_LIMITS.max}"
             step="${RATE_LIMITS.step}" value="1"
             aria-label="播放速度（${RATE_LIMITS.min}–${RATE_LIMITS.max} 倍，每格 ${RATE_LIMITS.step}）">
      <button type="button" class="btn rate-step" data-step="1"
              title="加快 0.05×" aria-label="加快 0.05 倍">＋</button>
    </div>
    <div class="rate-pop-presets">
      ${POPUP_PRESETS.map(p => `<button type="button" data-rate="${p}">${PRESET_TEXT(p)}</button>`).join('')}
    </div>`
  document.body.appendChild(pop)

  const slider = pop.querySelector('input[type="range"]')
  const valEl = pop.querySelector('.rate-pop-val')
  const [down, up] = pop.querySelectorAll('.rate-step')
  const presetBtns = [...pop.querySelectorAll('.rate-pop-presets button')]

  function render (r = getRate()) {
    const s = rateView(r)
    btn.textContent = s.label
    valEl.textContent = s.label
    // ★拖曳中不回寫滑軌★ 回寫會讓拇指在游標底下跳動（與打點面板同一個理由）
    if (document.activeElement !== slider) slider.value = String(s.value)
    down.disabled = s.downDisabled
    up.disabled = s.upDisabled
    presetBtns.forEach((b, i) => b.setAttribute('aria-pressed', String(s.pressed[i])))
  }

  /* ★定位：貼在按鈕正上方，左右夾在視窗內★ 跟 YouTube 一樣往上開 —— 控制列
   *   在影片下方，往上開剛好蓋在影片上、不會擋到下面的時間軸。上方放不下
   *   （按鈕貼近視窗頂端）才改往下開。 */
  function place () {
    const b = btn.getBoundingClientRect()
    const w = pop.offsetWidth, h = pop.offsetHeight
    const M = 8
    let left = b.left + b.width / 2 - w / 2
    left = Math.max(M, Math.min(left, window.innerWidth - w - M))
    let top = b.top - h - 8
    if (top < M) top = Math.min(b.bottom + 8, window.innerHeight - h - M)
    pop.style.left = `${Math.round(left)}px`
    pop.style.top = `${Math.round(Math.max(M, top))}px`
  }

  const isOpen = () => !pop.classList.contains('hidden')
  function open () {
    render()
    pop.classList.remove('hidden')
    btn.setAttribute('aria-expanded', 'true')
    place()
  }
  function close ({ focusButton = false } = {}) {
    if (!isOpen()) return
    pop.classList.add('hidden')
    btn.setAttribute('aria-expanded', 'false')
    if (focusButton) btn.focus()
  }

  btn.addEventListener('click', () => (isOpen() ? close() : open()))
  // ★調完不自動收起★ 跟 YouTube 一樣，可以連按幾下 ＋／− 邊聽邊調；
  //   點面板以外的地方、按 Esc、捲動或改變視窗大小才收。
  document.addEventListener('pointerdown', e => {
    if (isOpen() && !pop.contains(e.target) && !btn.contains(e.target)) close()
  }, true)
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && isOpen()) { e.preventDefault(); close({ focusButton: true }) }
  })
  // 捲動時按鈕跟著跑，面板是 fixed 的不會 —— 直接收起來，不留一個飄著的面板
  window.addEventListener('scroll', e => {
    if (isOpen() && !pop.contains(e.target)) close()
  }, true)
  window.addEventListener('resize', () => { if (isOpen()) place() })

  const set = r => { setRate(snapRate(r)); render(snapRate(r)) }
  slider.addEventListener('input', () => set(slider.value))
  // ★放開就把焦點交出去★ 焦點停在滑軌上時，字幕時間軸頁的快捷鍵（空白鍵
  //   播放、方向鍵微調）會整個讓開 —— 使用者看不出為什麼按了沒反應。
  slider.addEventListener('change', () => slider.blur())
  down.addEventListener('click', e => { set(stepRate(getRate(), -1)); e.currentTarget.blur() })
  up.addEventListener('click', e => { set(stepRate(getRate(), 1)); e.currentTarget.blur() })
  for (const b of presetBtns) {
    b.addEventListener('click', () => { set(Number(b.dataset.rate)); b.blur() })
  }

  render()
  return { render, close }
}
