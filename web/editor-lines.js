/* 行清單、套用並重壓／產生成品
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */
import { $, $$, STAGE_LABELS, api, esc, fmtTime, toast, flashDone, prefersReducedMotion } from '/static/common.js'
import { hideBgStill, previewUrl, updateBgPreview } from '/static/editor-background.js'
import { deleteLines, fmtClock, moveLineTo, onLineClick, pushUndo, renderLineSel, showLineCtx, singerTagHtml } from '/static/editor-edit.js'
import { renderHardsubApprox } from '/static/editor-hardsub.js'
import { applyKbdTitle, renderIssueNav } from '/static/editor-keys.js'
import { schedulePreview, videoMetadataReady } from '/static/editor-preview.js'
import { draftKey, markDirty, putLyrics, saveStyle, saveTimer, scheduleAutosave, styleTimer } from '/static/editor-save.js'
import { S, isTimeline } from '/static/editor-state.js'
import { setTapMode } from '/static/editor-tap.js'
import { drawTimeline, followPlayhead } from '/static/editor-timeline.js'
import { refreshOutputButton } from '/static/editor.js'


// ── 行清單 ────────────────────────────────────────────────────────────
// 跳脫只用 common.js 的 esc 一份（2026-10-22）；保留這個名稱給其他 editor 模組匯入
const escapeHtml = esc

// 行清單的「01:05」（實作在 common.fmtTime，全站一支）
const fmtMs = ms => fmtTime(ms, { padMin: true })


// ╔══════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 這份斷詞必須與後端 `app/core/pipeline/s6_align.py` 的 tokenize 一致 ★║
// ║                                                    （2026-09-22 新增）   ║
// ║                                                                          ║
// ║ 中文按字、英文按整詞、標點不佔時間格 ——「Oh baby 我愛你」會切成          ║
// ║ ["Oh","baby","我","愛","你"]。                                           ║
// ║                                                                          ║
// ║ ★兩邊不一致的後果★ `line.text` 與 `words` 對不上時，ASS 的斷行演算法    ║
// ║ （`wrap.py` 的 break_candidates）是逐字元比對的，一對不上就從那裡卡住、  ║
// ║ 後面全部失聯，整行掉到「中點硬切」。實測過把第 4 個字改掉，斷行就從      ║
// ║ 「…熱情冷卻／妳出現…」變成「…熱情／冷卻妳出現…」。                       ║
// ║                                                                          ║
// ║ 前端無法呼叫 Python，只能各寫一份；`test_infocard_edit.py` 會比對兩邊的      ║
// ║ CJK 範圍與標點集合字面值，其中一邊改了就會失敗。                          ║
// ╚══════════════════════════════════════════════════════════════════════════╝
const LYRIC_CJK_RANGES = [[0x3400, 0x4DBF], [0x4E00, 0x9FFF],
                          [0xF900, 0xFAFF], [0x20000, 0x2FA1F]]

// 2026-10-17：後半段補上網頁歌詞常見的符號（彎引號、方括號、⦅⦆、♪、★、・、＊…），與後端 s6_align._PUNCT 同一組
const LYRIC_PUNCT = new Set([...'\u3000 ,.;:?!、，。；：？！「」『』（）()《》〈〉…—-～~"\'“”‘’【】〔〕［］[]{}｛｝⦅⦆｟｠〖〗〘〙・•·‧＊*／/|｜♪♫♬★☆♡♥※＃#＆&＠@＿_＋+＝=＜＞<>〜〝〞^'])


// ★看不見的填充字元也是分隔★（2026-10-02 使用者回報〈若月亮沒來〉）與後端
//   s6_align._INVISIBLE 一模一樣：U+2800 點字空白（網站拿它假裝空行）、零寬字元、BOM…
//   再加上任何空白（JS 的 \s 涵蓋 U+2002 等 Unicode 空白，對應後端的 isspace()）
const LYRIC_INVISIBLE = new Set([...'\u2800\u3164\u115f\u1160\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e\u0085'])


function isLyricCjk (ch) {
  const cp = ch.codePointAt(0)
  return LYRIC_CJK_RANGES.some(([lo, hi]) => cp >= lo && cp <= hi)
}


/** 斷詞時是分隔（不佔時間格）的字元：標點、空白、看不見的填充字元。 */
function isLyricSep (ch) {
  return LYRIC_PUNCT.has(ch) || LYRIC_INVISIBLE.has(ch) || /\s/.test(ch)
}


function tokenizeLyric (text) {
  const tokens = []
  let buf = ''
  for (const ch of text) {
    if (isLyricSep(ch)) {
      if (buf) { tokens.push(buf); buf = '' }
    } else if (isLyricCjk(ch)) {
      if (buf) { tokens.push(buf); buf = '' }
      tokens.push(ch)
    } else {
      buf += ch
    }
  }
  if (buf) tokens.push(buf)
  return tokens
}


// 新插進來的字至少給這麼長（與後端 s6_align.ORPHAN_WORD_MS 同一個用意：
// 時間格太短的字等於沒有）。
const MIN_NEW_WORD_MS = 300


/**
 * 整行的字都還沒有時間、也沒鎖定時，照目前的斷詞規則重切（2026-10-02）。
 *
 * ★只動「什麼都還沒有」的行★ 有任何一個字有時間或被鎖定，就是對齊或打點過的資料，
 *   一個字都不碰。等待打點的歌在準備階段就切好了字 —— 那時的規則把 U+2002 空白、
 *   U+2800 點字空白也當成字，這裡讓它們不再變成打點面板上的空格子（S6 本來就會
 *   照文字重切，所以這不會改變對齊結果）。不標成「有未儲存的變更」：沒有資訊被改掉。
 */
function retokenizeUntimed (doc) {
  for (const line of doc?.lines || []) {
    const ws = line.words || []
    if (ws.some(w => w.end_ms > w.start_ms || w.locked)) continue
    const toks = tokenizeLyric(line.text || '')
    if (toks.length === ws.length && toks.every((t, i) => t === ws[i].text)) continue
    const keepSinger = toks.length === ws.length
    line.words = toks.map((t, i) => ({
      text: t, start_ms: 0, end_ms: 0, confidence: 0, locked: false,
      singer: keepSinger ? (ws[i].singer ?? null) : null,
    }))
  }
}


/** 換掉一行的文字，並**盡量保住原有的逐字時間軸**（2026-09-22 使用者要求）。
 *
 * ╔══════════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 改一個錯字不該毀掉整行手動對出來的時間 ★★                            ║
 * ║                                                                          ║
 * ║ 最直覺的作法是「照新字數把整行平均切」—— 但使用者改這一行，多半是為了    ║
 * ║ 修一個 ASR 聽錯的字，其餘的字是他一個一個拖出來的。平均切會把那些工      ║
 * ║ 全部洗掉，而且**畫面上不會有任何提示**。                                  ║
 * ║                                                                          ║
 * ║ 作法：先比對共同前綴與共同後綴（改動幾乎都在中間某處），兩端原封不動；   ║
 * ║ 中段若**字數相同**（純粹換字，最常見）就逐字沿用原本的時間；字數真的變   ║
 * ║ 了，才在「前綴最後一個字的結束」到「後綴第一個字的開始」之間平分。       ║
 * ║                                                                          ║
 * ║ ★locked 與 confidence 跟著沿用的字一起走★ 那是「使用者已經校過」的標記， ║
 * ║   字沒變就不該掉；反之新插進來的字 confidence 給 0，才會被低信心度清單    ║
 * ║   抓出來請使用者確認。                                                    ║
 * ╚══════════════════════════════════════════════════════════════════════════╝
 */
function retimeLine (line, newText) {
  const oldWords = line.words || []
  const oldToks = oldWords.map(w => w.text)
  const newToks = tokenizeLyric(newText)
  // 全是標點或空白 —— 那不是一行歌詞，什麼都不做比留下一行沒有字的事件好
  if (!newToks.length) return false

  let p = 0
  while (p < oldToks.length && p < newToks.length && oldToks[p] === newToks[p]) p++
  let s = 0
  while (s < oldToks.length - p && s < newToks.length - p &&
         oldToks[oldToks.length - 1 - s] === newToks[newToks.length - 1 - s]) s++

  const head = oldWords.slice(0, p)
  const tail = s ? oldWords.slice(oldWords.length - s) : []
  const oldMid = oldWords.slice(p, oldWords.length - s)
  const midToks = newToks.slice(p, newToks.length - s)

  // 中段可以用的時間區間：夾在保留下來的前後綴之間
  const from = head.length ? head[head.length - 1].end_ms
    : (oldMid.length ? oldMid[0].start_ms : line.start_ms)
  const to = tail.length ? tail[0].start_ms
    : (oldMid.length ? oldMid[oldMid.length - 1].end_ms : line.end_ms)

  const mid = []
  if (midToks.length) {
    // ★字數相同＝純粹換字★ 這是最常見的情況（修 ASR 的錯字），逐字沿用。
    const sameCount = midToks.length === oldMid.length
    // ★新插進來的字至少要看得見★ 在**行尾**加字時 from 會正好等於 to
    //   （後面沒有任何空間可分），不處理的話那個字會拿到 0ms —— 畫面上
    //   根本閃不出來，使用者只會看到「我加的字不見了」。每個字保底
    //   MIN_NEW_WORD_MS，不夠就把區間往後撐開；撐到撞上下一行的話，
    //   由使用者在時間軸上自己調 —— 這是編輯工具，不是自動對齊器。
    const to2 = sameCount ? to
      : Math.max(to, from + midToks.length * MIN_NEW_WORD_MS)
    const span = Math.max(1, to2 - from)
    const step = span / midToks.length
    for (let i = 0; i < midToks.length; i++) {
      const reuse = sameCount ? oldMid[i] : null
      mid.push({
        text: midToks[i],
        start_ms: reuse ? reuse.start_ms : Math.round(from + step * i),
        end_ms: reuse ? reuse.end_ms : Math.round(from + step * (i + 1)),
        confidence: reuse ? reuse.confidence : 0,
        locked: reuse ? reuse.locked : false,
        singer: reuse ? reuse.singer : null,
      })
    }
  }

  line.words = [...head, ...mid, ...tail]
  line.text = newText
  if (line.words.length) {
    line.start_ms = line.words[0].start_ms
    line.end_ms = line.words[line.words.length - 1].end_ms
  }
  return true
}


/** 就地把某一行變成輸入框（雙擊觸發）。 */
function startLineEdit (li, line) {
  const span = li.querySelector('.ln-text')
  if (!span) return
  const input = document.createElement('input')
  input.className = 'ln-edit'
  input.value = line.text
  input.spellcheck = false
  span.replaceWith(input)
  input.focus()
  input.select()

  // ★用 done 旗標擋重入★ 與時間軸上的「雙擊改字」同一個理由：把元素換掉
  //   可能同步觸發 blur，Escape 與 blur 的先後在各瀏覽器不保證 ——
  //   沒有這個旗標，按 Escape 想放棄，可能被補上的 blur 當成「確定」。
  let done = false
  const finish = ok => {
    if (done) return
    done = true
    const next = input.value.trim()
    if (ok && next && next !== line.text) {
      pushUndo()                       // 必須在改動之前
      if (retimeLine(line, next)) {
        drawTimeline(); schedulePreview(); scheduleAutosave()
      }
    }
    renderLineList()
  }
  input.addEventListener('keydown', e => {
    // ★一定要擋下冒泡★ 時間軸頁有一整組單鍵快捷鍵（空白＝播放、方向鍵＝
    //   移動選取…），不擋的話打字會變成下指令。
    e.stopPropagation()
    if (e.key === 'Enter') { e.preventDefault(); finish(true) }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false) }
  })
  input.addEventListener('blur', () => finish(true))
  // 點輸入框本身不該觸發外層 li 的「跳到這一行」
  for (const ev of ['click', 'dblclick', 'pointerdown']) {
    input.addEventListener(ev, e => e.stopPropagation())
  }
}


function renderLineList () {
  const ul = $('#lineList')
  if (!ul) return
  const cnt = $('#lineCount')
  if (cnt) cnt.textContent = `共 ${(S.doc.lines || []).length} 行`
  ul.innerHTML = ''
  for (const line of S.doc.lines || []) {
    const li = document.createElement('li')
    li.dataset.idx = line.index
    // ★聲部改用有顏色的標籤★（2026-09-23）舊版是在歌詞前面加 `[M] `——
    //   只標一兩行時還看得懂，整首批次標完之後滿屏的 [M]／[F]／[MF]
    //   根本掃不出「哪一段是誰唱」。顏色取目前主題，與影片上的一致。
    // ★打點相關的標記★（2026-10-02，§6.4.18）時間欄依序看：
    //   · 有時間 → 時間（有逐句打點再加 🎹）
    //   · 沒時間但打過點（等待打點、還沒對齊）→ 「🎹 打點時間」
    //   · 都沒有 → 「未打點」
    //   ★不可以出現「未打點 🎹」★ 第一版只看有沒有時間，打過點、還沒對齊的句子
    //     就同時掛著兩個互相矛盾的標記（瀏覽器實測抓到）
    const timed = line.end_ms > line.start_ms
    const tapped = line.tap_start_ms != null
    const timeHtml = timed
      ? fmtMs(line.start_ms) + (tapped
        ? `<span class="ln-tap" title="逐句打點：${fmtMs(line.tap_start_ms)}">🎹</span>` : '')
      : tapped
        ? `<span class="ln-tap" title="已打點，按「完成打點」後才會對齊">🎹 ${fmtMs(line.tap_start_ms)}</span>`
        : '<span class="ln-untimed">未打點</span>'
    // ★沒有任何字的行（空白行、只有看不見的字元）要講清楚★ 否則就是一列空白，
    //   看不出它是什麼、會不會出現在畫面上（2026-10-02 使用者回報）
    const blank = !tokenizeLyric(line.text || '').length
    // ★畫面上的行號從 1 開始★（2026-10-22）S6 的警告寫「第 1 行」，清單卻是「#0」，照警告找會差一行。
    //   line.index 本身（資料、data-idx、S6 meta）仍從 0 起算，只有顯示加 1
    li.innerHTML = `<span class="ln-time">#${line.index + 1} ${blank ? '' : timeHtml}${singerTagHtml(line)}</span>
                    <span class="ln-text">${blank
                      ? '<span class="ln-blank">（空白行：不會顯示、也不會對齊 —— 右鍵可刪除）</span>'
                      : escapeHtml(line.text)}</span>`
    li.onclick = e => onLineClick(e, line)
    // ★雙擊改整行文字★（2026-09-22 使用者要求）時間軸上的雙擊改的是
    //   「一個字」，這裡改的是整行 —— 修 ASR 聽錯的整句時快得多。
    li.ondblclick = e => { e.preventDefault(); startLineEdit(li, line) }
    li.title = '點選跳到這一行；Ctrl＋點選加選、Shift＋點選連選；'
      + '右鍵或上方按鈕指定聲部；雙擊改這一行的文字'
    li.oncontextmenu = e => showLineCtx(e, line)
    if (isTimeline && !blank) { appendFixAction(li, line); appendReviewMark(li, line) }
    ul.appendChild(li)
  }
  renderLineSel()
  updateActiveLine()
}


/* ── 「✓ 這行看過了」（2026-10-12）──────────────────────────────────────
 * 〈夜曲〉有 113 處待確認（575 個字裡 166 個信心度低），逐一看完不實際，數字也就沒人理了。
 * 量過「依信心度分級、只標最可疑的」：信心度與使用者實際改過的字只有微弱關聯，兩首歌的
 * 趨勢還相反（scripts/measure_user_edits.py --sweep，規格書 §7.3）—— 所以不分級，改成讓
 * 使用者聽過、覺得沒問題的行一鍵標掉。
 * ★做法就是把整行的字鎖定★ 待確認的判準本來就排除鎖定的字（問題跳轉、批次佇列的「品質」
 *   欄、quality.py 同一套），而鎖定的意思正是「使用者確認過、重新對齊時保留」—— 不另立一個
 *   「看過」的欄位，免得兩種狀態各算各的。可以 Ctrl＋Z 復原。 */
const LOW_CONF = 0.30          // 與 editor-keys.js 的 buildIssues、app/core/quality.py 相同

/* ── S6 警告的「一鍵修好」（2026-10-21〈開始懂了〉）────────────────────
 * 警告講了「第 1 行該在 0:29.5」「這兩行沒唱」，使用者還得自己拖、自己右鍵刪。
 * 判斷只在後端做一次（S6 meta 的 stranded_lines[].suggest_start_ms、unsung_lines），
 * 這裡只是把它變成那一行旁邊的一顆按鈕。
 *   · 整行孤立 → 「移到 0:29.5」（已經在那附近就不再出現）
 *   · 多貼沒唱 → 「這行沒唱？刪掉」（刪了這一行就不在清單裡了）
 * 都可以 Ctrl＋Z 復原。 */
function appendFixAction (li, line) {
  const meta = S.job?.stages?.S6_align?.meta ?? {}
  const head = line.words?.[0]
  // ★標為看過（整行鎖定）就不再提議★（2026-10-22 code-review）使用者聽過、確認這行沒問題，
  //   按鈕卻還掛著「這行沒唱？刪掉」—— 跟待確認清單同一個判準：全鎖定＝處理過了
  if (!head || line.words.every(w => w.locked)) return
  const st = (meta.stranded_lines ?? []).find(o => o.index === line.index)
  if (st?.suggest_start_ms != null && head && Math.abs(head.start_ms - st.suggest_start_ms) > 1500) {
    addFixButton(li, `移到 ${fmtClock(st.suggest_start_ms).slice(0, -1)}`,   // 「0:29.5」到十分之一秒就夠
      `這一行被丟到離其他歌詞很遠的地方；${fmtClock(st.suggest_start_ms)} 那裡開始有人聲、還沒有字幕 —— `
      + '按一下整行搬過去（字的相對節奏不變，Ctrl＋Z 可以復原）',
      () => moveLineTo(line, st.suggest_start_ms))
  }
  if ((meta.unsung_lines ?? []).some(o => o.index === line.index)) {
    addFixButton(li, '這行沒唱？刪掉',
      '這一行被擠在一起、或攤進沒有人聲的間奏，AI 也完全沒把握 —— 多半是貼的歌詞多了這一行。'
      + '先播一遍聽聽，確定沒唱再刪（Ctrl＋Z 可以復原）',
      () => deleteLines([line]))
  }
}


function addFixButton (li, text, title, onClick) {
  const b = document.createElement('button')
  b.type = 'button'
  b.className = 'ln-fix'
  b.textContent = text
  b.title = title
  b.onclick = e => { e.stopPropagation(); onClick() }
  b.ondblclick = e => e.stopPropagation()
  li.querySelector('.ln-time').appendChild(b)
}


function appendReviewMark (li, line) {
  const ws = line.words || []
  if (!ws.length) return
  // ★三種狀態要一眼分得開★（2026-10-17 再評估 P1）原本還沒處理的行掛的是「✓ 看過了」按鈕，
  //   跟處理完的「✓ 已看過」幾乎同字同圖示 —— 32 行裡 31 行看起來像都確認過了，佇列卻寫
  //   「看過 0／32 行」。現在：
  //     · 還有沒把握的字 → 「待聽 N 字」（橘字，講狀態）＋「標為看過」（淡框按鈕，講動作，不放勾）
  //     · 整行鎖定 → 「✓ 已看過」（綠色實底小標）
  //     · 都有把握、沒鎖定 → 什麼都不放（沒事）
  const pendingN = ws.filter(w => (w.confidence ?? 1) < LOW_CONF && !w.locked).length
  if (pendingN) {
    const tag = document.createElement('span')
    tag.className = 'ln-pending'
    tag.textContent = `待聽 ${pendingN} 字`
    tag.title = `這一行有 ${pendingN} 個字 AI 沒把握（紅框）—— 多半是對的，播一遍聽聽看`
    li.querySelector('.ln-time').appendChild(tag)
    const b = document.createElement('button')
    b.type = 'button'
    b.className = 'ln-review'
    b.textContent = '標為看過'
    // 螢幕閱讀器：動作語氣＋哪一行（「第 N 行看過了」聽起來像已經處理過）
    b.setAttribute('aria-label', `把第 ${line.index + 1} 行標為看過`)
    b.title = '聽過這一行、時間沒問題：整行的字鎖定，不再算進待確認（Ctrl＋Z 可以復原）'
    b.onclick = e => { e.stopPropagation(); markLineReviewed(line) }
    b.ondblclick = e => e.stopPropagation()
    li.querySelector('.ln-time').appendChild(b)
  } else if (ws.every(w => w.locked)) {
    const s = document.createElement('span')
    s.className = 'ln-reviewed'
    s.textContent = '✓ 已看過'
    s.title = '整行的字都鎖定了（重新對齊時保留）'
    li.querySelector('.ln-time').appendChild(s)
  }
}

/** quiet：快速檢查模式一行一行連續標，每行都跳 Toast 太吵（進度寫在它的面板上）。 */
function markLineReviewed (line, { quiet = false } = {}) {
  pushUndo()
  for (const w of line.words || []) w.locked = true
  if (!quiet) toast(`第 ${line.index + 1} 行標為看過了（字都鎖定，Ctrl＋Z 可以復原）`, 'ok')
  drawTimeline(); renderLineList(); renderIssueNav()
  // 清單重畫後「標為看過」變成「✓ 已看過」—— 閃一下綠光，看得出標的是哪一行
  flashDone($(`#lineList li[data-idx="${line.index}"] .ln-reviewed`))
  scheduleAutosave()
}


let activeLineIdx = -1     // 上一次高亮的行；只有「換行」才捲，不是每次 timeupdate


/** 高亮目前唱到的那一行，並在播放中把它捲進可見範圍。
 *
 * ★只標記不捲動等於沒同步★（2026-09-14 使用者回報）
 *   舊版只 toggle 一個 class。清單一次只看得到七八行，播到第 25 行時
 *   高亮的那一行早就在捲動區外面 —— 畫面上看起來就是「影片在唱 A、
 *   歌詞行停在 B」，三個區塊各走各的。
 *
 * ★只在播放中捲★ 暫停時使用者常常是手動翻清單找某一行，這時把他捲回
 *   播放位置等於跟他搶滑鼠。
 * ★只在換行時捲★ timeupdate 每秒觸發數次，每次都捲會一直微抖。
 */
function updateActiveLine () {
  if (!$('#lineList')) return
  const video = $('#video')
  const t = video.currentTime * 1000
  let activeLi = null
  $$('#lineList li').forEach(li => {
    const idx = Number(li.dataset.idx)
    const line = S.doc.lines.find(l => l.index === idx)
    // ★還沒有時間的行（起訖都是 0）不算★（2026-10-02 使用者回報：打點頁整排亮起來）
    //   等待打點時每一句都是 0–0，影片停在 00:00 就全部「落在範圍內」，47 行一起變藍底；
    //   那不是選取，所以按 Esc 也取消不了
    const on = !!line && line.end_ms > line.start_ms && t >= line.start_ms && t <= line.end_ms
    li.classList.toggle('active', on)
    if (on) activeLi = li
  })

  const idx = activeLi ? Number(activeLi.dataset.idx) : -1
  if (idx !== activeLineIdx) {
    activeLineIdx = idx
    // ★block: 'nearest'★ 不要用 'center'：那會連整個頁面一起捲，
    //   把上排的影片推出畫面（滿版工作台版面下特別明顯）。
    if (activeLi && !video.paused) activeLi.scrollIntoView({ block: 'nearest' })
  }
  // 時間軸與歌詞行用同一個時機捲動，兩邊必定同步
  followPlayhead()
}


// ── 套用並重壓 ／ 產生成品 ────────────────────────────────────────────
// ★同一顆按鈕，兩種語意★（2026-09-19）這首歌若是「先做到可預覽」模式，
//   它還沒有成品 —— 按鈕要講「產生成品」，而且要送 final:true 把
//   `stop_at_preview` 關掉，否則按下去只會再產一次預覽底片。
//   ★不另外做一顆按鈕★ 兩顆「會壓出東西」的按鈕擺在一起，使用者得停下來
//   想「我該按哪一顆」—— 與資訊卡那兩顆按鈕的教訓相同。
/** 「上次壓製花了約 N 分鐘；做好時…」—— 按下去之前講要等多久、怎麼知道做好了（2026-10-23 critique P3）。
 *  ★只講量得到的事實★ 用這首上一次 S8 的實際耗時，沒有就不講時間（不猜）。 */
function renderWaitNote () {
  const s = S.job?.stages?.S8_render?.elapsed_s
  const took = s ? `上次壓製花了約 ${Math.max(1, Math.round(s / 60))} 分鐘；` : ''
  return `${took}做好時分頁標題會顯示，開了完成通知也會跳出來（設定頁「完成通知」）`
}


function syncApplyButton () {
  const btn = $('#applyRender')
  if (!btn) return
  const wait = S.stopAtPreview === true
  btn.textContent = wait ? '產生成品' : '套用並重壓'
  // ★說明寫進 data-title-base 再交給 applyKbdTitle★ 直接寫 title 的話，
  //   會把快捷鍵那一段蓋掉（這顆按鈕也能設快捷鍵）
  btn.dataset.titleBase = (wait
    ? '這首目前只有預覽底片。按下去會套用目前的字幕與樣式，壓出可以播的成品。'
    : '重新產生字幕並重壓成品（不重跑 AI）。') + '\n' + renderWaitNote()
  // ★等待打點：還沒有逐字時間，沒有字幕可壓★（§6.4.18；後端 /render 也會擋）
  // ★不用 disabled★（2026-10-06 使用者回報「產生成品按不下去」）瀏覽器對停用的按鈕
  //   通常不顯示滑鼠提示，原因只寫在 title 裡等於沒寫 —— 使用者只看到一個禁止符號，
  //   不知道下一步是按打點面板的「✅ 完成打點」。改成看起來是灰的（soft-disabled）、
  //   按下去告訴你下一步在哪（guideToFinishTaps）。快捷鍵走 clickIfEnabled，一樣會到這裡。
  const waitTap = S.awaitingTap === true
  btn.disabled = false
  btn.classList.toggle('soft-disabled', waitTap)
  btn.setAttribute('aria-disabled', String(waitTap))
  if (waitTap) {
    btn.dataset.titleBase = '這首還在等打點：先按打點面板右下角「✅ 完成打點，開始對齊」，'
      + '對齊完才有字幕可以壓'
  }
  applyKbdTitle(btn)
}


/** 等待打點時按了「產生成品」：講清楚下一步，並把那顆按鈕指出來。 */
function guideToFinishTaps () {
  const fin = $('#tapAlign')
  if (!fin) {
    // 樣式設定頁沒有打點面板
    toast('這首還在等打點：到「字幕時間軸」頁的打點模式，按「✅ 完成打點，開始對齊」'
      + '—— 對齊完才有字幕可以壓', 'warn')
    return
  }
  if (!S.tapMode) setTapMode(true)
  toast('還沒完成打點：按打點面板右下角綠色的「✅ 完成打點，開始對齊」'
    + '—— 對齊完才有字幕可以壓成品', 'warn')
  fin.scrollIntoView({ block: 'nearest', behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
  // 重新觸發閃一下的動畫（先拿掉、強迫重排、再加回去）；結束就拿掉，不然會蓋住持續發亮的那個
  fin.classList.remove('flash')
  void fin.offsetWidth
  fin.classList.add('flash')
  fin.addEventListener('animationend', () => fin.classList.remove('flash'), { once: true })
}


async function onApplyRender () {
  // 等待打點：還沒有字幕可壓 —— 不送出，告訴使用者下一步（見 syncApplyButton）
  if (S.awaitingTap) { guideToFinishTaps(); return }
  clearTimeout(saveTimer); clearTimeout(styleTimer)
  const btn = $('#applyRender')
  const final = S.stopAtPreview === true
  btn.disabled = true
  try {
    await putLyrics({ isDraft: false })
    await saveStyle()
    // ★body 直接給物件★ api() 自己會 stringify（見 common.js）
    const r = await api(`/api/jobs/${encodeURIComponent(S.songId)}/render`,
                        { method: 'POST', body: { final } })
    localStorage.removeItem(draftKey(S.songId))
    markDirty(false)
    if (final) {
      // 送出去之後這首就不再是「停在預覽」了 —— 按鈕與模糊近似都要跟著換
      S.stopAtPreview = false
      syncApplyButton()
      renderHardsubApprox()
      toast(`已送出：正在壓製成品（不重跑 AI）。${renderWaitNote()}`, 'ok')
    } else {
      toast(`已送出重壓（免重跑 AI，只重新產生字幕與封裝）。${renderWaitNote()}`, 'ok')
    }
    watchRender(r.ticket.ticket_id)
  } catch (e) {
    if (e.message !== 'conflict') toast(`套用失敗：${e.message}`, 'err')
  } finally { btn.disabled = false }
}


function watchRender (ticketId) {
  const box = $('#renderProgress')
  box.classList.remove('hidden')
  const ws = new WebSocket(`ws://${location.host}/ws/jobs/${ticketId}`)
  ws.onmessage = ev => {
    const m = JSON.parse(ev.data)
    if (m.type === 'stage_progress') {
      $('#renderBar').style.width = `${m.percent}%`
      $('#renderStage').textContent = STAGE_LABELS[m.stage] ?? m.stage
      $('#renderPct').textContent = `${m.percent}%　${m.message}`
    }
    if (m.type === 'finished') {
      ws.close()
      box.classList.add('hidden')
      if (m.ticket.status === 'done') onRenderDone()
      else if (m.ticket.status === 'failed') toast(`重壓失敗：${m.ticket.error ?? ''}`, 'err')
    }
  }
  ws.onerror = () => box.classList.add('hidden')
}


/** 換掉預覽影片的來源，保留播放位置、速度與播放狀態。
 *
 * ╔══════════════════════════════════════════════════════════════════════╗
 * ║ ★★ 換 src 之前要先「正式」暫停 ★★（2026-09-30 使用者回報「邊播邊按 ║
 * ║    產生成品，完成時預覽當掉，要重新整理才能繼續播」）                ║
 * ║                                                                      ║
 * ║ HTML 規範：換 src 時媒體元素會自己把 paused 設成 true，**但不發      ║
 * ║ pause 事件**。而這頁的兩條音軌與播放鈕全掛在 pause 事件上（見         ║
 * ║ wirePlaybackControls）—— 於是影片停了、按鈕還寫「⏸ 暫停」、兩條音軌 ║
 * ║ 在背景繼續唱，三者從此對不上。先呼叫 pause() 讓事件照常發，換好之後  ║
 * ║ 若原本在播就接著播。                                                  ║
 * ║ ★後端也有一半★ S8 原本直接覆寫正在播的 preview.mp4，見               ║
 * ║   s8_render.preview_staging。                                        ║
 * ║ ★速度也要放回去★ 換 src 會把 playbackRate 重設成 1（載入演算法），   ║
 * ║   ratechange 再把兩條音軌也拉回 1 —— 使用者選的 0.5× 就無聲消失了。  ║
 * ║ 2026-10-05 抽成共用函式：背景即時預覽也要換 src（見 updateBgPreview）。║
 * ╚══════════════════════════════════════════════════════════════════════╝
 */
async function swapVideoSrc (url) {
  const video = $('#video')
  const wasPlaying = !video.paused
  if (wasPlaying) video.pause()
  const t = video.currentTime
  const rate = video.playbackRate
  video.src = url
  const ready = await videoMetadataReady(video, 15000)
  if (ready) {
    video.currentTime = t
    if (video.playbackRate !== rate) video.playbackRate = rate
  }
  // ★接著播要等 seek 落定★ 直接 play() 會從換 src 後的 0 秒起跑一小段
  if (ready && wasPlaying) {
    if (video.seeking) await new Promise(r => video.addEventListener('seeked', r, { once: true }))
    video.play().catch(() => { /* 瀏覽器不讓自動播就停在原處，按一下播放即可 */ })
  }
  return ready
}


async function onRenderDone () {
  toast('重壓完成', 'ok')
  // ★壓完才有成品★ 這首原本沒有成品檔的話，「🎬 成品資料夾」是停用的，
  //   壓完要跟著放開 —— 不然使用者得重新整理才點得下去。
  try {
    S.job = await api(`/api/jobs/${encodeURIComponent(S.songId)}`)
  } catch { /* 拿不到就沿用舊的，下面只是更新按鈕狀態 */ }
  refreshOutputButton()
  // 底片換新了、裡面的模糊也換成目前這組 —— 即時近似那一層要重新判斷（通常就收掉了）
  renderHardsubApprox()
  // 換 src 的注意事項（先正式暫停、保留位置與速度）見 swapVideoSrc 的說明框
  await swapVideoSrc(previewUrl())
  try {
    const ass = await api(`/api/jobs/${encodeURIComponent(S.songId)}/subtitle.ass`, { raw: true })
    S.jassub?.setTrack(ass)
  } catch { /* 拿不到就沿用目前預覽的版本，不影響已經壓好的成品 */ }
  // ★底片換新了，背景預覽要重新判斷★ 通常就是同一組（收掉標籤）；
  //   重壓途中又點了別張卡的話，這裡會再換成那一張的背景預覽
  S.bgLiveShown = null
  hideBgStill()
  updateBgPreview()
}

export { LOW_CONF, escapeHtml, markLineReviewed, fmtMs, onApplyRender, renderLineList, retokenizeUntimed, swapVideoSrc,
         syncApplyButton, updateActiveLine }
