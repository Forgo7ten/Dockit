<#
.SYNOPSIS
    从本地源码或指定 Git 地址安装 Dockit 到 uv 全局工具环境。

.PARAMETER Source
    可选安装来源（本地仓库路径或 Git URL，默认使用当前仓库根目录）。

.PARAMETER Force
    当检测到 uv 工具目录之外的外部同名 dockit 命令冲突时强制继续安装。
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$Source,

    [switch]$Force
)

$ErrorActionPreference = 'Stop'

function Get-NormalizedPath {
    param([Parameter(Mandatory = $true)][string]$Path)
    return [System.IO.Path]::GetFullPath($Path).TrimEnd('\', '/')
}

$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not [string]::IsNullOrWhiteSpace($Source)) {
    $installSource = $Source
} else {
    $pyprojectPath = Join-Path $repoRoot 'pyproject.toml'
    if (-not (Test-Path -LiteralPath $pyprojectPath -PathType Leaf)) {
        Write-Error "未在 '$repoRoot' 找到 pyproject.toml，请传入 -Source。"
        exit 1
    }
    $installSource = $repoRoot
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error '未检测到 uv，请先安装 uv (https://docs.astral.sh/uv/) 后重试。'
    exit 1
}

$uvBinDirRaw = if (-not [string]::IsNullOrWhiteSpace($env:UV_TOOL_BIN_DIR)) {
    $env:UV_TOOL_BIN_DIR
} else {
    (& uv tool dir --bin 2>$null | Select-Object -First 1)
}
if ([string]::IsNullOrWhiteSpace($uvBinDirRaw)) {
    $uvBinDirRaw = Join-Path $HOME '.local\bin'
}
$resolvedUvBinDir = Get-NormalizedPath -Path $uvBinDirRaw.Trim()

if (-not $Force) {
    foreach ($cmd in @(Get-Command dockit -All -ErrorAction SilentlyContinue)) {
        if ($cmd.CommandType -in @('Alias', 'Function', 'Cmdlet')) {
            Write-Error "当前会话存在同名 $($cmd.CommandType) 'dockit'，请检查或加 -Force。"
            exit 1
        }
        if (-not [string]::IsNullOrWhiteSpace($cmd.Source)) {
            $cmdDir = Get-NormalizedPath -Path (Split-Path -Parent $cmd.Source)
            if ($cmdDir -ine $resolvedUvBinDir) {
                Write-Error "检测到外部同名命令 'dockit': $($cmd.Source)（uv 工具目录为 $resolvedUvBinDir）。确认继续请加 -Force。"
                exit 1
            }
        }
    }
}

Write-Host "正在安装 dockit 到 uv 全局工具环境: $installSource"
& uv tool install --force --reinstall $installSource
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "安装完成。现在可在任意位置运行: dockit --help"
