/* 使用說明書（web/help.html，2026-10-23）
 *
 * ★中英文寫在同一頁★ 每一段都是成對的 .zh／.en，這支只負責切換：
 *   body[data-lang] 決定哪一種顯示（CSS 藏另一種）、<html lang> 跟著換（螢幕閱讀器念對語言）、
 *   分頁標題跟著換。網址加 ?lang=en／?lang=zh 可以直接指定（方便分享英文版的連結）。
 * ★語言設定跟其他五頁共用★（2026-10-29 介面中英切換）由 web/i18n.js 管（localStorage 'ktv.lang'，
 *   原本的 'ktv.help.lang' 也認）：頁首的下拉選單、目錄上的「中文／English」兩顆按鈕都走 i18n 的 setLang，
 *   換了語言 i18n 會發 'langchange'，這裡跟著換說明書內文。説明書內文本來就有兩份，i18n 不碰 .zh／.en 區塊。
 * ★不能寫成行內 <script>★ 頁面有 CSP（只准執行本站的 .js 檔），見 app/web/guard.py。
 */
import { $$, initTheme, initIconLabels } from '/static/common.js'
import { getLang, setLang as setUiLang } from '/static/i18n.js'

const TITLES = { zh: '使用說明 — KTV 影片製作', en: 'User Guide — KTV Video Maker' }

/** 說明書內文跟著介面語言。 */
function showLang () {
  const l = getLang()
  document.body.dataset.lang = l
  document.documentElement.lang = l === 'en' ? 'en' : 'zh-Hant'
  document.title = TITLES[l]
  for (const b of $$('[data-setlang]')) b.setAttribute('aria-pressed', String(b.dataset.setlang === l))
}

initTheme()
initIconLabels()
showLang()
addEventListener('langchange', showLang)
for (const b of $$('[data-setlang]')) b.addEventListener('click', () => setUiLang(b.dataset.setlang))
