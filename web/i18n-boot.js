/* 介面語言的「開頁先藏」（2026-10-29）。★一般 script，放在 <head>★（頁面有 CSP，不能寫行內腳本）。
 * 英文模式下，i18n.js（模組，HTML 讀完才跑）換字之前，頁面會先閃一下中文 —— 先把 body 藏起來，
 * i18n.js 換完就拿掉 i18n-pending。★保險★ 1.5 秒內沒拿掉（模組載入失敗）就自己拿掉，不要讓整頁一直空白。
 * 判斷規則與 i18n.js 的 pickLang 一樣（網址 ?lang= → 記住的選擇 → 瀏覽器語言）。 */
(function () {
  var l = 'zh'
  try {
    var q = new URLSearchParams(location.search).get('lang')
    var s = localStorage.getItem('ktv.lang') || localStorage.getItem('ktv.help.lang')
    l = q === 'en' || q === 'zh' ? q : (s === 'en' || s === 'zh' ? s : (/^zh\b/i.test(navigator.language || '') ? 'zh' : 'en'))
  } catch (e) { /* 讀不到設定就照中文，不藏 */ }
  if (l !== 'en') return
  var h = document.documentElement
  h.lang = 'en'
  h.classList.add('i18n-pending')
  setTimeout(function () { h.classList.remove('i18n-pending') }, 1500)
})()
