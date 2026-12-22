# 安裝 uv（Python 環境與套件管理工具）—— 由 ktv-studio.bat 在找不到 uv 時呼叫（2026-10-17）
#
# ★這個檔案要存成 UTF-8 with BOM★ Windows PowerShell 5.1 讀沒有 BOM 的 .ps1 會用系統碼頁（cp950），
#   中文提示會變亂碼。
# ★先問再裝★ 會從 astral.sh 下載官方安裝程式並執行（uv 官方文件的標準裝法），裝到使用者自己的
#   %USERPROFILE%\.local\bin，不需要系統管理員權限。使用者說不要就停下來，告訴他去哪裡自己裝。

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Write-Host ''
Write-Host '找不到 uv —— 它會自動準備這個程式需要的 Python 3.12 與相關套件。'
Write-Host '官方安裝程式來自 https://astral.sh/uv （裝在你自己的使用者資料夾，不需要系統管理員權限）。'
Write-Host ''
$ans = Read-Host '要現在安裝 uv 嗎？[Y/n]'
if ($ans -and ($ans.Trim().ToLower() -notin @('y', 'yes', '是', '好'))) {
    Write-Host ''
    Write-Host '先不安裝。之後可以自己安裝 uv（https://docs.astral.sh/uv/），再雙擊一次 ktv-studio.bat。'
    exit 1
}
try {
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
} catch {
    Write-Host ''
    Write-Host "uv 安裝失敗：$($_.Exception.Message)"
    Write-Host '請檢查網路後再試一次，或照 https://docs.astral.sh/uv/ 自己安裝。'
    exit 1
}
Write-Host ''
Write-Host 'uv 裝好了，接著準備 Python 環境與套件（裝好後約 2 GB，有 NVIDIA 顯示卡約 5.5 GB，會花一些時間）。好了會自動打開網頁；字型、ffmpeg 等其他東西在網頁的「設定」頁「環境檢查」安裝。'
exit 0
