<#
.SYNOPSIS
    注册或卸载 AGY2 每日静默前向 OOS 追踪本机任务计划（零终端黑框）。
.DESCRIPTION
    遵循 Windows 零黑框无窗口交互准则，通过 wscript.exe 静默唤起
    scripts/launch_forward_tracker_silent.vbs（内部使用 WshShell.Run ..., 0, False + 8.3 短路径防御），
    作为 GitHub Actions 云端黑匣子的本机冗余保底，默认每日 22:15 静默核验。
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts/install_windows_forward_tracker.ps1
    powershell -ExecutionPolicy Bypass -File scripts/install_windows_forward_tracker.ps1 -RecordPrivateLedgers -RunNow
    powershell -ExecutionPolicy Bypass -File scripts/install_windows_forward_tracker.ps1 -Uninstall
#>

[CmdletBinding()]
param(
    [string]$TaskName = "AGY2_Daily_Forward_Tracker",
    [string]$TriggerTime = "22:15",
    [switch]$IncludePrivateAudit,
    [switch]$RecordPrivateLedgers,
    [switch]$RunNow,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
$vbsPath = Join-Path $scriptDir "launch_forward_tracker_silent.vbs"
$statusJson = Join-Path $repoRoot "data\cache\local_forward_tracker_last_run.json"

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "[OK] 已卸载本机定时任务: $TaskName" -ForegroundColor Green
    } else {
        Write-Host "[INFO] 未找到定时任务: $TaskName（无需卸载）" -ForegroundColor Yellow
    }
    exit 0
}

if (-not (Test-Path -LiteralPath $vbsPath)) {
    Write-Error "缺失静默引导脚本: $vbsPath"
    exit 1
}

$wscriptExe = Join-Path $env:SystemRoot "System32\wscript.exe"
if (-not (Test-Path -LiteralPath $wscriptExe)) {
    $wscriptExe = "wscript.exe"
}

$cleanVbs = $vbsPath.Trim().TrimEnd("\")
$argString = "//B //Nologo `"$cleanVbs`""
if ($IncludePrivateAudit) {
    $argString = "$argString --include-private-audit"
}
if ($RecordPrivateLedgers) {
    $argString = "$argString --record-private-ledgers"
}

$action = New-ScheduledTaskAction -Execute $wscriptExe -Argument $argString -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $TriggerTime
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "AGY2 v2.9+ Daily Forward OOS Tracker and Immutable Hash-Chain Local Backup (Zero-Console Silent)" `
    -Force | Out-Null

Write-Host "[OK] 已成功注册零黑框本机前向验真任务: $TaskName (每日 $TriggerTime)" -ForegroundColor Green
Write-Host "     引导器: $wscriptExe $argString" -ForegroundColor Cyan
Write-Host "     核验日志: $statusJson" -ForegroundColor Cyan

if ($RunNow) {
    Write-Host "[INFO] 正在静默触发首次核验（无终端窗口弹出）..." -ForegroundColor Cyan
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 2
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "[OK] 任务已触发 | LastRunTime=$($info.LastRunTime) | LastTaskResult=$($info.LastTaskResult)" -ForegroundColor Green
    Write-Host "     请约 5~15 秒后查看核验报告: $statusJson" -ForegroundColor Gray
}
