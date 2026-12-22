/* 共用元件（common.js、notify.js、delete-dialog.js、各頁共用的提示與錯誤）的英文。
 * 「§」開頭＝只用在中英混雜的字串（程式把已翻好的字跟中文接起來，例如 `${組名}的${欄位}（色碼）`），
 *  不會單獨比對整段文字（i18n.js 的 piecewise）。 */
export default {
  // ── 接合詞（只在中英混雜時用）──
  "§的": " ",
  "§（色碼）": " (hex)",
  "§（一次 {#} 毫秒；": " ({#} ms per step; ",
  "§＋點 {#} 毫秒）": "+click {#} ms)",
  "§人聲分離：": "Vocal separation: ",
  "§伴奏：": "Backing: ",
  "§裝置：": "Device: ",
  "§提示燈：": "Cue: ",
  "§內建": "default",
  "§金鑰：": "Key: ",

  // ── 原片字幕的說明（製作頁；一段 HTML 裡夾 <br> 與 <b>）──
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧原樣保留（原片沒有燒死的字時選這個）。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧Keep as is (choose this when the video has no burned-in text).",
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧只模糊底部字幕帶，⟦b⟧多數 MV 建議⟦/b⟧。範圍與強度在「樣式設定」頁調。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧Blurs only the bottom subtitle band — ⟦b⟧recommended for most MVs⟦/b⟧. Set the area and strength on the Style page.",
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧整格模糊，像傳統 KTV 的朦朧背景。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧Blurs the whole frame, like a classic hazy KTV background.",
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧這首用的是⟦b⟧自訂模糊區域⟦/b⟧（在「樣式設定」頁設定），不動就會沿用。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧This song uses a ⟦b⟧custom blur area⟦/b⟧ (set on the Style page); it's kept unless you change it.",
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧只模糊底部字幕帶，⟦b⟧多數 MV 建議⟦/b⟧。範圍與強度在「樣式設定」頁調。⟦c/⟧⟦d/⟧⚠️ 極速模式選了模糊要重新壓畫面，會從幾秒變成一分鐘以上。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧Blurs only the bottom subtitle band — ⟦b⟧recommended for most MVs⟦/b⟧. Set the area and strength on the Style page.⟦c/⟧⟦d/⟧⚠️ In Fast mode, blurring means re-encoding the picture — seconds become over a minute.",
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧整格模糊，像傳統 KTV 的朦朧背景。⟦b/⟧⟦c/⟧⚠️ 極速模式選了模糊要重新壓畫面，會從幾秒變成一分鐘以上。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧Blurs the whole frame, like a classic hazy KTV background.⟦b/⟧⟦c/⟧⚠️ In Fast mode, blurring means re-encoding the picture — seconds become over a minute.",
  "遮掉原片燒在畫面上的字，免得和卡拉OK 字幕疊在一起。⟦a/⟧這首用的是⟦b⟧自訂模糊區域⟦/b⟧（在「樣式設定」頁設定），不動就會沿用。⟦c/⟧⟦d/⟧⚠️ 極速模式選了模糊要重新壓畫面，會從幾秒變成一分鐘以上。":
    "Hides text burned into the video so it doesn't clash with the karaoke subtitles.⟦a/⟧This song uses a ⟦b⟧custom blur area⟦/b⟧ (set on the Style page); it's kept unless you change it.⟦c/⟧⟦d/⟧⚠️ In Fast mode, blurring means re-encoding the picture — seconds become over a minute.",
  "只模糊底部字幕帶，": "Blurs only the bottom subtitle band — ",
  "多數 MV 建議": "recommended for most MVs",
  "。範圍與強度在「樣式設定」頁調。": ". Set the area and strength on the Style page.",
}
