# -*- coding: utf-8 -*-
"""瀏覽器自己切斷連線時，黑色視窗不要印一整段 Traceback（2026-12-22，筆電實測發現）。

★症狀★ 預覽影片拖動播放位置、換頁、關分頁時，視窗會出現
  `Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)` …
  `ConnectionResetError: [WinError 10054]`。伺服器照常運作，但第一次用的人會以為壞了。

★原因★ Windows 的 asyncio 收尾時對「對方已經切斷」的 socket 呼叫 shutdown() 就會丟例外，
  沒有人接，事件迴圈便用預設方式整段印出來。

★只擋這一種★ 要同時符合「發生在 _call_connection_lost 這個收尾動作」與「例外是連線被切斷」；
  其他例外全部交回事件迴圈原本的處理方式，真正的錯誤照樣看得到。
"""
from __future__ import annotations

import asyncio
from typing import Any


def is_client_disconnect(context: dict[str, Any]) -> bool:
    """這個事件迴圈例外是不是「瀏覽器切斷連線」。"""
    return (isinstance(context.get("exception"), (ConnectionResetError, ConnectionAbortedError))
            and "_call_connection_lost" in str(context.get("message", "")))


def install(loop: asyncio.AbstractEventLoop) -> None:
    """裝到事件迴圈上；原本若有自訂的處理函式，其他例外仍交給它。"""
    previous = loop.get_exception_handler()

    def handler(lp: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if is_client_disconnect(context):
            return
        if previous is not None:
            previous(lp, context)
        else:
            lp.default_exception_handler(context)

    loop.set_exception_handler(handler)
