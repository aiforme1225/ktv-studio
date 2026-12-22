"""叫出 Windows 原生的檔案／資料夾選擇對話框。

╔══════════════════════════════════════════════════════════════════════════╗
║ ★★ 為什麼能這樣做，以及為什麼要獨立成一支子行程 ★★                       ║
║                                                                          ║
║ 網頁本身叫不出原生對話框（`<input type=file>` 是瀏覽器自己畫的，而且     ║
║ 給不出絕對路徑）。但**伺服器就跑在使用者自己的電腦上** —— 由伺服器端     ║
║ 叫出 tkinter 的對話框，使用者選完，路徑直接回傳給前端。                  ║
║                                                                          ║
║ ★必須跑在獨立子行程★ tkinter 要求 Tk 物件與事件迴圈在同一條執行緒，而   ║
║ uvicorn 的請求是在執行緒池裡跑的 —— 在那裡建 Tk root 會出現「main       ║
║ thread is not in main loop」之類的錯誤，或者更糟：對話框關掉之後整個     ║
║ 行程留下殘骸，第二次呼叫直接卡死。短命的子行程沒有這些問題，而且        ║
║ **對話框崩了也絕對影響不到伺服器**。                                     ║
╚══════════════════════════════════════════════════════════════════════════╝

用法（由 `app/web/main.py` 以子行程呼叫）：
    python -m app.web.native_dialog file   [起始目錄] [檔案類型]
    python -m app.web.native_dialog files  [起始目錄] [檔案類型]
    python -m app.web.native_dialog dir    [起始目錄]

結果以 JSON 印到 stdout：`{"paths": [...]}`，取消則是 `{"paths": []}`。
"""

from __future__ import annotations

import json
import sys

# 檔案類型篩選。tkinter 的格式是 [(說明, "*.ext *.ext"), ...]
FILETYPES: dict[str, list[tuple[str, str]]] = {
    "media": [
        ("音訊與影片", "*.mp3 *.flac *.wav *.aac *.m4a *.ogg *.opus *.wma "
                       "*.mp4 *.mkv *.mov *.avi *.webm *.ts *.flv"),
        ("音訊", "*.mp3 *.flac *.wav *.aac *.m4a *.ogg *.opus *.wma"),
        ("影片", "*.mp4 *.mkv *.mov *.avi *.webm *.ts *.flv"),
        ("所有檔案", "*.*"),
    ],
    "background": [
        ("圖片與影片", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff "
                       "*.mp4 *.mkv *.mov *.avi *.webm"),
        ("圖片", "*.jpg *.jpeg *.png *.webp *.bmp *.tif *.tiff"),
        ("影片", "*.mp4 *.mkv *.mov *.avi *.webm"),
        ("所有檔案", "*.*"),
    ],
    "lyrics": [
        ("歌詞檔", "*.lrc *.srt *.txt"),
        ("所有檔案", "*.*"),
    ],
    "any": [("所有檔案", "*.*")],
}


def pick(kind: str, initial: str = "", filetype: str = "media") -> list[str]:
    """叫出對話框並回傳選到的路徑。取消回空清單。"""
    import tkinter as tk  # noqa: PLC0415
    from tkinter import filedialog  # noqa: PLC0415

    root = tk.Tk()
    root.withdraw()          # 只要對話框，不要那個空白主視窗
    # ★必須強制置頂並搶焦點★ 否則對話框會開在瀏覽器**後面**，
    #   使用者只會覺得「按了沒反應」，然後到處找那個看不見的視窗。
    root.attributes("-topmost", True)
    root.update()

    opts: dict[str, object] = {"parent": root}
    if initial:
        opts["initialdir"] = initial

    try:
        if kind == "dir":
            r = filedialog.askdirectory(title="選擇資料夾", **opts)
            paths = [r] if r else []
        elif kind == "files":
            ft = FILETYPES.get(filetype, FILETYPES["any"])
            r = filedialog.askopenfilenames(title="選擇檔案（可複選）",
                                            filetypes=ft, **opts)
            paths = list(r)
        else:
            ft = FILETYPES.get(filetype, FILETYPES["any"])
            r = filedialog.askopenfilename(title="選擇檔案", filetypes=ft, **opts)
            paths = [r] if r else []
    finally:
        root.destroy()

    # 統一成正斜線 —— 後端其餘部分都用 Path.as_posix()
    return [p.replace("\\", "/") for p in paths if p]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")   # 路徑可能含中文
    kind = argv[0] if argv else "file"
    initial = argv[1] if len(argv) > 1 else ""
    ftype = argv[2] if len(argv) > 2 else "media"
    try:
        paths = pick(kind, initial, ftype)
    except Exception as exc:  # noqa: BLE001 — 錯誤也要以 JSON 回去，呼叫端才解析得了
        print(json.dumps({"paths": [], "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False))
        return 1
    print(json.dumps({"paths": paths}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
