# cross-ai-chat 技能安装脚本（Windows PowerShell）。
# 把本仓库安装到本机豆包/AI 的 user_skills 目录，安装 Python 依赖并可选自测。
#
# 用法（在仓库目录下）：
#   powershell -ExecutionPolicy Bypass -File install.ps1
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Target <user_skills 目录>
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Link
#
# 选项：
#   -Target <dir>   显式指定 user_skills 目录（跳过自动探测）
#   -Link           用软链代替复制（便于在仓库目录 git pull 更新；默认复制）
#   -NoDeps         跳过 pip 安装 websockets
#   -NoSelftest     跳过本机回环自测

param(
    [string]$Target = "",
    [switch]$Link,
    [switch]$NoDeps,
    [switch]$NoSelftest
)

$ErrorActionPreference = "Stop"
$RepoDir = $PSScriptRoot

# 定位 Python（Windows 上通常为 python，回退 python3）
function Resolve-Python {
    foreach ($c in @("python", "python3")) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd) { return $c }
    }
    throw "未找到 Python，请先安装 Python 3 并加入 PATH 后重试。"
}
$Py = Resolve-Python

# 自动探测 user_skills 目录
if (-not $Target) {
    $candidates = @(
        $env:DOUBAO_USER_SKILLS,
        (Join-Path $env:LOCALAPPDATA "DoubaoWork\User Data\Default\.doubaowork\agent_mode\workspace\.user_skills"),
        (Join-Path $env:APPDATA "DoubaoWork\User Data\Default\.doubaowork\agent_mode\workspace\.user_skills"),
        (Join-Path $env:USERPROFILE ".doubao\agent_mode\workspace\.user_skills")
    ) | Where-Object { $_ -and (Test-Path $_) }
    $candidates = @($candidates)
    if ($candidates.Count -gt 0) { $Target = $candidates[0] }
}

if (-not $Target) {
    Write-Host "未找到 user_skills 目录。请用 -Target <目录> 显式指定（与 .skills 同级的 .user_skills 文件夹）。" -ForegroundColor Red
    exit 1
}

$Dest = Join-Path $Target "cross-ai-chat"
Write-Host "仓库目录：$RepoDir"
Write-Host "安装目标：$Dest"

# 脚本已位于安装目录时，避免把源目录当作旧版本先删除
$same = $false
try {
    $same = ([System.IO.Path]::GetFullPath($RepoDir).TrimEnd('\') `
        -eq [System.IO.Path]::GetFullPath($Dest).TrimEnd('\'))
} catch {}

New-Item -ItemType Directory -Force -Path $Target | Out-Null

if ($same) {
    Write-Host "脚本已位于安装目录，跳过文件复制。"
} else {
    if (Test-Path $Dest) {
        Write-Host "目标已存在，先移除旧版本：$Dest"
        Remove-Item -Recurse -Force $Dest
    }

    if ($Link) {
        try {
            New-Item -ItemType SymbolicLink -Path $Dest -Target $RepoDir | Out-Null
            Write-Host "已建立软链。"
        } catch {
            Write-Host "软链创建失败（Windows 需管理员或开发者模式），改为复制。" -ForegroundColor Yellow
            $Link = $false
        }
    }

    if (-not $Link) {
        New-Item -ItemType Directory -Force -Path $Dest | Out-Null
        Copy-Item -Path (Join-Path $RepoDir "*") -Destination $Dest -Recurse -Force
        Get-ChildItem -Path $Dest -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
        Write-Host "已复制文件。"
    }
}

if (-not $NoDeps) {
    Write-Host "检查 Python 依赖 websockets …"
    & $Py -c "import websockets" 2>$null
    if ($LASTEXITCODE -ne 0) {
        & $Py -m pip install websockets
    } else {
        Write-Host "websockets 已安装。"
    }
}

if (-not $NoSelftest) {
    Write-Host "运行本机回环自测 …"
    & $Py (Join-Path $Dest "scripts\selftest.py")
}

Write-Host ""
Write-Host "安装完成。重新加载豆包/AI 后即可使用 cross-ai-chat 技能。"
Write-Host "协议与联网说明：$Dest\references\protocol.md 、$Dest\references\network.md"
