// ═══════════════════════════════════════════════════════════════════════════
// 字幕時間軸頁的快捷鍵（2026-09-24 使用者要求：每顆按鈕都能自訂組合鍵）
//
// ★這支檔案只放「純邏輯」★ 不碰 DOM、不發請求 —— 動作清單、組合鍵的判讀
//   與顯示、衝突檢查。好處是 node 可以直接 import 來測（見
//   scripts/test_shortcuts.py），畫面怎麼長則留在 editor.js。
//
// ╔═════════════════════════════════════════════════════════════════════════╗
// ║ ★★ 用 KeyboardEvent.code，不用 key ★★                                   ║
// ║                                                                         ║
// ║ 舊的鍵盤處理寫的是 `e.key === '['`，結果「Shift＋[ 粗調 100ms」從來沒   ║
// ║ 生效過 —— 按住 Shift 時 `[` 的 key 是「{」，比對永遠失敗（2026-09-24     ║
// ║ 做這個功能時才發現）。key 還會跟著輸入法變；code 是實體按鍵的位置，     ║
// ║ Shift、大小寫、輸入法都改不動它。                                       ║
// ╚═════════════════════════════════════════════════════════════════════════╝
//
// 組合鍵字串：修飾鍵依固定順序（Ctrl、Alt、Shift、Meta）＋ 一個 code，用 + 串起來。
//   例：`BracketLeft`、`Alt+BracketLeft`、`Ctrl+KeyZ`。空字串＝未設定。
//   ★格式與後端 app/core/prefs.py 的 _COMBO 正規式一致★ 兩邊要一起改。
// ═══════════════════════════════════════════════════════════════════════════

export const MODS = ['Ctrl', 'Alt', 'Shift', 'Meta']

/**
 * 所有可以設定快捷鍵的動作。
 *
 *   id      存進偏好檔的代號（★改名等於清掉使用者的設定，不要亂改★）
 *   group   設定視窗裡的分組標題
 *   label   給人看的名稱
 *   key     內建組合鍵；空字串＝內建不指定（使用者要用再自己設）
 *   step    true＝這是「推一格」的動作：按住 Shift 會改用粗調步距
 *           （所以不必、也不該把 Shift＋同一個鍵另外設給別的動作）
 *   repeat  true＝按住不放時連續觸發（推一格、選上／下一個字）；
 *           其餘動作（播放、鎖定、重壓…）忽略自動重複，免得按久一點就來回切換
 *   page    'timeline'＝只在字幕時間軸頁有意義；沒寫＝樣式設定頁也適用
 *
 * ★內建值刻意保守★ 原本就有的鍵（空白鍵、P、←→、[ ]、Ctrl＋Z、Esc）照舊；
 *   新增的動作只給「一看就懂、不會誤觸」的鍵，其餘留空讓使用者自己挑。
 */
export const ACTIONS = Object.freeze([
  { id: 'playPause', group: '播放', label: '播放／暫停', key: 'Space' },
  { id: 'audition', group: '播放', label: '試聽選取的字（播放中再按一次＝停）', key: 'KeyP', page: 'timeline' },
  { id: 'seekBack', group: '播放', label: '倒退 5 秒', key: '', repeat: true },
  { id: 'seekFwd', group: '播放', label: '快轉 5 秒', key: '', repeat: true },
  { id: 'prevLine', group: '播放', label: '跳到上一行', key: '', repeat: true },
  { id: 'nextLine', group: '播放', label: '跳到下一行', key: '', repeat: true },
  { id: 'trackToggle', group: '播放', label: '切換音軌（純伴奏 ⇄ 原始音軌）', key: '' },

  { id: 'prevWord', group: '選取', label: '改選前一個字', key: 'Comma', repeat: true, page: 'timeline' },
  { id: 'nextWord', group: '選取', label: '改選下一個字', key: 'Period', repeat: true, page: 'timeline' },
  { id: 'clearSelection', group: '選取', label: '取消選取（先取消行，再取消字）', key: 'Escape', page: 'timeline' },
  { id: 'selectAllLines', group: '選取', label: '行清單全選／取消全選', key: '', page: 'timeline' },
  // 問題跳轉（2026-10-10）：紅框、S6 警告的行、有人聲卻沒字幕的地方
  { id: 'prevIssue', group: '選取', label: '跳到上一個待確認的地方', key: '', repeat: true, page: 'timeline' },
  { id: 'nextIssue', group: '選取', label: '跳到下一個待確認的地方', key: '', repeat: true, page: 'timeline' },

  { id: 'moveLeft', group: '調整選取的字', label: '整個字往左移', key: 'ArrowLeft', step: true, repeat: true, page: 'timeline' },
  { id: 'moveRight', group: '調整選取的字', label: '整個字往右移', key: 'ArrowRight', step: true, repeat: true, page: 'timeline' },
  { id: 'startLeft', group: '調整選取的字', label: '起點往前（字變長）', key: 'BracketLeft', step: true, repeat: true, page: 'timeline' },
  { id: 'startRight', group: '調整選取的字', label: '起點往後（字變短）', key: 'Alt+BracketLeft', step: true, repeat: true, page: 'timeline' },
  { id: 'endLeft', group: '調整選取的字', label: '終點往前（字變短）', key: 'Alt+BracketRight', step: true, repeat: true, page: 'timeline' },
  { id: 'endRight', group: '調整選取的字', label: '終點往後（字變長）', key: 'BracketRight', step: true, repeat: true, page: 'timeline' },
  { id: 'shiftBack', group: '調整選取的字', label: '整批平移：往前（範圍與毫秒數看工具列）', key: '', repeat: true, page: 'timeline' },
  { id: 'shiftFwd', group: '調整選取的字', label: '整批平移：往後（範圍與毫秒數看工具列）', key: '', repeat: true, page: 'timeline' },
  { id: 'snapVad', group: '調整選取的字', label: '依人聲吸附', key: '', page: 'timeline' },
  { id: 'lockToggle', group: '調整選取的字', label: '鎖定／解鎖選取的字', key: '', page: 'timeline' },
  { id: 'splitWord', group: '調整選取的字', label: '拆字（時間平分）', key: '', page: 'timeline' },
  { id: 'mergeWord', group: '調整選取的字', label: '與後一個字合併', key: '', page: 'timeline' },

  { id: 'singerM', group: '聲部（選了行就套在行上，否則套在選取的字）', label: '👨 男聲', key: '', page: 'timeline' },
  { id: 'singerF', group: '聲部（選了行就套在行上，否則套在選取的字）', label: '👩 女聲', key: '', page: 'timeline' },
  { id: 'singerMF', group: '聲部（選了行就套在行上，否則套在選取的字）', label: '👥 合唱', key: '', page: 'timeline' },
  { id: 'singerClear', group: '聲部（選了行就套在行上，否則套在選取的字）', label: '— 清除聲部', key: '', page: 'timeline' },

  // ── 時間軸縮放（2026-10-04）＝ 與 － 是看圖、地圖軟體的慣例，一看就懂 ──
  { id: 'zoomIn', group: '檢視', label: '時間軸放大', key: 'Equal', repeat: true, page: 'timeline' },
  { id: 'zoomOut', group: '檢視', label: '時間軸縮小', key: 'Minus', repeat: true, page: 'timeline' },
  { id: 'zoomReset', group: '檢視', label: '時間軸回到 100%', key: '', page: 'timeline' },

  { id: 'undo', group: '其他', label: '復原', key: 'Ctrl+KeyZ', repeat: true, page: 'timeline' },
  { id: 'applyRender', group: '其他', label: '套用並重壓／產生成品', key: '' },

  // ── 打點模式（2026-10-02，§6.4.18）──────────────────────────────────────
  // ★scope: 'tap'＝只在字幕時間軸頁的「🎹 打點」模式生效★ 與上面那些動作分屬
  //   兩張對照表，所以空白鍵可以同時是「播放／暫停」與「打點」，互不衝突
  //   （衝突檢查只比同一個 scope，見 resolveBindings／checkCombo）。
  // ★打點鍵不連發★ 按住不放是「句末字按住到唱完」，不是連打（見 tapper.js）。
  { id: 'tapHit', group: '打點模式', label: '打點（逐句＝這一句開始；逐字＝這個字開始，句末字按住到唱完再放）', key: 'Space', page: 'timeline', scope: 'tap' },
  { id: 'tapHitAlt', group: '打點模式', label: '打點（第二個鍵，作用同上）', key: 'Enter', page: 'timeline', scope: 'tap' },
  { id: 'tapRedo', group: '打點模式', label: '重打這一句', key: 'KeyR', page: 'timeline', scope: 'tap' },
  { id: 'tapPrevLine', group: '打點模式', label: '上一句', key: 'ArrowUp', repeat: true, page: 'timeline', scope: 'tap' },
  { id: 'tapNextLine', group: '打點模式', label: '下一句', key: 'ArrowDown', repeat: true, page: 'timeline', scope: 'tap' },
  { id: 'tapRewind', group: '打點模式', label: '倒退 5 秒', key: 'ArrowLeft', repeat: true, page: 'timeline', scope: 'tap' },
  { id: 'tapForward', group: '打點模式', label: '快轉 5 秒', key: 'ArrowRight', repeat: true, page: 'timeline', scope: 'tap' },
  { id: 'tapPause', group: '打點模式', label: '暫停／繼續播放', key: 'KeyP', page: 'timeline', scope: 'tap' },
  { id: 'tapAlign', group: '打點模式', label: '對齊已打點的句子', key: '', page: 'timeline', scope: 'tap' },
])

/** 動作屬於哪一張對照表：'tap'＝打點模式，其餘一律 'main'。 */
export function scopeOf (a) { return a?.scope === 'tap' ? 'tap' : 'main' }

export const ACTION_IDS = new Set(ACTIONS.map(a => a.id))

/** 內建步距（毫秒）。★與 app/core/prefs.py 的 DEFAULTS 一致★ */
export const DEFAULT_STEPS = Object.freeze({ fine: 10, coarse: 100 })
export const STEP_LIMITS = Object.freeze({ min: 1, max: 5000 })

/**
 * 瀏覽器自己保留、網頁根本收不到（或收到也攔不住）的組合。
 * 錄製時遇到就拒收並說明原因 —— 否則使用者設好了卻「按了沒反應」，
 * 只會以為是這個功能壞掉。
 */
export const RESERVED = Object.freeze({
  Tab: '用來在按鈕之間移動焦點',
  'Shift+Tab': '用來在按鈕之間移動焦點',
  F5: '重新整理頁面',
  'Ctrl+KeyR': '重新整理頁面',
  'Ctrl+Shift+KeyR': '重新整理頁面',
  'Ctrl+KeyW': '關閉分頁',
  'Ctrl+KeyT': '開新分頁',
  'Ctrl+KeyN': '開新視窗',
  'Ctrl+Shift+KeyN': '開無痕視窗',
  'Ctrl+Tab': '切換分頁',
  'Ctrl+Shift+Tab': '切換分頁',
  'Alt+ArrowLeft': '回上一頁',
  'Alt+ArrowRight': '到下一頁',
  'Alt+F4': '關閉視窗',
  F11: '全螢幕',
  F12: '開發人員工具',
  'Ctrl+Shift+KeyI': '開發人員工具',
  'Ctrl+KeyL': '跳到網址列',
  'Ctrl+KeyP': '列印',
  'Ctrl+KeyS': '另存網頁',
})

// 純修飾鍵的 code —— 單獨按它們不算一個組合
const MODIFIER_CODES = /^(Control|Alt|Shift|Meta|OS)(Left|Right)?$|^(CapsLock|NumLock|ScrollLock|Fn|FnLock)$/

// ── code 拿不到時，從 key 反推（2026-09-24 實測抓到）───────────────────
// 實體鍵盤一定帶 code，但瀏覽器自動化、螢幕小鍵盤、遠端桌面、改鍵軟體
// 送出的按鍵事件常常 code 是空字串（實測自動化送「.」：code=''、key='.'）。
// 沒有這層的話，那些環境下快捷鍵整個失靈、而且不會有任何錯誤訊息。
// ★Shift 過的符號對回同一顆鍵★（「{」→ BracketLeft），規則與 code 一致：
//   Shift 由修飾鍵旗標表達，不靠字元本身。
const KEY_TO_CODE = {
  ' ': 'Space', Spacebar: 'Space', Esc: 'Escape',
  Left: 'ArrowLeft', Right: 'ArrowRight', Up: 'ArrowUp', Down: 'ArrowDown',
  '.': 'Period', '>': 'Period', ',': 'Comma', '<': 'Comma',
  '[': 'BracketLeft', '{': 'BracketLeft', ']': 'BracketRight', '}': 'BracketRight',
  '/': 'Slash', '?': 'Slash', '\\': 'Backslash', '|': 'Backslash',
  ';': 'Semicolon', ':': 'Semicolon', "'": 'Quote', '"': 'Quote',
  '`': 'Backquote', '~': 'Backquote', '-': 'Minus', _: 'Minus', '=': 'Equal', '+': 'Equal',
  '!': 'Digit1', '@': 'Digit2', '#': 'Digit3', $: 'Digit4', '%': 'Digit5',
  '^': 'Digit6', '&': 'Digit7', '*': 'Digit8', '(': 'Digit9', ')': 'Digit0',
}
const NAMED_KEYS = /^(Arrow(Left|Right|Up|Down)|Escape|Enter|Tab|Backspace|Delete|Insert|Home|End|PageUp|PageDown|F([1-9]|1[0-9]|2[0-4]))$/

export function codeFromKey (key) {
  if (!key || key === 'Unidentified' || key === 'Process' || key === 'Dead') return null
  if (/^[a-zA-Z]$/.test(key)) return `Key${key.toUpperCase()}`
  if (/^[0-9]$/.test(key)) return `Digit${key}`
  if (Object.hasOwn(KEY_TO_CODE, key)) return KEY_TO_CODE[key]
  if (NAMED_KEYS.test(key)) return key
  return null
}

/** 把一次按鍵轉成組合鍵字串。單按修飾鍵、輸入法組字中、認不出是哪顆鍵時回 null。 */
export function comboFromEvent (e) {
  if (!e || e.isComposing || e.keyCode === 229) return null   // 229＝輸入法處理中
  const code = e.code && e.code !== 'Unidentified' ? e.code : codeFromKey(e.key)
  if (!code || MODIFIER_CODES.test(code)) return null
  const parts = []
  if (e.ctrlKey) parts.push('Ctrl')
  if (e.altKey) parts.push('Alt')
  if (e.shiftKey) parts.push('Shift')
  if (e.metaKey) parts.push('Meta')
  parts.push(code)
  return parts.join('+')
}

/** 組合鍵字串是否合法（與後端 prefs._COMBO 同一條規則）。 */
export function isValidCombo (combo) {
  return combo === '' || /^(Ctrl\+)?(Alt\+)?(Shift\+)?(Meta\+)?[A-Za-z0-9]{1,24}$/.test(combo)
}

const CODE_LABEL = {
  Space: '空白鍵', Escape: 'Esc', Enter: 'Enter', Backspace: 'Backspace', Delete: 'Delete',
  Tab: 'Tab', Insert: 'Insert', Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
  ArrowLeft: '←', ArrowRight: '→', ArrowUp: '↑', ArrowDown: '↓',
  BracketLeft: '[', BracketRight: ']', Comma: ',', Period: '.', Slash: '/', Backslash: '\\',
  Semicolon: ';', Quote: "'", Backquote: '`', Minus: '-', Equal: '=', IntlBackslash: '\\',
  NumpadAdd: '數字鍵 +', NumpadSubtract: '數字鍵 -', NumpadMultiply: '數字鍵 *',
  NumpadDivide: '數字鍵 /', NumpadDecimal: '數字鍵 .', NumpadEnter: '數字鍵 Enter',
}

/** 給人看的寫法：`Alt+BracketLeft` → `Alt + [`。空字串回「未設定」。 */
export function formatCombo (combo) {
  if (!combo) return '未設定'
  return combo.split('+').map(p => {
    if (p === 'Meta') return 'Win'
    if (MODS.includes(p)) return p
    if (/^Key[A-Z]$/.test(p)) return p.slice(3)
    if (/^Digit[0-9]$/.test(p)) return p.slice(5)
    if (/^Numpad[0-9]$/.test(p)) return `數字鍵 ${p.slice(6)}`
    return CODE_LABEL[p] ?? p
  }).join(' + ')
}

/** 內建組合鍵（id → combo）。 */
export function defaultBindings () {
  return Object.fromEntries(ACTIONS.map(a => [a.id, a.key]))
}

/**
 * 內建值 ＋ 使用者覆寫 → 實際生效的對照表。
 *
 * ★覆寫只存「改過的」★ 沒出現在 overrides 的動作用內建值 —— 內建值日後
 *   調整時，沒改過的人會自動跟上，不會被一份舊快照釘住。
 * ★撞鍵時先到先得，並回報★ 正常情況設定視窗會擋下撞鍵；會走到這裡的是
 *   「舊的覆寫 ＋ 新版的內建值」剛好撞上，或手改偏好檔。同一個鍵觸發兩個
 *   動作最糟，所以只留一個，另一個列進 conflicts 讓畫面告訴使用者。
 */
export function resolveBindings (overrides = {}, scope = 'main') {
  const byAction = defaultBindings()
  for (const [id, combo] of Object.entries(overrides || {})) {
    if (ACTION_IDS.has(id) && typeof combo === 'string' && isValidCombo(combo)) byAction[id] = combo
  }
  const byCombo = new Map()
  const conflicts = []
  // ★只看這個 scope 的動作★ 打點模式的空白鍵與一般的空白鍵各自生效（見 ACTIONS）
  for (const a of ACTIONS.filter(x => scopeOf(x) === scope)) {
    const c = byAction[a.id]
    if (!c) continue
    if (byCombo.has(c)) {
      conflicts.push({ combo: c, kept: byCombo.get(c), dropped: a.id })
      byAction[a.id] = ''
      continue
    }
    byCombo.set(c, a.id)
  }
  return { byAction, byCombo, conflicts }
}

/** 與內建值不同的才留下（存進偏好檔的就是這份）。 */
export function diffFromDefaults (byAction) {
  const out = {}
  for (const a of ACTIONS) {
    const c = byAction[a.id] ?? a.key
    if (c !== a.key) out[a.id] = c
  }
  return out
}

/**
 * 這次按鍵對應到哪個動作。回傳 `{ id, coarse }` 或 null。
 *
 * 比對順序：
 *   ① 完全相符
 *   ② 按著 Shift、而拿掉 Shift 之後對到一個 step 動作 → 那個動作的粗調
 *      （Shift＋← ＝ 整字往左 100ms；舊版寫在 onKeydown 裡的就是這條規則）
 *   ③ Mac 的 Cmd 當成 Ctrl（舊版 Ctrl＋Z 同時接受 Cmd＋Z，這裡保留）
 *
 * ★①優先於②★ 使用者若把「Shift＋←」另外設給別的動作，那是他明確要的，
 *   粗調在那個鍵上就讓位 —— 設定視窗會事先提醒這件事。
 */
export function matchCombo (combo, bindings) {
  if (!combo) return null
  const exact = bindings.byCombo.get(combo)
  if (exact) return { id: exact, coarse: false }
  const parts = combo.split('+')
  if (parts.includes('Shift')) {
    const id = bindings.byCombo.get(parts.filter(p => p !== 'Shift').join('+'))
    if (id && ACTIONS.find(a => a.id === id)?.step) return { id, coarse: true }
  }
  if (parts.includes('Meta') && !parts.includes('Ctrl')) {
    const asCtrl = ['Ctrl', ...parts.filter(p => p !== 'Meta')]
    // 修飾鍵要照固定順序重排，否則 `Ctrl+Shift+KeyZ` 會變成 `Ctrl+Shift...` 以外的順序
    const ordered = [...MODS.filter(m => asCtrl.includes(m)), asCtrl[asCtrl.length - 1]]
    const again = matchCombo(ordered.join('+'), bindings)
    if (again) return again
  }
  return null
}

/**
 * 設定視窗錄到一個組合時，先問這裡能不能收。回傳 `{ ok, reason, takenBy, shadows }`。
 *   reason   不能收的原因（瀏覽器保留、只按了修飾鍵…）
 *   takenBy  已經被哪個動作用掉（畫面要問使用者要不要搶過來）
 *   shadows  這個組合會蓋掉哪個 step 動作的 Shift 粗調（只提醒、不擋）
 */
export function checkCombo (combo, forId, byAction) {
  if (!combo) return { ok: false, reason: '請按下一個按鍵（只按 Ctrl／Alt／Shift 不算）' }
  if (!isValidCombo(combo)) return { ok: false, reason: '這個按鍵沒辦法當快捷鍵' }
  if (RESERVED[combo]) return { ok: false, reason: `瀏覽器保留給「${RESERVED[combo]}」，網頁收不到` }
  // ★只跟同一個 scope 的動作比★ 打點模式與一般模式各有一張對照表
  const scope = scopeOf(ACTIONS.find(a => a.id === forId))
  const takenBy = ACTIONS.find(a => a.id !== forId && scopeOf(a) === scope
                                && byAction[a.id] === combo)?.id ?? null
  // 兩個方向都要看，才不會設完才發現少了一半：
  //   shadows     這個組合是「Shift＋某個 step 動作的鍵」→ 那個動作的粗調會被蓋掉
  //   shadowedBy  這個動作本身是 step，而別人正好用了「Shift＋這個鍵」→
  //               這個動作按 Shift 時會跑去觸發別人
  let shadows = null
  let shadowedBy = null
  const parts = combo.split('+')
  if (parts.includes('Shift')) {
    const base = parts.filter(p => p !== 'Shift').join('+')
    shadows = ACTIONS.find(a => a.step && a.id !== forId && scopeOf(a) === scope
                           && byAction[a.id] === base)?.id ?? null
  } else if (ACTIONS.find(a => a.id === forId)?.step) {
    const shifted = [...MODS.filter(m => m === 'Shift' || parts.includes(m)),
                     parts[parts.length - 1]].join('+')
    shadowedBy = ACTIONS.find(a => a.id !== forId && scopeOf(a) === scope
                              && byAction[a.id] === shifted)?.id ?? null
  }
  return { ok: true, takenBy, shadows, shadowedBy }
}

/** 步距：整數、在範圍內，否則退回內建值。 */
export function clampStep (v, fallback) {
  const n = Math.round(Number(v))
  if (!Number.isFinite(n)) return fallback
  return Math.min(STEP_LIMITS.max, Math.max(STEP_LIMITS.min, n))
}
