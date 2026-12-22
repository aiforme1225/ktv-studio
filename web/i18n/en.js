/* 介面英文字典（2026-10-29，web/i18n.js 讀這一份）。鍵＝中文原文，值＝英文。
 * 記號：{#} 數字、{0} {1} 任一段文字、⟦a⟧…⟦/a⟧／⟦a/⟧ 句中的小標籤（說明見 i18n.js 開頭）。
 * 依頁面分檔，這裡合併（同一個鍵出現在兩檔時以後面的為準 —— scripts/test_i18n.py 會擋兩檔譯法不同）。
 * ★新增介面字串時★ 照頁面加到對應檔；不知道放哪就放 en-common.js。用語照使用說明頁英文版
 *   （Make／Style／Lyric timeline／Batch queue／Settings、Fast／Balanced／Flagship…，2026-10-29 使用者確認的術語表）。 */
import common from '/static/i18n/en-common.js'
import index from '/static/i18n/en-index.js'
import queueSettings from '/static/i18n/en-queue-settings.js'
import editor from '/static/i18n/en-editor.js'
import timeline from '/static/i18n/en-timeline.js'
import messages from '/static/i18n/en-messages.js'
import backend from '/static/i18n/en-backend.js'
import backendCore from '/static/i18n/en-backend-core.js'

export default Object.assign({}, common, index, queueSettings, editor, timeline, messages, backend, backendCore)
