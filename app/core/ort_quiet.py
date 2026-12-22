# -*- coding: utf-8 -*-
"""沒有 N 卡時，不要讓 onnxruntime 去載入 CUDA 的 DLL（2026-12-21，筆電實測發現）。

★症狀★ 裝 CPU 版 PyTorch 的電腦每次分離人聲，黑色視窗都會印一整排
  `Failed to load cublas64_12.dll…`。製作其實正常，但第一次用的人會以為壞了。

★原因★ audio-separator 建立 `Separator()` 時一律呼叫 `onnxruntime.preload_dlls()`，
  想先把 CUDA／cuDNN 的 DLL 載進來；CPU 版的電腦本來就沒有那些檔案，
  onnxruntime 就用 print 一個個報失敗（不是 logging，調記錄等級關不掉）。

★做法★ PyTorch 是 CPU 版時，把 `preload_dlls` 換成「只載入 Visual C++ 執行元件」的版本。
  · 不攔截 stdout：那會連真正的錯誤一起藏起來。
  · 有 CUDA 版 PyTorch 時完全不動，GPU 電腦的行為跟以前一樣。
"""
from __future__ import annotations


def separator_class():
    """回傳 audio-separator 的 `Separator` 類別，必要時先關掉 CUDA DLL 的預先載入。

    ★專案裡要用 Separator 一律從這裡拿★（test_no_gpu_ui.py 會擋直接 import 的寫法）
    ★延遲載入★ 一 import 就會拉進 torch，只能在子行程裡呼叫（見 gpu_worker.py）。
    """
    import onnxruntime as ort  # noqa: PLC0415
    import torch  # noqa: PLC0415
    from audio_separator.separator import Separator  # noqa: PLC0415

    # torch.version.cuda：CUDA 版是 "12.x" 字串，CPU 版是 None。
    # 不看 cuda.is_available()：GPU 電腦選「強制 CPU」時 DLL 其實都在，不會有失敗訊息。
    if torch.version.cuda is None and hasattr(ort, "preload_dlls"):
        original = ort.preload_dlls
        if not getattr(original, "_ktv_cpu_only", False):     # 同一行程呼叫多次只包一層
            def cpu_only(*_args, **_kwargs):
                return original(cuda=False, cudnn=False)

            cpu_only._ktv_cpu_only = True
            ort.preload_dlls = cpu_only
    return Separator
