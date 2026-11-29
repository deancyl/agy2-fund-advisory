<#
.SYNOPSIS
    AGY2-FundAdvisory Phase 3 Windows 桌面客户端一键构建脚本 (Tauri 2)
.PARAMETER Standalone
    启用后会同时用 PyInstaller 冻结独立 Python Sidecar 并打包完整 Windows NSIS 安装包 (.exe)。
    默认仅编译轻量 Tauri 2 桌面客户端可执行文件（自动托管本机 Python 运行时，无控制台黑框）。
#>
param(
    [switch]$Standalone
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$env:PATH = "$env:USERPROFILE\.cargo\bin;$env:PATH"

Push-Location $RepoRoot
try {
    Write-Host "[1/4] 编译 React Web 前端静态产物..." -ForegroundColor Cyan
    Push-Location "$RepoRoot\web"
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "前端构建失败" }
    Pop-Location

    Write-Host "[2/4] 生成桌面端图标..." -ForegroundColor Cyan
    py -3 scripts/generate_desktop_icons.py
    if ($LASTEXITCODE -ne 0) { throw "图标生成失败" }

    if ($Standalone) {
        Write-Host "[3/4] 冻结 PyInstaller Python Sidecar 并汇集公开种子..." -ForegroundColor Cyan
        py -3 scripts/build_desktop_sidecar.py
        if ($LASTEXITCODE -ne 0) { throw "Sidecar 打包失败" }

        Write-Host "[4/4] 构建 Tauri 2 完整 Windows NSIS 安装包..." -ForegroundColor Cyan
        Push-Location "$RepoRoot\desktop"
        npx.cmd -y @tauri-apps/cli@^2 build --config src-tauri/tauri.bundle.conf.json
        if ($LASTEXITCODE -ne 0) { throw "Tauri NSIS 打包失败" }
        Pop-Location
        Write-Host "[OK] 完整安装包输出目录: desktop\src-tauri\target\release\bundle\nsis\" -ForegroundColor Green
    } else {
        Write-Host "[3/4] 汇集前端与只读种子资源..." -ForegroundColor Cyan
        py -3 scripts/build_desktop_sidecar.py --skip-pyinstaller
        if ($LASTEXITCODE -ne 0) { throw "资源汇集失败" }

        Write-Host "[4/4] 编译 Tauri 2 Release 桌面客户端..." -ForegroundColor Cyan
        Push-Location "$RepoRoot\desktop\src-tauri"
        cargo build --release
        if ($LASTEXITCODE -ne 0) { throw "Rust 编译失败" }
        Pop-Location
        Write-Host "[OK] 桌面端可执行文件: desktop\src-tauri\target\release\agy2-desktop.exe" -ForegroundColor Green
    }
} finally {
    Pop-Location
}
