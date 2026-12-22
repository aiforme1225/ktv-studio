/* 介面中英切換（2026-10-29，使用者要求：國外使用者選英文時，整個 Web UI 都是英文）。
 *
 * ★做法：翻譯「畫面上的字」，不改各頁的程式★
 *   各頁照舊寫中文（HTML、JS 產生的字、後端傳回的訊息都一樣）。這支在英文模式下看著整頁 DOM：
 *   文字節點、title／placeholder／aria-label 等屬性一出現中文就查字典換成英文，
 *   之後 JS 再畫出來的東西也一樣（MutationObserver）。切回中文時把原文放回去。
 *   ——為什麼不在每個字串外面包 t()：全站約 2,000 段字、分散在 25 個檔，一個個改容易漏、容易弄壞功能；
 *   使用者要求「其他非必要部分請勿更動」。只有畫在 canvas 上的字、原生 confirm() 這種 DOM 看不到的，
 *   才在原處呼叫 t()。
 *
 * ★字典的鍵就是中文原文★（web/i18n/en.js）—— 原始碼裡看得到的那句中文就是鍵，好找、好對。
 *   鍵裡的三種記號（scripts/test_i18n.py 會檢查中英兩邊對得上）：
 *     {#}          任何數字（3、12.5、01:05）。比對時自動把數字換成 {#}，英文照順序填回
 *     {0} {1} …    任何一段文字（歌名、檔名、階段名稱）。抓到的那段如果本身也是中文介面字，會再翻一次
 *     ⟦a⟧…⟦/a⟧ ⟦a/⟧  一句話裡夾著 <b>、<code> 這類小標籤時，整句一起翻（a、b、c 依序是第幾個子元素）。
 *                  ⟦a/⟧ 是裡面沒有中文的子元素（數字、按鍵），原樣保留；⟦a⟧中文⟦/a⟧ 會換成英文那段
 *   ★子元素不重建★ 只換它裡面的字、搬動順序 —— 各頁 JS 手上拿著的元素參考（例如 #count）不會失效。
 *
 * ★舊歌的警告也能變英文★ 警告是做那首歌時寫進 job.json 的中文成品句；比對時把句子對回字典裡的
 *   句型（{0}／{#}），所以舊句子只要句型還在就翻得出來（使用者要求，2026-10-29）。對不上的維持中文。
 *
 * ★不翻的★ 使用者自己的內容（歌名、歌詞）不在字典裡，自然不會被換；整塊不想碰的元素加 translate="no"。
 *   使用說明頁（help.html）本來就有中英兩份，它的 .zh／.en 區塊也跳過，交給 help.js。
 *
 * 語言設定：localStorage 'ktv.lang'（與使用說明頁共用；舊的 'ktv.help.lang' 也認），網址 ?lang=en／zh 可指定，
 *   沒選過就看瀏覽器語言（中文 → 中文，其他 → 英文）。換語言時發 'langchange' 事件（畫 canvas 的地方聽它重畫）。
 */
import EN from '/static/i18n/en.js'

const KEY = 'ktv.lang'
const OLD_KEY = 'ktv.help.lang'          // 使用說明頁原本的設定，第一次升級時沿用
const CJK = /[㐀-鿿豈-﫿]/
const NUM = /\d+(?:[.,:]\d+)*/g
const ATTRS = ['title', 'placeholder', 'aria-label', 'alt', 'data-title-base', 'aria-description']
const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEXTAREA', 'CODE', 'PRE', 'NOSCRIPT', 'TEMPLATE'])
// 一句話裡可以夾的小標籤（整句一起翻）
const INLINE = new Set(['B', 'STRONG', 'I', 'EM', 'CODE', 'KBD', 'SPAN', 'A', 'SMALL', 'MARK', 'U', 'S',
  'SUB', 'SUP', 'BR', 'ABBR', 'OUTPUT', 'Q', 'TIME', 'VAR', 'SAMP',
  // 句尾附一顆小按鈕（「⚠ 這份歌詞看起來是台語…請改成台語。 [改成台語]」）也整句翻；
  //   按鈕元素本身不重建，onclick 還在。整句查不到時照舊逐段翻
  'BUTTON'])
const LETTERS = 'abcdefghijklmnopqrstuvwxyz'

/* ── 字典 ─────────────────────────────────────────────────────────── */
const EXACT = new Map()          // 不含 {0} 的鍵（含 {#} 的也在這裡，用「數字換成 {#}」之後查）
const TEMPLATES = []             // 含 {0}／{1} 的鍵：{ re, names, out, anchor }
const PIECES = new Map()         // 「§」開頭的鍵：只用在中英混雜的字串（見 piecewise），不單獨比對
const esc = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
for (const [k, v] of Object.entries(EN)) {
  if (k.startsWith('§')) { PIECES.set(norm(k.slice(1)), v); continue }
  const key = norm(k)
  if (!/\{\d+\}/.test(key)) { EXACT.set(key, v); continue }
  const names = []
  const src = key.split(/(\{#\}|\{\d+\})/).map(p => {
    if (p === '{#}') { names.push('#'); return '(\\d+(?:[.,:]\\d+)*)' }
    const m = /^\{(\d+)\}$/.exec(p)
    // (.*?) 可以是空的：後端常把兩段接在一起（「（{1}{2}）」，{2} 常是空字串），
    //   用 (.+?) 會把第一段硬切一個字給 {1}
    if (m) { names.push(m[1]); return '(.*?)' }
    return esc(p)
  }).join('')
  // 先用一段固定的中文篩一下，不用每個句型都跑正規式。★固定的中文合計至少兩個字★
  //   （「第 {#} 行 {0}」這種兩段各一個字也算），不然只剩 {0} 的句型會把歌詞誤配
  const fixed = key.replace(/\{#\}|\{\d+\}|⟦\/?[a-z]\/?⟧/g, '\n').split('\n').filter(p => CJK.test(p))
  const anchor = fixed.sort((a, b) => b.length - a.length)[0] || ''
  if ((fixed.join('').match(/[㐀-鿿]/g) || []).length < 2) continue
  TEMPLATES.push({ re: new RegExp('^' + src + '$', 's'), names, out: v, anchor,
    fixed: key.replace(/\{#\}|\{\d+\}/g, '').length })
}
// ★固定的字越多的句型越先比★「第{0}行「{1}」早了 {2} 秒」要比「第{0}行「{1}」{2}秒」先試，
//   不然 {2} 會把「早了」吃進去（兩個都對得上時，取比較具體的那個）
TEMPLATES.sort((a, b) => b.fixed - a.fixed)

function norm (s) { return String(s).replace(/\s+/g, ' ').trim() }

/** 一句中文 → 英文；查不到回 null。數字、{0} 參數、⟦a⟧ 記號都處理。 */
function lookup (s, depth = 0) {
  if (!s || !CJK.test(s)) return null
  const hit = EXACT.get(s)
  if (hit !== undefined) return hit
  const nums = s.match(NUM)
  if (nums) {
    const g = EXACT.get(s.replace(NUM, '{#}'))
    if (g !== undefined) { let i = 0; return g.replace(/\{#\}/g, () => nums[i++] ?? '') }
  }
  if (depth > 2) return null
  for (const T of TEMPLATES) {
    if (!s.includes(T.anchor)) continue
    const m = T.re.exec(s)
    if (!m) continue
    const vals = {}
    const hashes = []
    T.names.forEach((n, i) => {
      if (n === '#') hashes.push(m[i + 1])
      else vals[n] = m[i + 1]
    })
    let hi = 0
    return T.out.replace(/\{#\}/g, () => hashes[hi++] ?? '')
      .replace(/\{(\d+)\}/g, (_, n) => {
        const v = vals[n] ?? ''
        // 代入的那段也可能是幾段接起來的（「…MB　重複 1 個（工作區已有一份）」）→ 也試著拼接（只在最外層）
        return CJK.test(v) ? (lookup(norm(v), depth + 1) ?? (depth === 0 ? compose(norm(v)) : null) ?? v) : v
      })
  }
  return depth === 0 ? (compose(s) ?? piecewise(s)) : null
}

/** ★程式把幾段字接成一句★（例：`改過設定後按「重新壓制」才會套用到成品；<b>不會重跑 AI</b>，也不會重新下載。`、
 *  `表單顯示的是…上次的設定。${這首另有幾項調整}${要重做這首…}`）字典是照原始碼裡的每一段登記的，
 *  整句對不上。這裡在標點與 ⟦a⟧ 記號處切開，找一種切法讓★每一段都查得到★，再接回去。
 *  ★任何一段查不到就整句放棄★（回 null，維持中文）—— 歌詞剛好每一段都在字典裡的機會極低，不會被誤翻。
 *  沒有中文的段落（數字、檔名、英文）原樣保留；全形標點換成英文標點。 */
const CUT_AFTER = '。；，：！？）」〉』、 　'
const CUT_BEFORE = '（「〈『'
const PUNCT = { '。': '. ', '；': '; ', '，': ', ', '：': ': ', '！': '! ', '？': '? ', '、': ', ',
  '（': ' (', '）': ') ', '「': ' “', '」': '” ', '〈': ' “', '〉': '” ', '『': ' “', '』': '” ', '　': ' ' }
const composed = new Map()        // 結果快取（佇列每幾秒重畫一次，同樣的字不要每次重算）
function compose (s, inner = false) {
  if (s.length > 800) return null
  const ck = (inner ? '1' : '0') + s
  if (composed.has(ck)) return composed.get(ck)
  if (composed.size > 5000) composed.clear()
  const r = composeRaw(s, inner)
  composed.set(ck, r)
  return r
}
function composeRaw (s, inner) {
  // 切點：標點之後、左括號之前、⟦…⟧ 記號兩側
  const cuts = new Set([0, s.length])
  for (let i = 0; i < s.length; i++) {
    if (CUT_AFTER.includes(s[i])) cuts.add(i + 1)
    // 括號兩側都切：「（停在預覽時…）」裡面那句要能單獨查
    if (CUT_BEFORE.includes(s[i])) { cuts.add(i); cuts.add(i + 1) }
    if ('）」〉』'.includes(s[i])) cuts.add(i)
  }
  for (const m of s.matchAll(/⟦\/?[a-z]\/?⟧/g)) { cuts.add(m.index); cuts.add(m.index + m[0].length) }
  const pos = [...cuts].sort((a, b) => a - b)
  if (pos.length > 80) return null
  // 一段的英文：字典（不再往下拆）→ 整段是 ⟦a⟧中文⟦/a⟧ 就翻裡面 → 沒有中文就原樣（標點換英文）
  const piece = frag => {
    const k = norm(frag)
    if (!k) return frag
    const mk = /^⟦([a-z])⟧([\s\S]*)⟦\/\1⟧$/.exec(k)
    if (mk) {
      const inEn = CJK.test(mk[2]) ? (lookup(norm(mk[2]), 1) ?? (inner ? null : compose(norm(mk[2]), true))) : mk[2]
      return inEn == null ? null : `⟦${mk[1]}⟧${inEn}⟦/${mk[1]}⟧`
    }
    if (/⟦/.test(k) && !/^⟦[a-z]\/⟧$|^⟦\/?[a-z]⟧$/.test(k)) return null
    if (!CJK.test(k)) return [...frag].map(c => PUNCT[c] ?? c).join('')
    return lookup(k, 1)
  }
  // 動態規劃：best[i] = 前 i 個字的英文（段數最少的那種切法）
  const best = new Map([[0, { en: [], n: 0 }]])
  for (let b = 1; b < pos.length; b++) {
    for (let a = 0; a < b; a++) {
      const prev = best.get(pos[a])
      if (!prev) continue
      const en = piece(s.slice(pos[a], pos[b]))
      if (en == null) continue
      const cur = best.get(pos[b])
      if (!cur || prev.n + 1 < cur.n) best.set(pos[b], { en: [...prev.en, en], n: prev.n + 1 })
    }
  }
  const all = best.get(s.length)
  // 只有一段＝整句本來就查得到（前面已經查過）或是沒中文，不算
  if (!all || all.n < 2) return null
  // 記號段是空殼（⟦a⟧ 開頭、⟦/a⟧ 結尾分開切）時要接得起來：上面 piece 只接受完整的 ⟦a⟧…⟦/a⟧，
  //   分開的單獨記號原樣保留
  let out = ''
  for (const e of all.en) {
    if (out && /[A-Za-z0-9.,;:!?)”]$/.test(out) && /^[A-Za-z0-9(“⟦]/.test(e)) out += ' '
    out += e
  }
  // 標點前面多出來的空白拿掉（只限標點後面接空白或結尾，「.lrc ▸ .srt」這種不動）
  return out.replace(/ {2,}/g, ' ').replace(/ ([.,;:!?)”])(?=\s|$|⟦)/g, '$1').replace(/\( /g, '(').trim()
}

/** 中英混雜的字串（程式把★已經翻好的字★和中文接在一起，例如 `${組名}的${欄位名}（色碼）`、
 *  `人聲分離：${選項}`）：把每一段中文分別查字典（含 § 開頭的接合詞），查到的換掉。
 *  ★只處理已經有英文字母的字串★ 純中文（例如歌詞）不會走到這裡。一段都換不掉就回 null。 */
const RUN = /[　-〿＀-￯㐀-鿿\d\s.,:%+\-–—×]*[㐀-鿿][　-〿＀-￯㐀-鿿\d\s.,:%+\-–—×]*/g
function piecewise (s) {
  if (!/[A-Za-z]/.test(s)) return null
  let hit = false
  const one = k => {
    let en = lookup(k, 3) ?? PIECES.get(k)
    if (en == null) {
      const nums = k.match(NUM)
      const g = nums && PIECES.get(k.replace(NUM, '{#}'))
      if (g != null) { let i = 0; en = g.replace(/\{#\}/g, () => nums[i++] ?? '') }
    }
    return en
  }
  const out = s.replace(RUN, run => {
    // 這一段前面可能黏著英文那邊的「% 」「: 」，查不到就去掉再查一次（去掉的留在前面）
    const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(run)
    let pre = m[1], k = norm(m[2])
    let en = one(k)
    if (en == null) {
      const lead = /^[\s.,:%+\-–—×\d]+/.exec(k)
      if (lead) { pre += lead[0]; k = k.slice(lead[0].length); en = one(norm(k)) }
    }
    if (en == null) return run
    hit = true
    return pre + en + m[3]
  })
  return hit ? out.replace(/ {2,}/g, ' ') : null
}

/* ── 對外：給 canvas、confirm() 這種 DOM 看不到的地方用 ─────────────────── */
let LANG = pickLang()
export function getLang () { return LANG }

/** 中文介面字 → 目前語言。中文模式原樣回傳；英文查不到也原樣回傳（寧可顯示中文，不要空白）。 */
export function t (s) {
  if (LANG !== 'en' || s == null) return s
  const str = String(s)
  const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(str)
  const hit = lookup(norm(m[2]))
  return hit == null ? str : m[1] + hit + m[3]
}

/** 多行字串（原生 confirm() 的內容）：逐行翻。 */
export function tLines (s) {
  return LANG !== 'en' || s == null ? s : String(s).split('\n').map(t).join('\n')
}

function pickLang () {
  try {
    const q = new URLSearchParams(location.search).get('lang')
    if (q === 'en' || q === 'zh') return q
    const saved = localStorage.getItem(KEY) || localStorage.getItem(OLD_KEY)
    if (saved === 'en' || saved === 'zh') return saved
  } catch { /* 隱私模式讀不到就看瀏覽器 */ }
  return /^zh\b/i.test(navigator.language || '') ? 'zh' : 'en'
}

/* ── DOM 翻譯 ─────────────────────────────────────────────────────── */
const origText = new WeakMap()     // Text → 原本的中文
const origAttr = new WeakMap()     // Element → Map(屬性 → 原本的中文)
const origSeg = new WeakMap()      // Element → { nodes: 原本的子節點陣列, texts: Map(子元素 → 原文字) }
const touched = new Set()          // 換過字的節點（切回中文時逐一放回；已離開頁面的順手清掉）
export const missing = new Set()   // 英文模式下查不到的字（測試與補字典用：window.__i18nMissing）

function skipped (el) {
  for (let e = el; e && e.nodeType === 1; e = e.parentElement) {
    if (SKIP_TAGS.has(e.tagName) || e.isContentEditable) return true
    if (e.getAttribute('translate') === 'no') return true
    const c = e.classList
    if (c && (c.contains('zh') || c.contains('en'))) return true     // 使用說明頁的雙語區塊
  }
  return false
}

/** 這個元素能不能「整句翻」：自己有中文字、子元素都是小標籤、子元素裡面只有文字。 */
function segInfo (el) {
  if (!el.firstChild || el.childNodes.length > 40) return null
  let hasEl = false, hasCJKText = false
  for (const n of el.childNodes) {
    if (n.nodeType === 3) { if (CJK.test(n.data)) hasCJKText = true; continue }
    if (n.nodeType !== 1) return null
    if (!INLINE.has(n.tagName)) return null
    for (const c of n.childNodes) if (c.nodeType !== 3) return null
    hasEl = true
  }
  if (!hasEl || !hasCJKText) return null
  let key = '', i = 0
  const kids = []
  for (const n of el.childNodes) {
    if (n.nodeType === 3) { key += n.data; continue }
    const L = LETTERS[i++] || 'z'
    kids.push(n)
    // <br> 也是 ⟦x/⟧：英文那句要自己決定換行放哪裡
    key += CJK.test(n.textContent) ? `⟦${L}⟧${n.textContent}⟦/${L}⟧` : `⟦${L}/⟧`
  }
  return { key: norm(key), kids }
}

function applySeg (el, info, en) {
  const nodes = [...el.childNodes]
  const texts = new Map()
  const out = []
  // 英文那句拆成：文字、⟦a⟧中文那段的英文⟦/a⟧、⟦a/⟧
  const re = /⟦([a-z])⟧([\s\S]*?)⟦\/\1⟧|⟦([a-z])\/⟧/g
  let last = 0, m
  const used = new Set()
  const kidOf = L => info.kids[LETTERS.indexOf(L)]
  while ((m = re.exec(en))) {
    if (m.index > last) out.push(document.createTextNode(en.slice(last, m.index)))
    const k = kidOf(m[1] || m[3])
    if (k && !used.has(k)) {
      used.add(k)
      if (m[1] && k.tagName !== 'BR') { texts.set(k, k.textContent); k.textContent = m[2] }
      out.push(k)
    }
    last = re.lastIndex
  }
  if (last < en.length) out.push(document.createTextNode(en.slice(last)))
  // 英文沒用到的子元素（例如換行 <br>）照原順序接在後面，不要讓 JS 找不到它
  for (const k of info.kids) if (!used.has(k)) out.push(k)
  // texts 記「中文原文＋換上的英文」：切回中文時，子元素的字還是我們換上的英文才放回中文；
  //   各頁 JS 之後自己改過它（例如 #count 的數字）就留著新的，不要放回舊值
  for (const [k, zh] of texts) texts.set(k, { zh, en: k.textContent })
  origSeg.set(el, { nodes, texts })
  el.replaceChildren(...out)
  touched.add(el)
}

const setText = new WeakMap()      // Text → 我們換上的英文（還是這句就表示已經翻過，不要再翻一次）
const setAttr = new WeakMap()      // Element → Map(屬性 → 我們換上的英文)

function doText (n) {
  const raw = n.data
  if (!CJK.test(raw) || skipped(n.parentElement)) return
  // ★已經是我們換上的英文就不要再翻★（英文裡可能留著「台語」這種原樣保留的字；
  //   再翻一次會把英文當成原文記下來，切回中文時就放不回中文了）
  if (setText.get(n) === raw) return
  const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(raw)
  const s = norm(m[2])
  const en = lookup(s)
  if (en == null) { missing.add(s.replace(NUM, '{#}')); return }
  origText.set(n, raw)
  // 前後的全形空白（中文排版用的「字級　預設 180」）英文換成一般空白 —— 跟整句翻的結果一樣
  n.data = m[1].replace(/　/g, ' ') + en + m[3].replace(/　/g, ' ')
  setText.set(n, n.data)
  touched.add(n)
}

function doAttrs (el) {
  for (const a of ATTRS) {
    const v = el.getAttribute(a)
    if (!v || !CJK.test(v)) continue
    if (a === 'value') continue
    if (setAttr.get(el)?.get(a) === v) continue          // 我們換上的英文（同 doText）
    const en = lookup(norm(v))
    if (en == null) { missing.add(norm(v).replace(NUM, '{#}')); continue }
    let m = origAttr.get(el)
    if (!m) origAttr.set(el, (m = new Map()))
    m.set(a, v)
    el.setAttribute(a, en)
    let sm = setAttr.get(el)
    if (!sm) setAttr.set(el, (sm = new Map()))
    sm.set(a, en)
    touched.add(el)
  }
  // <input type=button value="中文">
  if (el.tagName === 'INPUT' && /^(button|submit|reset)$/i.test(el.type) && CJK.test(el.value)) {
    const en = lookup(norm(el.value))
    if (en != null) {
      let m = origAttr.get(el)
      if (!m) origAttr.set(el, (m = new Map()))
      m.set('value', el.value); el.value = en; touched.add(el)
    }
  }
}

/** 一整棵子樹換成英文。 */
function translateTree (root) {
  if (LANG !== 'en' || !root) return
  if (root.nodeType === 3) { doText(root); return }
  if (root.nodeType !== 1 && root.nodeType !== 9) return
  const start = root.nodeType === 9 ? root.documentElement : root
  if (skipped(start)) return
  const walk = el => {
    doAttrs(el)
    if (SKIP_TAGS.has(el.tagName) || el.getAttribute('translate') === 'no' || el.isContentEditable) return
    if (el.classList.contains('zh') || el.classList.contains('en')) return
    // 整句已經換過（裡面是我們排好的英文）就不要再翻一次
    if (origSeg.has(el)) return
    // ★帶 ** 重點記號的句子（警告）★ common.fmtWarning 把原句（含 **）放在 data-i18n-md，
    //   畫面上是中文＋<b>；英文模式整句查字典、** 換成 <b>。
    //   （原本在 fmtWarning 當下就翻好，換語言時不會跟著換 —— 2026-10-29 使用者回報）
    if (el.dataset.i18nMd != null) {
      const en = lookup(norm(el.dataset.i18nMd))
      if (en == null) { missing.add(norm(el.dataset.i18nMd).replace(NUM, '{#}')); return }
      origSeg.set(el, { nodes: [...el.childNodes], texts: new Map() })
      el.innerHTML = htmlEsc(en).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
      touched.add(el)
      return
    }
    // ★擠不下的地方用短一點的英文★ 元素上寫 data-en="短版"，英文模式整個元素的字換成它
    //   （字幕時間軸頁的控制列：「Backing track」換成「Backing」才放得進一排，影片才不會變小）
    if (el.dataset.en && CJK.test(el.textContent) && !origSeg.has(el)) {
      origSeg.set(el, { nodes: [...el.childNodes], texts: new Map() })
      el.textContent = el.dataset.en
      touched.add(el)
      return
    }
    const seg = segInfo(el)
    if (seg) {
      const en = lookup(seg.key)
      // 整句翻的時候不會往下走，子元素的 title 等屬性要在這裡翻（例：標題列裡的按鈕提示）
      if (en != null) { applySeg(el, seg, en); for (const k of seg.kids) doAttrs(k); return }
      missing.add(seg.key.replace(NUM, '{#}'))
    }
    for (const n of [...el.childNodes]) {
      if (n.nodeType === 3) doText(n)
      else if (n.nodeType === 1) walk(n)
    }
  }
  walk(start)
}

function htmlEsc (s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c])
}

/** 一個「整句換過」的元素放回中文。子元素的字只有還是我們換上的英文才放回（JS 之後改過的留著）。 */
function unseg (el) {
  const seg = origSeg.get(el)
  if (!seg) return
  for (const [k, v] of seg.texts) if (k.textContent === v.en) k.textContent = v.zh
  el.replaceChildren(...seg.nodes)
  origSeg.delete(el)
}

/** 切回中文：把換過的字放回去。 */
function restoreAll () {
  for (const n of touched) {
    if (n.nodeType === 3) {
      const o = origText.get(n)
      // 還是我們換上的英文才放回；JS 之後自己改過（不是我們的字）就留著
      if (o != null && n.data === setText.get(n)) n.data = o
      origText.delete(n)
      setText.delete(n)
      continue
    }
    unseg(n)
    const am = origAttr.get(n)
    if (am) {
      for (const [a, v] of am) a === 'value' ? (n.value = v) : n.setAttribute(a, v)
      origAttr.delete(n)
      setAttr.delete(n)
    }
  }
  touched.clear()
}

/* ── 對外：各頁 JS 要「讀回畫面上的字再寫回去」時用 ─────────────────────
 * 例：製作頁卡片標題先記下原標題、之後再放回去。英文模式下直接讀 textContent 會讀到英文，
 * 寫回去之後那段就變成「JS 自己寫的英文」，切回中文時放不回中文（2026-10-29 使用者回報「Background」）。
 * 這兩支回傳原本的中文（沒翻過的就是目前的字）。skip(el) 為真的子元素不算進去。 */
export function srcText (n, skip) {
  if (!n) return ''
  if (n.nodeType === 3) return origText.get(n) ?? n.data
  if (n.nodeType !== 1) return ''
  if (skip && skip(n)) return ''
  const seg = origSeg.get(n)
  const kids = seg ? seg.nodes : [...n.childNodes]
  return kids.map(k => {
    const v = seg && k.nodeType === 1 && seg.texts.get(k)
    if (v) return skip && skip(k) ? '' : (k.textContent === v.en ? v.zh : k.textContent)
    return srcText(k, skip)
  }).join('')
}
export function srcAttr (el, a) {
  if (!el) return null
  const v = el.getAttribute(a)
  const o = origAttr.get(el)?.get(a)
  return o != null && v === setAttr.get(el)?.get(a) ? o : v
}

/* ── 看著頁面變動（各頁 JS 之後畫的東西）───────────────────────────── */
let busy = false
const mo = new MutationObserver(recs => {
  if (LANG !== 'en' || busy) return
  busy = true
  // 一個節點屬於哪個「整句換過」的元素（它自己、或它是那句裡的子元素）
  const hostOf = n => n && origSeg.has(n) ? n : (n?.parentElement && origSeg.has(n.parentElement) ? n.parentElement : null)
  try {
    for (const r of recs) {
      if (r.type === 'characterData') {
        const p = r.target.parentElement
        if (!CJK.test(r.target.data) || !p) continue
        // 一句話裡的某一段被改成中文 → 先放回中文原句（改過的那段留著新的字）再整句重翻
        const host = hostOf(p)
        if (host) { unseg(host); translateTree(host) } else if (segInfo(p)) { translateTree(p) } else doText(r.target)
      } else if (r.type === 'attributes') {
        doAttrs(r.target)
      } else {
        const t = r.target
        if (t.nodeType !== 1 || t === document.documentElement) { for (const n of r.addedNodes) translateTree(n); continue }
        if (origSeg.has(t)) {
          // 整句換過的元素被 JS 換掉內容（innerHTML／textContent）→ 舊的原文作廢，照新內容重翻
          origSeg.delete(t); translateTree(t)
        } else if (hostOf(t)) {
          // 那句裡的子元素被 JS 改了字（例如 <b id="count">）→ 同 characterData
          const host = hostOf(t); unseg(host); translateTree(host)
        } else if (segInfo(t)) translateTree(t)
        else for (const n of r.addedNodes) translateTree(n)
      }
    }
  } finally {
    busy = false
    // ★丟掉我們自己換字造成的變動紀錄★ 不然下一輪會把我們換上的英文當成新內容再翻一次
    //   （這段期間只有我們的程式在跑，佇列裡只會是我們自己的變動）
    mo.takeRecords()
  }
  // 已經離開頁面的節點不要一直留著
  if (touched.size > 20000) for (const n of touched) if (!n.isConnected) touched.delete(n)
})

/* ── 頁首的語言下拉選單（五頁＋使用說明頁共用）──────────────────────── */
export function setLang (lang) {
  const l = lang === 'en' ? 'en' : 'zh'
  try { localStorage.setItem(KEY, l) } catch { /* 存不了就只有這一頁 */ }
  if (l === LANG) return
  LANG = l
  document.documentElement.lang = l === 'en' ? 'en' : 'zh-Hant'
  if (l === 'en') translateTree(document)
  else restoreAll()
  mo.takeRecords()                 // 換字本身的變動不用再看一次（同 MutationObserver 結尾）
  for (const s of document.querySelectorAll('select.lang-select')) s.value = l
  syncSponsor()
  dispatchEvent(new Event('langchange'))
}

/* ── 頁首的贊助按鈕（2026-12-07）：中文介面連 Portaly、英文介面連 Ko-fi ──────────
   ★網址只寫在這裡★（六頁的 <a class="sponsor-link"> 都不寫 href，由這裡依語言填；
   scripts/test_sponsor_links.py 鎖住）。按鈕文字與說明照一般字串走字典 */
export const SPONSOR_URL = { zh: 'https://portaly.cc/aiforme1225', en: 'https://ko-fi.com/aiforme1225' }
function syncSponsor () {
  for (const a of document.querySelectorAll('a.sponsor-link')) a.href = SPONSOR_URL[LANG]
}

/* 手機寬度（≤640）語言選單的選項顯示短字「中文／EN」—— 頁首要騰出位置給贊助按鈕，維持一排
   （選項是 translate="no"，翻譯器不會動它們；轉向或拉寬視窗時換回全名） */
const LANG_LABEL = { long: { zh: '繁體中文', en: 'English' }, short: { zh: '中文', en: 'EN' } }
const narrow = matchMedia('(max-width: 640px)')
function syncLangLabels () {
  const t = LANG_LABEL[narrow.matches ? 'short' : 'long']
  for (const s of document.querySelectorAll('select.lang-select')) {
    for (const o of s.options) if (t[o.value]) o.textContent = t[o.value]
  }
}

function initSelect () {
  for (const s of document.querySelectorAll('select.lang-select')) {
    s.value = LANG
    s.addEventListener('change', () => setLang(s.value))
  }
  syncLangLabels()
  narrow.addEventListener('change', syncLangLabels)
  syncSponsor()
}

/* ── 啟動 ─────────────────────────────────────────────────────────── */
document.documentElement.lang = LANG === 'en' ? 'en' : 'zh-Hant'
if (LANG === 'en') translateTree(document)
initSelect()
mo.observe(document.documentElement, {
  subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS,
})
document.documentElement.classList.remove('i18n-pending')     // i18n-boot.js 先藏起來避免閃中文
window.__i18nMissing = missing                                   // 測試與補字典用
window.__i18nLookup = s => lookup(norm(s))                       // 測試用：這句查得到嗎（scripts/test_i18n.py）
