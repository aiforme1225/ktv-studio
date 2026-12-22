/* 版面常數、全頁狀態 S、目前是哪一頁（樣式設定／字幕時間軸）
 *
 * 2026-10-11 自 web/editor.js 拆出（樣式設定頁與字幕時間軸頁共用），
 * 程式本體逐字未改。頂層的 let 只能在定義它的模組裡賦值（ES 模組的匯入是唯讀的）；
 * 別的模組讀到的是即時的值。
 */



// ── 時間軸畫布的版面常數 ──────────────────────────────────────────────
// 每秒幾個 px（橫向縮放）。★會變★ 時間軸可以放大縮小（2026-10-04 使用者要求：
//   「某個字那格太小，滑鼠不好點」），實際值 ＝ PPS_BASE × S.tlZoom。
//   ★一律經 msToX／xToMs 換算，不要在別處自己乘★ —— 換了倍率只要改這一個變數。
const PPS_BASE = 120

// 縮放的段數（倍率，1＝原本的大小）。放大到 8 倍時一個 80ms 的字有 77px 寬。
const TL_ZOOMS = [0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8]

// 記住上次的倍率（只是這台瀏覽器的方便，不是設定 —— 讀不到就用 1）
const TL_ZOOM_KEY = 'ktv.timelineZoom'

// 波形加高：46 → 76。人聲的起訖點是靠眼睛對的，波形太矮時弱起音與
// 尾音的轉折看不出來（2026-09-11 使用者回報「有點模糊、想再大一點」）。
const CANVAS_H = 176

const WAVE_Y = 8, WAVE_H = 90

const WORDS_Y = 108, WORDS_H = 56

// 與 app/core/pipeline/s6_align.py 的 MIN_WORD_MS 一致，前端夾限用的下限
const MIN_WORD_MS = 80


const SINGER_LABELS = { M: '男聲', F: '女聲', MF: '合唱' }


// ── 狀態 ──────────────────────────────────────────────────────────────
const S = {
  songId: null,
  row: null,          // 來自 GET /api/jobs 清單那一列（title/artist/has_preview…）
  job: null,          // 來自 GET /api/jobs/{id}（完整 Job，含 spec）
  doc: null,          // lyrics.json 的記憶體編輯狀態
  etag: null,         // 目前 lyrics.json 的 ETag，PUT 時當 If-Match
  fonts: null,
  themeDefs: null,    // { [themeId]: 完整 Theme 定義 }
  style: null,        // 目前的樣式狀態（JobSpec 的樣式子集）
  jassub: null,
  track: 'instrumental',
  selected: null,     // { line, word, mode } 主要選取（鍵盤微調的對象）
  selNote: null,      // 選取提示列的暫時附註（例如「已經貼到前一個字」）
  // ★多選是另一個集合，不是把 selected 變成陣列★ 鍵盤微調、拖曳這些
  //   操作永遠只認「一個」對象，硬要它們吃陣列只會讓每個地方都要判斷
  //   「現在是幾個」。批次操作看 multi，其餘看 selected。
  multi: new Set(),   // Set<word>
  // ★歌詞行的多選★（2026-09-23 使用者要求：多選後批次標註聲部）
  //   存的是 line.index（數字），**不是 line 物件** —— 復原（Ctrl+Z）會把
  //   整份 doc 換成新物件，存物件參考的話選取會變成一堆孤兒（字的多選
  //   就是因此每次復原都得清空）。行在時間軸頁不會被新增或刪除，
  //   index 在整個編輯過程中都指得到同一行，所以復原後選取可以保留。
  lineSel: new Set(),   // Set<line.index>
  lineAnchor: null,     // Shift＋點選的起點（最後一次單點或 Ctrl＋點選的那一行）
  ctxLines: null,       // 行清單右鍵選單要作用的那幾行
  marquee: null,      // 框選中的狀態
  drag: null,
  loadedFontUrls: new Set(),  // 已經餵進 libass 的字型檔（避免重複載入）
  // ★JASSUB 建立當下的 availableFonts 快照★（2026-09-22）
  //   renderer 一旦建立，這張表就固定在 worker 裡了。之後才匯入的字型
  //   不在其中，必須改走 addFont —— 詳見 loadFontWeights() 的方框。
  jassubFonts: {},
  undoStack: [],
  peaks: null,
  peaksPps: 50,
  tlZoom: 1,          // 時間軸目前的縮放倍率（見 TL_ZOOMS）
  tlOrigin: null,     // 畫布目前貼在整條時間軸的哪個位置（CSS px）；null＝下次畫時重新決定
  pendingIsDraft: true,
  // ── 🎹 打點模式（2026-10-02，§6.4.18）────────────────────────────────
  tapMode: false,       // 時間軸區目前是「打點面板」嗎
  tap: null,            // TapSession（見 web/tapper.js）
  // ★哪些句子的打點已經送去對齊過★ line.index → 當時的 tap_start_ms。
  //   只記在頁面上：重新整理後改用「跟打點差多少」判斷（見 initTapAligned）。
  tapAligned: new Map(),
  tapBusy: false,       // 正在等「對齊已打點的句子」（或「完成打點」）的結果
  // ★這首是不是停在 S6 之前、等打點★（後端 jobstore.awaiting_tap，§6.4.18）
  //   是的話，打點面板的主要動作是「✅ 完成打點」（整首交給 S6），而不是逐句重對；
  //   「套用並重壓」也沒有字幕可壓
  awaitingTap: false,
  tapPop: null,         // 剛打下去的那一格（li, wi）：畫面上讓它彈一下
  tapAdvanceTimer: null,
  trackBeforeTap: null, // 進打點模式前聽的是哪條音軌（離開時換回去）
  // 這台電腦的打點偏好（使用者偏好.yaml，見 app/core/prefs.py）
  tapPrefs: { latency: 0, calibrated: false, mode: 'line', track: 'original' },
}


// ── 頁面模式 ──────────────────────────────────────────────────────────
// ╔══════════════════════════════════════════════════════════════════════╗
// ║ ★★ 這一支檔案同時服務兩頁，不是兩份複製 ★★（2026-09-10）             ║
// ║                                                                      ║
// ║   editor.html   data-page="style"     樣式表單｜預覽                 ║
// ║   timeline.html data-page="timeline"  行清單｜預覽 ＋ 滿版時間軸      ║
// ║                                                                      ║
// ║ 共用的部分（載入歌曲、JASSUB 預覽、雙音軌、草稿存檔與衝突處理、      ║
// ║ 套用並重壓）佔了大半，複製成兩支只會變成「改到一邊、另一邊沒改」——   ║
// ║ 這個專案已經吃過好幾次這種虧（見 handoff.md）。                       ║
// ║                                                                      ║
// ║ 做法：頁面專屬的 DOM 只在自己那一頁存在，所以                        ║
// ║   · 綁事件／初次渲染 → 在 loadSong() 用 isStyle／isTimeline 分流      ║
// ║   · 會被共用路徑呼叫到的繪圖函式 → 各自在開頭檢查自己的 DOM 在不在   ║
// ║ 兩層都做，是因為只做前者的話，任何一個共用函式日後多呼叫一次         ║
// ║ drawTimeline() 就會在樣式頁炸掉。                                     ║
// ╚══════════════════════════════════════════════════════════════════════╝
const PAGE = document.body.dataset.page === 'timeline' ? 'timeline' : 'style'

const isStyle = PAGE === 'style'

const isTimeline = PAGE === 'timeline'

export { CANVAS_H, MIN_WORD_MS, PPS_BASE, S, SINGER_LABELS, TL_ZOOMS, TL_ZOOM_KEY, WAVE_H, WAVE_Y,
         WORDS_H, WORDS_Y, isStyle, isTimeline }
