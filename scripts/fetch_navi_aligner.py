# -*- coding: utf-8 -*-
"""下載可選對齊器 navi0105/LyricAlignment 的權重與原始碼（規格書 §6.4.11）。

放到 `AI模型/歌詞對齊/navi0105/`（`AI模型/` 已整個擋在 .gitignore 外）：

    alignment/args.json         訓練參數（裡面記著 whisper_model = medium）
    alignment/model_args.json   GRU 頭的尺寸
    alignment/best_model.pt     ★約 3 GB★ Whisper medium ＋ GRU 的完整 state_dict
    src/                        原始碼（釘在下面的 commit）

用法：
    uv run python scripts/fetch_navi_aligner.py           缺的才抓，可續傳
    uv run python scripts/fetch_navi_aligner.py --check   只檢查不下載

──────────────────────────────────────────────────────────────────────────
╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 只抓壓縮檔的後半段，而且要多條連線並行 ★★（2026-09-30 實測）          ║
║                                                                          ║
║ Zenodo 只提供一個 5.8 GB 的 checkpoints.zip，前半是**轉寫**模型          ║
║ （用不到），後半才是**對齊**模型。而 Zenodo 單條連線實測只有             ║
║ **343 KB/s** —— 整包抓完要將近 5 小時。                                  ║
║                                                                          ║
║ 兩個事實讓這件事可以快很多：                                              ║
║   ① Zenodo 支援 HTTP Range（實測回 206）                                  ║
║   ② zip 的目錄在檔尾，讀幾 KB 就知道每個檔在哪個位移、壓縮後多大          ║
║ 所以只抓 alignment/ 那三個檔的壓縮資料（約 2.78 GB），切成小塊並行下載，  ║
║ 再自己用 zlib 解 deflate，並用 zip 自帶的 **CRC32 與大小**驗證 ——         ║
║ 跟整包下載再解壓的結果逐位元相同，只是不經過那 2.9 GB 用不到的部分。     ║
╚══════════════════════════════════════════════════════════════════════════╝

★授權★ 權重是 **CC BY 4.0**（Zenodo record 10373790）。原始碼的 GitHub
  repo **沒有附授權檔** —— 所以本專案**不把它的程式碼抄進 repo**，只在本機
  下載到 `AI模型/`（不入庫），執行時由 `navi_align_worker.py` 從那裡 import。
"""
from __future__ import annotations

import argparse
import io
import json
import struct
import sys
import time
import urllib.request
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")   # ★Windows 主控台是 cp950★
ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "AI模型" / "歌詞對齊" / "navi0105"

ZIP_URL = "https://zenodo.org/records/10373790/files/checkpoints.zip?download=1"
# 原始碼釘在 2023-12-14 的最後一個 commit（repo 之後再也沒動過）
SRC_COMMIT = "1c39cd0369ce7dc55fa45277b59215b333d3a817"
SRC_ZIP = f"https://codeload.github.com/navi0105/LyricAlignment/zip/{SRC_COMMIT}"
PREFIX = "alignment/"

CHUNK = 8 * 1024 * 1024     # 每塊 8 MB：太大則一塊失敗要重抓很多，太小則請求數爆量
WORKERS = 16                # 實測單條 343 KB/s；並行數再多 Zenodo 可能開始限流
UA = "ktv-studio/1.0 (+https://github.com/aiforme1225/ktv-studio)"


def _get(url: str, start: int, end: int, *, tries: int = 6) -> bytes:
    """抓 [start, end] 這一段（含 end）。★伺服器無視 Range 回 200 時要當失敗★"""
    last: Exception | None = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={
                "Range": f"bytes={start}-{end}", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r:
                if r.status != 206:
                    raise RuntimeError(f"伺服器沒有照 Range 回（HTTP {r.status}）")
                data = r.read()
            if len(data) != end - start + 1:
                raise RuntimeError(f"長度不符：要 {end - start + 1}，拿到 {len(data)}")
            return data
        except Exception as exc:  # noqa: BLE001 — 網路錯誤一律重試
            last = exc
            time.sleep(min(2 ** i, 30))
    raise RuntimeError(f"位元組 {start}-{end} 重試 {tries} 次仍失敗：{last}")


class _RangeFile(io.RawIOBase):
    """唯讀、可 seek 的遠端檔案 —— 只為了讓 zipfile 讀檔尾的目錄。"""

    def __init__(self, url: str, size: int):
        self.url, self.size, self.pos = url, size, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def seek(self, off, whence=0):
        self.pos = {0: off, 1: self.pos + off, 2: self.size + off}[whence]
        return self.pos

    def tell(self):
        return self.pos

    def read(self, n=-1):
        if n < 0:
            n = self.size - self.pos
        n = min(n, self.size - self.pos)
        if n <= 0:
            return b""
        data = _get(self.url, self.pos, self.pos + n - 1)
        self.pos += len(data)
        return data


def _remote_size(url: str) -> int:
    req = urllib.request.Request(url, headers={"Range": "bytes=0-0", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        # Content-Range: bytes 0-0/5825687709
        return int(r.headers["Content-Range"].rsplit("/", 1)[1])


def _download_member(info: zipfile.ZipInfo, size: int, out: Path) -> None:
    """把一個 zip 成員的**壓縮資料**分段並行抓下來，再解壓、驗 CRC。"""
    # 本地檔頭 30 bytes，之後是檔名與 extra（長度以本地檔頭為準，不可用目錄裡的）
    hdr = _get(ZIP_URL, info.header_offset, info.header_offset + 29)
    if hdr[:4] != b"PK\x03\x04":
        raise RuntimeError(f"{info.filename} 的本地檔頭不對")
    name_len, extra_len = struct.unpack("<HH", hdr[26:30])
    data_start = info.header_offset + 30 + name_len + extra_len
    total = info.compress_size

    part = out.with_name(out.name + ".deflate.part")
    done_p = out.with_name(out.name + ".done.json")
    spans = [(o, min(o + CHUNK, total) - 1) for o in range(0, total, CHUNK)]
    done: set[int] = set()
    if part.exists() and done_p.exists() and part.stat().st_size == total:
        done = set(json.loads(done_p.read_text(encoding="utf-8")))   # 續傳
    else:
        with open(part, "wb") as f:
            f.truncate(total)                                         # 先配好空間
    todo = [i for i in range(len(spans)) if i not in done]
    print(f"  {info.filename}：壓縮後 {total / 1048576:.0f} MB，"
          f"{len(spans)} 塊，還要抓 {len(todo)} 塊（{WORKERS} 條連線）")

    t0, got = time.time(), 0

    def one(i: int) -> int:
        s, e = spans[i]
        data = _get(ZIP_URL, data_start + s, data_start + e)
        with open(part, "r+b") as f:
            f.seek(s)
            f.write(data)
        return i

    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        for n, i in enumerate(ex.map(one, todo), 1):
            done.add(i)
            got += spans[i][1] - spans[i][0] + 1
            if n % 10 == 0 or n == len(todo):
                done_p.write_text(json.dumps(sorted(done)), encoding="utf-8")
                rate = got / max(time.time() - t0, 1e-6) / 1048576
                left = sum(spans[j][1] - spans[j][0] + 1 for j in range(len(spans))
                           if j not in done) / 1048576
                print(f"    {len(done)}/{len(spans)} 塊　{rate:.1f} MB/s　"
                      f"剩 {left:.0f} MB（約 {left / max(rate, 0.01) / 60:.0f} 分）",
                      flush=True)

    # ── 解壓並驗證 ──────────────────────────────────────────────────────
    print(f"  解壓 {info.filename} …")
    tmp = out.with_name(out.name + ".tmp")
    crc, n_out = 0, 0
    dec = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    with open(part, "rb") as src, open(tmp, "wb") as dst:
        while (buf := src.read(16 * 1024 * 1024)):
            chunk = dec.decompress(buf) if dec else buf
            crc = zlib.crc32(chunk, crc)
            n_out += len(chunk)
            dst.write(chunk)
        if dec:
            tail = dec.flush()
            crc = zlib.crc32(tail, crc)
            n_out += len(tail)
            dst.write(tail)
    # ★CRC 與大小兩個都要對★ 任何一塊抓錯位置，這裡一定抓得到
    if n_out != info.file_size or crc != info.CRC:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{info.filename} 驗證失敗（大小 {n_out} vs {info.file_size}、"
                           f"CRC {crc:08x} vs {info.CRC:08x}）—— 刪掉 .part 重抓")
    tmp.replace(out)
    part.unlink(missing_ok=True)
    done_p.unlink(missing_ok=True)
    print(f"  ✓ {out.relative_to(ROOT)}（{n_out / 1048576:.0f} MB，CRC 相符）")


def fetch_weights(check_only: bool) -> bool:
    size = _remote_size(ZIP_URL)
    zf = zipfile.ZipFile(_RangeFile(ZIP_URL, size))
    members = [i for i in zf.infolist()
               if i.filename.startswith(PREFIX) and not i.is_dir()]
    if not members:
        raise RuntimeError("壓縮檔裡找不到 alignment/ —— Zenodo 上的檔案可能換過了")
    ok = True
    for info in members:
        out = DEST / info.filename
        if out.exists() and out.stat().st_size == info.file_size:
            print(f"  ✓ {out.relative_to(ROOT)} 已存在")
            continue
        ok = False
        if check_only:
            print(f"  ✗ {out.relative_to(ROOT)} 缺")
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        _download_member(info, size, out)
    return ok or not check_only


def fetch_source(check_only: bool) -> bool:
    marker = DEST / "src" / ".commit"
    if marker.exists() and marker.read_text(encoding="utf-8").strip() == SRC_COMMIT:
        print(f"  ✓ 原始碼已是 {SRC_COMMIT[:8]}")
        return True
    if check_only:
        print("  ✗ 原始碼缺或版本不符")
        return False
    req = urllib.request.Request(SRC_ZIP, headers={"User-Agent": UA})
    blob = urllib.request.urlopen(req, timeout=120).read()
    dst = DEST / "src"
    dst.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        top = z.namelist()[0].split("/")[0] + "/"      # LyricAlignment-<commit>/
        for n in z.namelist():
            if n.endswith("/") or not n.startswith(top):
                continue
            p = dst / n[len(top):]
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(z.read(n))
    marker.write_text(SRC_COMMIT, encoding="utf-8")
    print(f"  ✓ 原始碼 → {dst.relative_to(ROOT)}（{SRC_COMMIT[:8]}）")
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="下載 navi0105/LyricAlignment 對齊模型")
    ap.add_argument("--check", action="store_true", help="只檢查、不下載")
    a = ap.parse_args()
    print("── 原始碼 ──")
    s = fetch_source(a.check)
    print("── 權重（只抓 alignment/）──")
    w = fetch_weights(a.check)
    return 0 if (s and w) else 1


if __name__ == "__main__":
    sys.exit(main())
