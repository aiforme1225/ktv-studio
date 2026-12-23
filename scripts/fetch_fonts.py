"""下載字幕用的中文字型到 `字型/`，並更新 `字型/字型清單.yaml` 的版本鎖定。

★字型檔不入 git★（一支 10–25 MB，`.gitignore` 已擋）—— 與 `web/vendor/`
同一套思路：二進位檔進了 git 歷史就永遠拿不掉，而它們隨時可重新下載。
版本鎖定靠 `字型/字型清單.yaml` 記下的 sha256，換一台電腦重抓後比對，
相同才保證瀏覽器預覽與最終壓制的斷行、字寬、字距完全一致（規格書 §8.6）。

用法：
    uv run python scripts/fetch_fonts.py --list        只列出可下載的字型
    uv run python scripts/fetch_fonts.py --all         下載全部（缺的才抓）
    uv run python scripts/fetch_fonts.py huninn iansui 只抓指定的幾款
    uv run python scripts/fetch_fonts.py --all --force 已存在的也重抓

──────────────────────────────────────────────────────────────────────────
★收錄原則：只放「授權明確允許嵌入與再散布」的字型★（見 字型/授權說明.md）
  這裡列的全部是 SIL Open Font License 1.1。**不要**加入微軟正黑體、
  蘋方、華康等未授權再散布的字型 —— 成品影片一旦公開散布就是侵權。

★為什麼同一個字族要抓多個字重★（2026-09-09）
  樣式設定頁的「粗體」開關是靠 libass 在**已載入的字重**之間挑選來實現的。
  只放 Bold 一支的話，ASS 寫 Bold=0 它也只有粗的可以畫 —— 使用者會看到
  「勾了沒反應」。所以 Sans／Serif 兩族都要 Regular ＋ Bold 成對。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.core import fetch_progress  # noqa: E402
FONTS_DIR = ROOT / "字型"
LIST_YAML = FONTS_DIR / "字型清單.yaml"

UA = "ktv-studio/1.0 (+https://github.com/aiforme1225/ktv-studio)"

NOTO_CJK = "https://github.com/notofonts/noto-cjk/raw/main"
# 清松手寫體的補字版（max32002，沒有正式發行版）—— 釘在 2025-12-03 的 commit
JASON_TW = ("https://raw.githubusercontent.com/max32002/JasonHandWritingFonts/"
            "4825ddcd2f7b01288c8a61001d524346c28128f6/tw")


@dataclass
class FontSpec:
    """一支要下載的字型檔。

    `zip_member` 有值時代表來源是 zip 壓縮包，要從裡面取出該檔案
    （芫荽等字型只提供 zip 發佈）。比對用「結尾符合」而不是完整路徑，
    因為壓縮包內的目錄層級常隨版本改變。
    """
    key: str            # 命令列指定用的代號
    filename: str       # 存進 字型/ 的檔名（沿用專案既有的命名慣例）
    url: str
    license: str
    note: str
    zip_member: str | None = None


# ★檔名沿用專案慣例（`字族-字重.副檔名`）★ `app/web/main.py` 的
#   `_family_of()` 會拿 `-` 前面那段推檔名別名，命名不一致會讓
#   字型選單出現看不懂的項目。
FONTS: list[FontSpec] = [
    FontSpec(
        key="noto-sans-regular",
        filename="NotoSansTC-Regular.otf",
        url=f"{NOTO_CJK}/Sans/OTF/TraditionalChinese/NotoSansCJKtc-Regular.otf",
        license="SIL OFL 1.1",
        note="思源黑體 常規 —— 主字幕不勾粗體時用它",
    ),
    FontSpec(
        key="noto-sans-bold",
        filename="NotoSansTC-Bold.otf",
        url=f"{NOTO_CJK}/Sans/OTF/TraditionalChinese/NotoSansCJKtc-Bold.otf",
        license="SIL OFL 1.1",
        note="思源黑體 粗體 —— 預設主字幕",
    ),
    FontSpec(
        key="noto-sans-black",
        filename="NotoSansTC-Black.otf",
        url=f"{NOTO_CJK}/Sans/OTF/TraditionalChinese/NotoSansCJKtc-Black.otf",
        license="SIL OFL 1.1",
        note="思源黑體 特粗 —— 壓在複雜畫面上最清楚",
    ),
    FontSpec(
        key="noto-serif-regular",
        filename="NotoSerifTC-Regular.otf",
        url=f"{NOTO_CJK}/Serif/OTF/TraditionalChinese/NotoSerifCJKtc-Regular.otf",
        license="SIL OFL 1.1",
        note="思源宋體 常規 —— 樣式設定頁的「思源宋體（明體）」不勾粗體時用它",
    ),
    FontSpec(
        key="noto-serif-bold",
        filename="NotoSerifTC-Bold.otf",
        url=f"{NOTO_CJK}/Serif/OTF/TraditionalChinese/NotoSerifCJKtc-Bold.otf",
        license="SIL OFL 1.1",
        note="思源宋體 粗體 —— 樣式設定頁的「思源宋體（明體）」勾粗體時用它"
             "（2026-09-18 移除「潔白風」主題後不再有內建主題預設使用，字型保留）",
    ),
    FontSpec(
        key="huninn",
        filename="jfOpenHuninn-Regular.ttf",
        url="https://github.com/justfont/open-huninn-font/releases/download/v2.1/jf-openhuninn-2.1.ttf",
        license="SIL OFL 1.1",
        note="jf open 粉圓 —— 圓潤親切，適合抒情歌與兒歌",
    ),
    FontSpec(
        key="iansui",
        filename="Iansui-Regular.ttf",
        url="https://github.com/ButTaiwan/iansui/releases/download/v1.020/iansui.zip",
        zip_member="Iansui-Regular.ttf",
        license="SIL OFL 1.1",
        note="芫荽 —— 手寫風，帶溫度的字，適合民謠",
    ),

    # ── 2026-09-24 使用者要求：可愛／手繪／中國風／科技 各 2 款 ──────────
    # ★網址一律釘版本★ 有正式發行版的用 release 網址；沒有的（清松補字版）
    #   用 commit SHA —— 釘在 main 的話作者一更新，另一台電腦抓到的就是別版，
    #   字型清單.yaml 的 sha256 立刻對不上（預覽與成品的斷行可能不同）。
    # ★清松手寫體用 max32002 的補字版，不用原作者版★ 原版收字有限；補字版
    #   把 2 號補到約 2.6 萬字、3 號約 1.7 萬字，而且提供多種粗細 —— 卡拉OK
    #   字幕要描邊，太細的字重描完邊會糊成一團，所以挑 Medium／SemiBold。
    # ★5 號用 p 版★ p＝變動寬。補字版作者說明 5～7 號「固定寬」會有明顯的
    #   怪間距、字看起來忽大忽小，建議用 p 版。
    # 可愛風
    FontSpec(
        key="jason3",
        filename="JasonHandwriting3-SemiBold.ttf",
        url=f"{JASON_TW}/JasonHandwriting3-SemiBold.ttf",
        license="SIL OFL 1.1",
        note="清松手寫體3「呆萌」（補字版，約 1.7 萬字）—— 可愛風",
    ),
    FontSpec(
        key="xiaolai",
        filename="Xiaolai-Regular.ttf",
        url="https://github.com/lxgw/kose-font/releases/download/v3.126/Xiaolai-Regular.ttf",
        license="SIL OFL 1.1",
        note="小賴字體 —— 可愛風，瀨戶字體系的圓潤手寫（含台灣常用字）",
    ),
    # 手繪風
    FontSpec(
        key="jason2",
        filename="JasonHandwriting2-Medium.ttf",
        url=f"{JASON_TW}/JasonHandwriting2-Medium.ttf",
        license="SIL OFL 1.1",
        note="清松手寫體2「秀氣」（補字版，約 2.6 萬字）—— 手繪風，原子筆手寫",
    ),
    FontSpec(
        key="marker-gothic",
        filename="LXGWMarkerGothic-Regular.ttf",
        url="https://github.com/lxgw/LxgwMarkerGothic/releases/download/v1.003/LxgwMarkerGothic-v1.003.zip",
        zip_member="LXGWMarkerGothic-Regular.ttf",
        license="SIL OFL 1.1",
        note="霞鶩漫黑 —— 手繪風，麥克筆手寫感（1.3 萬字，含台灣常用 4808 字）",
    ),
    # 中國風
    FontSpec(
        key="wenkai-tc",
        filename="LXGWWenKaiTC-Medium.ttf",
        url="https://github.com/lxgw/LxgwWenkaiTC/releases/download/v1.522/LXGWWenKaiTC-Medium.ttf",
        license="SIL OFL 1.1",
        note="霞鶩文楷 TC —— 中國風，楷書",
    ),
    FontSpec(
        key="jason5p",
        filename="JasonHandwriting5p-Medium.ttf",
        url=f"{JASON_TW}/JasonHandwriting5p-Medium.ttf",
        license="SIL OFL 1.1",
        note="清松手寫體5p「行楷」（變動寬版）—— 中國風，行楷手寫",
    ),
    # 科技風
    FontSpec(
        key="cubic11",
        filename="Cubic11-Regular.ttf",
        url="https://raw.githubusercontent.com/ACh-K/Cubic-11/v1.500/fonts/ttf/Cubic_11.ttf",
        license="SIL OFL 1.1",
        note="俐方體11號 —— 科技風，11×11 點陣（Big5 常用 5401 字）",
    ),
    # ★原本選的是「未來熒黑 Glow Sans TC」，下載後實測不能用★（2026-09-24）
    #   v0.93 的 TC 版 cmap 缺了「真、教、清、值、告、慎、填、鎮、巔、顛」——
    #   歌詞裡到處都是的字。libass 自己的記錄就是
    #   「Glyph 0x771F not found, selecting one more font」，一句歌詞中間會突然
    #   換成系統字型（而瀏覽器預覽退回的又是思源黑體，兩邊還不一樣）。
    #   ★字型的收字量要實測，不能只看「基於思源黑體」這種宣稱★
    FontSpec(
        key="genseki",
        filename="GenSekiGothic2TW-Bold.otf",
        url="https://raw.githubusercontent.com/ButTaiwan/genseki-font/v2.100/otf/TW/GenSekiGothic2TW-B.otf",
        license="SIL OFL 1.1",
        note="源石黑體 TW 粗體 —— 科技風，剛硬、帶稜角的工業感黑體（完整繁中）",
    ),
]


# ╔══════════════════════════════════════════════════════════════════════════╗
# ║ ★★ 大檔分段並行下載 ★★（2026-09-24 實測）                                 ║
# ║                                                                          ║
# ║ 在這台電腦實測 GitHub 的單條連線只有 30–55 KB/s（raw.githubusercontent   ║
# ║ 更慢），16 MB 的字型要抓 10 分鐘；同時開 4 條、合計卻有 115 KB/s ——      ║
# ║ 瓶頸是「每條連線」而不是總頻寬。所以超過 PARALLEL_MIN_BYTES 的檔案切成   ║
# ║ 數段、用 HTTP Range 同時下載再接起來；伺服器不支援 Range 就照舊整支抓。  ║
# ╚══════════════════════════════════════════════════════════════════════════╝
PARALLEL_PARTS = 6
PARALLEL_MIN_BYTES = 4 * 1024 * 1024
RETRIES = 3


def _open(url: str, *, method: str = "GET", byte_range: tuple[int, int] | None = None):
    headers = {"User-Agent": UA}
    if byte_range:
        headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
    req = urllib.request.Request(url, headers=headers, method=method)
    return urllib.request.urlopen(req, timeout=120)


def _probe(url: str) -> tuple[int | None, bool]:
    """(檔案大小, 支不支援 Range)。問不到就回 (None, False)，退回整支下載。"""
    try:
        with _open(url, method="HEAD") as r:
            size = r.headers.get("Content-Length")
            ranges = (r.headers.get("Accept-Ranges") or "").lower() == "bytes"
            return (int(size) if size and size.isdigit() else None), ranges
    except Exception:  # noqa: BLE001 — 探測失敗不是錯誤，只是不能分段
        return None, False


def _get_range(url: str, start: int, end: int) -> bytes:
    """抓一段；網路不穩時重試，而且**長度要對**才算數。"""
    last: Exception | None = None
    for _ in range(RETRIES):
        try:
            with _open(url, byte_range=(start, end)) as r:
                # ★伺服器可能無視 Range 回整支（200）★ 那樣接起來會是好幾份重複的檔案
                if r.status != 206:
                    raise RuntimeError(f"伺服器不接受分段下載（HTTP {r.status}）")
                data = r.read()
            if len(data) != end - start + 1:
                raise RuntimeError(f"分段長度不對（{len(data)}，應為 {end - start + 1}）")
            return data
        except Exception as exc:  # noqa: BLE001 — 重試後仍失敗才往外丟
            last = exc
    raise RuntimeError(f"分段 {start}-{end} 重試 {RETRIES} 次仍失敗：{last}")


def fetch(url: str) -> bytes:
    """下載並回傳位元組。失敗時把原因講清楚，不要只吐一個 stack trace。"""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    try:
        size, ranges = _probe(url)
        if size and ranges and size >= PARALLEL_MIN_BYTES:
            step = -(-size // PARALLEL_PARTS)            # 無條件進位
            spans = [(s, min(s + step, size) - 1) for s in range(0, size, step)]
            with ThreadPoolExecutor(max_workers=len(spans)) as ex:
                parts = list(ex.map(lambda sp: _get_range(url, *sp), spans))
            blob = b"".join(parts)
            if len(blob) != size:
                raise RuntimeError(f"接起來的大小不對（{len(blob)}，應為 {size}）")
            return blob
        with _open(url) as r:
            return r.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}：{url}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"連線失敗（{exc.reason}）：{url}") from exc


def extract_from_zip(blob: bytes, member_suffix: str) -> bytes:
    """從 zip 取出結尾符合 `member_suffix` 的那一個檔案。"""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = [n for n in z.namelist() if n.endswith(member_suffix)]
        if not names:
            raise RuntimeError(
                f"壓縮包裡找不到 {member_suffix}；實際內容："
                + "、".join(z.namelist()[:20]))
        return z.read(names[0])


def download_one(spec: FontSpec, *, force: bool) -> tuple[bool, str]:
    """下載單一字型。回傳 (是否有實際寫入, 說明訊息)。"""
    dest = FONTS_DIR / spec.filename
    if dest.exists() and not force:
        return False, f"已存在，略過（{dest.stat().st_size / 1048576:.1f} MB）"

    blob = fetch(spec.url)
    if spec.zip_member:
        blob = extract_from_zip(blob, spec.zip_member)

    # ★寫檔前先驗證它真的是字型★ 抓到 GitHub 的 404 HTML 頁面卻照樣存成
    #   .otf 的話，之後只會在 libass 載入時炸出看不懂的錯誤。
    #   sfnt 檔案開頭必定是這幾種簽名之一。
    if blob[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"):
        raise RuntimeError(
            f"下載到的不是字型檔（開頭 {blob[:4]!r}），可能是錯誤頁面：{spec.url}")

    FONTS_DIR.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_bytes(blob)
    tmp.replace(dest)
    return True, f"已下載 {len(blob) / 1048576:.1f} MB"


def rewrite_lock_file() -> int:
    """重寫 `字型清單.yaml`，把**本腳本管理的**字型的 sha256 記下來。

    ★只鎖 FONTS 清單裡的★（2026-09-24）原本是掃整個 字型/ 目錄，會把使用者
      在樣式設定頁**自己匯入**的字型也列進來 —— 另一台電腦沒有那支、這支
      腳本也抓不回來，`app/core/fonts.verify()` 就會在那台電腦天天報
      「缺少字型」。匯入的字型是那台電腦自己的事，不該寫進兩台共用的鎖定檔。
    """
    exts = {".otf", ".ttf", ".ttc", ".otc"}
    managed = {f.filename for f in FONTS}
    files = sorted(p for p in FONTS_DIR.iterdir()
                   if p.suffix.lower() in exts and p.name in managed)

    lines = [
        "# 字型版本鎖定清單（規格書 §8.1「預覽即所見」）",
        "#",
        "# ★字型檔本身不入 git★（見 .gitignore）。這份清單負責鎖版本：",
        "#   換一台電腦、重新下載後比對 sha256，相同才保證瀏覽器預覽與最終",
        "#   壓制的斷行、字寬、字距完全一致 —— 那正是「預覽即所見」的前提。",
        "#",
        "# 本檔由 scripts/fetch_fonts.py 產生，不要手改。",
        "# 重新取得：uv run python scripts/fetch_fonts.py --all",
        "# 授權：全部為 SIL Open Font License 1.1，詳見 授權說明.md",
        "",
        "fonts:",
    ]
    for f in files:
        blob = f.read_bytes()
        lines += [
            f'  - file: "{f.name}"',
            f'    sha256: "{hashlib.sha256(blob).hexdigest()}"',
            f"    bytes: {len(blob)}",
        ]
    LIST_YAML.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(files)


def main(argv: list[str] | None = None) -> int:
    # ★Windows cp950 鐵則★ 這支腳本會印中文字型名
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")

    ap = argparse.ArgumentParser(description="下載字幕用中文字型")
    ap.add_argument("keys", nargs="*", help="要下載的字型代號（省略時需搭配 --all）")
    ap.add_argument("--all", action="store_true", help="下載清單中的全部字型")
    ap.add_argument("--list", action="store_true", help="只列出可下載的字型")
    ap.add_argument("--force", action="store_true", help="已存在的檔案也重新下載")
    args = ap.parse_args(argv)

    if args.list or (not args.all and not args.keys):
        print("可下載的字型（全部為 SIL OFL 1.1）：\n")
        for spec in FONTS:
            mark = "✓" if (FONTS_DIR / spec.filename).exists() else " "
            print(f"  [{mark}] {spec.key:<20} {spec.filename:<28} {spec.note}")
        print("\n  ✓ = 已存在。下載全部：--all")
        return 0

    targets = FONTS if args.all else [f for f in FONTS if f.key in set(args.keys)]
    unknown = set(args.keys) - {f.key for f in FONTS}
    if unknown:
        print(f"[X] 不認得的代號：{'、'.join(sorted(unknown))}")
        return 1

    # ★兩支同時抓★ 每支本身已經分段並行（見 fetch），再多就只是在搶同一條
    #   頻寬；而結果照清單順序印，免得並行時的輸出交錯成一團。
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    def _one(spec: FontSpec) -> tuple[FontSpec, str | None, str]:
        try:
            _, msg = download_one(spec, force=args.force)
            return spec, None, msg
        except Exception as exc:  # noqa: BLE001 — 一支失敗不該讓整批中斷
            return spec, str(exc), ""

    failed: list[str] = []
    fetch_progress.report(0, len(targets), "支", force=True)
    with ThreadPoolExecutor(max_workers=2) as ex:
        for i, (spec, err, msg) in enumerate(ex.map(_one, targets), 1):
            fetch_progress.report(i, len(targets), "支", force=True)
            print(f"→ {spec.key}（{spec.note}）", flush=True)
            if err:
                print(f"   [X] {err}", flush=True)
                failed.append(spec.key)
            else:
                print(f"   {msg}", flush=True)

    n = rewrite_lock_file()
    print(f"\n字型清單.yaml 已更新（{n} 支字型）")
    if failed:
        print(f"[!] 這幾支沒抓到：{'、'.join(failed)}")
        print("    這一步需要網路；離線時可從另一台電腦複製 字型/ 整個資料夾過來。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
