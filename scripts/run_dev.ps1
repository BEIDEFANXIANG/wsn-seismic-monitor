﻿<#
.SYNOPSIS
    一键启动 WSN 地震监测预警平台（Python 计算服务 + Node 应用服务）。

.DESCRIPTION
    · 自动探测带 numpy 的 Python 解释器（$env:PYTHON → DSH 运行时 → PATH）
    · 默认只启动服务，不重新训练；产物缺失时自动补建缺口
    · -Bootstrap 显式检查产物；已齐全则跳过流水线（-Force 才强制重算）
    · -Force 强制全量重算（重建目录 + 重训模型 + 重跑 WSN）
    · 两个进程以隐藏窗口方式启动，PID / 进程名 / 启动时间记录在 dev.json
    · 后台常驻模式（EXIT_WITH_PARENT=0）：关窗口不影响服务，用 -Stop 停止
    · -Clean 兜底清理 8700–8709 上属于本项目的 node / python 监听
    · 启动失败会自动回滚本次拉起的进程；失败也写 dev.json 便于事后清理

.EXITCODE
    0  完全启动（Web + 计算服务都正常）
    1  启动失败（已回滚，无后台残留）
    2  部分启动（Web 正常，计算服务未就绪）
    3  另一个 run_dev 正在启动（启动锁被占用）

.EXAMPLE
    .\scripts\run_dev.ps1                 # 日常启动（不训练）
    .\scripts\run_dev.ps1 -Bootstrap      # 首次运行：缺什么补什么
    .\scripts\run_dev.ps1 -Force          # 重训模型 + 重建全部产物
    .\scripts\run_dev.ps1 -Stop           # 停止（校验 PID / 名称 / 启动时间后再杀）
    .\scripts\run_dev.ps1 -Clean          # 清理残留端口后照常启动
#>
param(
    [int]$Port = 8700,
    [int]$PyPort = 8701,
    [switch]$Bootstrap,
    [switch]$Force,
    [switch]$Clean,
    [switch]$Stop,
    [switch]$Hold,
    [switch]$Detach
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $root 'dev.json'
$lockPath = Join-Path $root 'dev.lock'

function Resolve-Python {
    $cands = @(
        $env:PYTHON,
        'python',
        'python3'
    ) | Where-Object { $_ }
    foreach ($p in $cands) {
        try {
            $ver = & $p -c "import numpy,sys;print(sys.version.split()[0])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $ver) {
                Write-Host "Python: $p (numpy OK, $ver)" -ForegroundColor DarkGray
                return $p
            }
        } catch { }
    }
    throw "未找到带 numpy 的 Python。请设置 `$env:PYTHON 指向解释器路径。"
}

# ---------------------------------------------------------------- 进程识别
function Get-ProcessInfo([int]$procId) {
    if ($procId -le 0) { return $null }
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if (-not $p) { return $null }
    $start = $null
    try { $start = $p.StartTime } catch { }
    $cmd = $null
    try { $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction Stop).CommandLine } catch { }
    [pscustomobject]@{ Id = $p.Id; Name = $p.ProcessName; Start = $start; Cmd = $cmd }
}

# 用 netstat 枚举监听端口：Get-NetTCPConnection 依赖 CIM，受限环境下会被拒
function Get-ProjectListeners([int]$from = 8700, [int]$to = 8709) {
    $result = @()
    $seen = @{}
    foreach ($line in (netstat -ano | Select-String 'LISTENING')) {
        $parts = ($line.Line -replace '\s+', ' ').Trim() -split ' '
        if ($parts.Count -lt 5) { continue }
        if ($parts[3] -ne 'LISTENING') { continue }
        $port = 0
        if (-not [int]::TryParse(($parts[1] -split ':')[-1], [ref]$port)) { continue }
        if ($port -lt $from -or $port -gt $to) { continue }
        $procId = 0
        if (-not [int]::TryParse($parts[4], [ref]$procId)) { continue }
        if ($seen.ContainsKey($procId)) { continue }
        $seen[$procId] = $true
        $result += [pscustomobject]@{ Port = $port; Pid = $procId }
    }
    return $result
}

function New-ProcRecord($proc, [string]$name) {
    $st = $null
    try { $st = $proc.StartTime.ToString('s') } catch { }
    $cmd = $null
    try { $cmd = (Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.Id)" -ErrorAction Stop).CommandLine } catch { }
    [pscustomobject]@{ pid = $proc.Id; name = $name; started = $st; cmd = $cmd }
}

# 只有"确实是本项目当初启动的那个进程"才允许结束，避免 PID 复用导致误杀
function Test-OurProcess($cur, $rec) {
    if (-not $cur) { return $false }
    if ($cur.Name -notin @('node', 'python')) { return $false }
    if ($rec.name -and $cur.Name -ne $rec.name) { return $false }
    if ($rec.started -and $cur.Start) {
        try {
            $recStart = [datetime]::Parse($rec.started)
            if ([math]::Abs(($cur.Start - $recStart).TotalSeconds) -gt 20) { return $false }
        } catch { }
    }
    if ($rec.cmd -and $cur.Cmd) {
        $a = "$($rec.cmd)".Trim()
        $b = "$($cur.Cmd)".Trim()
        if ($a -ne $b -and -not ((Test-ProjectCommandLine $a) -and (Test-ProjectCommandLine $b))) {
            return $false
        }
    } elseif ($cur.Cmd -and -not (Test-ProjectCommandLine $cur.Cmd)) {
        return $false
    }
    return $true
}

# 命令行是否属于本项目：run_dev 用「工作目录 + 相对路径」启动，
# 命令行里通常只有 server\index.js、py\service.py 这类入口，未必含项目根目录。
function Test-ProjectCommandLine([string]$cmd) {
    if ([string]::IsNullOrWhiteSpace($cmd)) { return $true }   # 查不到 → 退化为按名称+端口判断
    if ($cmd -match [regex]::Escape($root)) { return $true }
    if ($cmd -match 'server[\\/]index\.js') { return $true }
    if ($cmd -match 'py[\\/]service\.py') { return $true }
    if ($cmd -match 'py[\\/]cli\.py') { return $true }
    return $false
}

function Stop-Spawned($procs) {
    foreach ($pr in $procs) {
        if (-not $pr) { continue }
        $live = Get-Process -Id $pr.Id -ErrorAction SilentlyContinue
        if (-not $live) { continue }
        try {
            Stop-Process -Id $pr.Id -Force -ErrorAction Stop
            Write-Host "  已回滚 $($live.ProcessName) PID $($pr.Id)" -ForegroundColor Yellow
        } catch {
            Write-Host "  回滚 $($pr.Id) 失败：$($_.Exception.Message)" -ForegroundColor DarkGray
        }
    }
}

function Stop-Services {
    $killed = 0
    if (-not (Test-Path $runtime)) {
        Write-Host '没有找到 dev.json，改为按端口扫描 8700–8709。' -ForegroundColor DarkGray
        $info = $null
    } else {
        $info = Get-Content $runtime -Raw | ConvertFrom-Json
    }
    if ($null -eq $info) {
        $targets = @()
    } else {
        $targets = @()
        if ($info.node) { $targets += @{ rec = $info.node; label = 'Node' } }
        if ($info.py) { $targets += @{ rec = $info.py; label = 'Python' } }
        if ($targets.Count -eq 0) {
            if ($info.pid_node) { $targets += @{ rec = [pscustomobject]@{ pid = $info.pid_node }; label = 'Node(旧记录)' } }
            if ($info.pid_py) { $targets += @{ rec = [pscustomobject]@{ pid = $info.pid_py }; label = 'Python(旧记录)' } }
        }
    }

    foreach ($t in $targets) {
        $rec = $t.rec
        $targetId = 0
        try { $targetId = [int]$rec.pid } catch { }
        if ($targetId -le 0) { continue }

        $cur = Get-ProcessInfo $targetId
        if (-not $cur) {
            Write-Host "  $($t.label) PID $targetId 已不存在，跳过" -ForegroundColor DarkGray
            continue
        }
        if (-not (Test-OurProcess $cur $rec)) {
            Write-Host "  $($t.label) PID $targetId 现在是 $($cur.Name)（启动于 $($cur.Start)），与记录不符，跳过以免误杀" -ForegroundColor Yellow
            continue
        }
        try {
            Stop-Process -Id $targetId -Force -ErrorAction Stop
            Write-Host "  已停止 $($t.label) PID $targetId" -ForegroundColor Yellow
            $killed++
        } catch {
            Write-Host "  停止 $($t.label) PID $targetId 失败：$($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    Remove-Item $runtime -Force -ErrorAction SilentlyContinue

    # 端口兜底：dev.json 失效或进程跨会话时，按 8700–8709 清理本项目监听
    $left = @(Get-ProjectListeners)
    if ($left.Count -gt 0) {
        Write-Host '  按端口兜底清理…' -ForegroundColor Yellow
        foreach ($c in $left) {
            $info2 = Get-ProcessInfo $c.Pid
            if (-not $info2) {
                Write-Host "  端口 $($c.Port) ← PID $($c.Pid)：跨会话不可见；请用管理员 PowerShell 执行 taskkill /PID $($c.Pid) /F" -ForegroundColor Yellow
                continue
            }
            if ($info2.Name -notin @('node', 'python')) { continue }
            if (-not (Test-ProjectCommandLine $info2.Cmd)) { continue }
            try {
                Stop-Process -Id $info2.Id -Force -ErrorAction Stop
                Write-Host "  已停止 $($info2.Name) PID $($info2.Id)（端口 $($c.Port)）" -ForegroundColor Yellow
                $killed++
            } catch {
                Write-Host "  停止 PID $($info2.Id) 失败：$($_.Exception.Message)" -ForegroundColor Yellow
            }
        }
    }
    if ($killed -eq 0) { Write-Host '  没有需要停止的进程。' -ForegroundColor DarkGray }
    Write-Host '服务已停止。' -ForegroundColor Yellow
}

if ($Clean) {
    Write-Host '清理 8700–8709 上属于本项目的 node / python 监听…' -ForegroundColor Yellow
    $listeners = Get-ProjectListeners
    $killed = 0
    foreach ($c in $listeners) {
        $info = Get-ProcessInfo $c.Pid
        if (-not $info) {
            Write-Host "  端口 $($c.Port) ← PID $($c.Pid)：跨会话不可见，需管理员权限或注销后释放" -ForegroundColor Yellow
            continue
        }
        if ($info.Name -notin @('node', 'python')) {
            Write-Host "  跳过端口 $($c.Port) ← $($info.Name) PID $($info.Id)（不是 node/python）" -ForegroundColor DarkGray
            continue
        }
        if (-not (Test-ProjectCommandLine $info.Cmd)) {
            $snippet = if ($info.Cmd) { $info.Cmd.Substring(0, [Math]::Min(70, $info.Cmd.Length)) } else { '（命令行不可查）' }
            Write-Host "  跳过 PID $($info.Id)（$($info.Name)，命令行不属于本项目）：$snippet" -ForegroundColor DarkGray
            continue
        }
        try {
            Stop-Process -Id $info.Id -Force -ErrorAction Stop
            Write-Host "  已停止 $($info.Name) PID $($info.Id)（端口 $($c.Port)）"
            $killed++
        } catch {
            Write-Host "  停止 PID $($info.Id) 失败：$($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    if ($killed -eq 0 -and $listeners.Count -eq 0) { Write-Host '  没有需要清理的进程。' -ForegroundColor DarkGray }

    # 清理后复核：还有谁占着这些端口，逐条列出来
    $left = @(Get-ProjectListeners)
    if ($left.Count -gt 0) {
        Write-Host '  以下端口仍被占用：' -ForegroundColor Yellow
        foreach ($c in $left) {
            $p = Get-Process -Id $c.Pid -ErrorAction SilentlyContinue
            $who = if ($p) { "$($p.ProcessName) PID $($p.Id)" } else { "PID $($c.Pid)（跨会话，不可见）" }
            Write-Host "    端口 $($c.Port) ← $who" -ForegroundColor Yellow
        }
    }
    Start-Sleep -Milliseconds 500
}

if ($Stop) { Stop-Services; exit 0 }

$python = Resolve-Python
$node = (Get-Command node -ErrorAction SilentlyContinue).Source
if (-not $node) { throw '未找到 node，请安装 Node.js 并加入 PATH，或设置 $env:PYTHON 类似方式指定。' }
if (-not (Test-Path $node) -and -not (Get-Command $node -ErrorAction SilentlyContinue)) {
    throw '未找到 node，可执行文件不存在。'
}

# ---------------------------------------------------------------- 产物检查
$dbFile = Join-Path $root 'data\app.db'
$modelLstm = Join-Path $root 'data\models\lstm.npz'
$modelAe = Join-Path $root 'data\models\ae.npz'

function Test-Artifact([string]$path) {
    if (-not (Test-Path $path)) { return $false }
    try { return (Get-Item $path).Length -gt 0 } catch { return $false }
}

$artifactsReady = (Test-Artifact $dbFile) -and (Test-Artifact $modelLstm) -and (Test-Artifact $modelAe)

if ($Force) {
    Write-Host '[1/2] 强制重算全部产物（目录 → 统计 → 特征 → 训练 → WSN）…' -ForegroundColor Cyan
    Push-Location $root
    & $python 'py\pipeline.py' '--stage' 'all'
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { throw '流水线执行失败' }
} elseif (-not $artifactsReady) {
    Write-Host '[1/2] 产物缺失或不完整，自动补建（缺什么补什么）…' -ForegroundColor Cyan
    Push-Location $root
    & $python 'py\pipeline.py' '--stage' 'auto'
    $code = $LASTEXITCODE
    Pop-Location
    if ($code -ne 0) { throw '流水线执行失败' }
} elseif ($Bootstrap) {
    Write-Host '[1/2] 产物已就绪（app.db / lstm.npz / ae.npz），跳过流水线；如需重算请用 -Force' -ForegroundColor DarkGray
} else {
    Write-Host '[1/2] 复用已训练的模型与数据，跳过流水线（需要重训请加 -Force）' -ForegroundColor DarkGray
}

Write-Host '[2/2] 启动服务…' -ForegroundColor Cyan

# ---------------------------------------------------------------- 启动锁
# 两个 run_dev 同时启动时端口探测会互相看不见对方（TOCTOU），用独占文件串行化
if (Test-Path $lockPath) {
    $age = (Get-Date) - (Get-Item $lockPath).LastWriteTime
    if ($age.TotalSeconds -gt 120) { Remove-Item $lockPath -Force -ErrorAction SilentlyContinue }
}
try {
    $script:lockStream = [System.IO.File]::Open($lockPath, [System.IO.FileMode]::CreateNew,
        [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
} catch {
    Write-Host '另一个 run_dev 正在启动中（dev.lock 被占用），请等它结束再试。' -ForegroundColor Yellow
    Write-Host '若确认没有其它启动在跑，删除 dev.lock 后重试。' -ForegroundColor Yellow
    exit 3
}

# ---------------------------------------------------------------- 端口分配
$script:ReservedPorts = New-Object System.Collections.Generic.HashSet[int]
function Find-FreePort([int]$start, [int]$tries = 20) {
    for ($i = 0; $i -lt $tries; $i++) {
        $p = $start + $i
        if ($script:ReservedPorts.Contains($p)) { continue }
        $client = New-Object System.Net.Sockets.TcpClient
        $busy = $false
        try {
            $client.Connect('127.0.0.1', $p)
            $busy = $true
            $client.Close()
        } catch { }
        if (-not $busy) {
            [void]$script:ReservedPorts.Add($p)
            return $p
        }
    }
    throw "端口 $start ~ $($start + $tries - 1) 均被占用"
}

try {
    $askedPy = $PyPort
    $askedWeb = $Port
    $PyPort = Find-FreePort $PyPort
    $Port = Find-FreePort $Port
    if ($PyPort -ne $askedPy) { Write-Host "  计算服务端口 $askedPy 被占用，改用 $PyPort" -ForegroundColor Yellow }
    if ($Port -ne $askedWeb) { Write-Host "  Web 端口 $askedWeb 被占用，改用 $Port" -ForegroundColor Yellow }
} catch {
    if ($script:lockStream) { try { $script:lockStream.Close() } catch { }; Remove-Item $lockPath -Force -ErrorAction SilentlyContinue }
    throw
}

$env:PY_PORT = "$PyPort"
$env:PORT = "$Port"
# 后台常驻模式：不随启动器退出（与前台 npm start 的"父进程退出即关闭"区分）；停止请用 -Stop
$keepAlive = -not $Detach
if (-not $keepAlive) { $env:EXIT_WITH_PARENT = '0' }   # Detach 模式才与父进程解绑

# ---------------------------------------------------------------- 拉起 + 校验
$pyProc = $null
$webProc = $null
$status = 'failed'
$detail = ''

try {
    $pyProc = Start-Process -FilePath $python -ArgumentList @('py\service.py', '--port', $PyPort) `
        -WorkingDirectory $root -WindowStyle Hidden -PassThru
    Start-Sleep -Milliseconds 900
    if ($pyProc.HasExited) {
        throw "Python 服务启动后立即退出（退出码 $($pyProc.ExitCode)）；端口 $PyPort 可能已被占用"
    }

    $webProc = Start-Process -FilePath $node -ArgumentList @('server\index.js') `
        -WorkingDirectory $root -WindowStyle Hidden -PassThru
    Start-Sleep -Seconds 2
    if ($webProc.HasExited) {
        throw "Node 服务启动后立即退出（退出码 $($webProc.ExitCode)）"
    }

    # 健康检查：最多等 8 秒
    $h = $null
    for ($i = 0; $i -lt 16; $i++) {
        try {
            $h = Invoke-RestMethod "http://127.0.0.1:$Port/api/health" -TimeoutSec 3
            break
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }
    if (-not $h) { throw "Node 健康检查失败：http://127.0.0.1:$Port/api/health 无响应" }

    $pyTarget = "$($h.data.python.target)"
    if ($pyTarget -and $pyTarget -ne "http://127.0.0.1:$PyPort") {
        throw "Node 指向的计算服务是 $pyTarget，与本次启动端口 $PyPort 不一致"
    }

    if ($h.data.python.ready) {
        $status = 'ok'
    } else {
        $status = 'partial'
        $why = "$($h.data.python.last_error)"
        if (-not $why) { $why = "健康检查未通过（/health 无响应或返回异常）" }
        $detail = "计算服务未就绪：$why"
    }
} catch {
    $status = 'failed'
    $detail = $_.Exception.Message
    Write-Host "  启动失败：$detail" -ForegroundColor Red
    Write-Host '  回滚本次启动的进程…' -ForegroundColor Yellow
    Stop-Spawned @($pyProc, $webProc)
    $pyProc = $null
    $webProc = $null
} finally {
    Remove-Item Env:\EXIT_WITH_PARENT -ErrorAction SilentlyContinue

    # 失败也写 dev.json：便于事后用 -Stop 兜底清理（进程已回滚时 pid 记 0）
    $nodeRec = if ($webProc) { New-ProcRecord $webProc 'node' } else { $null }
    $pyRec = if ($pyProc) { New-ProcRecord $pyProc 'python' } else { $null }
    [ordered]@{
        pid_node = $(if ($webProc) { $webProc.Id } else { 0 })
        pid_py   = $(if ($pyProc) { $pyProc.Id } else { 0 })
        node     = $nodeRec
        py       = $pyRec
        port     = $Port
        py_port  = $PyPort
        started  = (Get-Date).ToString('s')
        status   = $status
    } | ConvertTo-Json -Depth 4 | Set-Content -Path $runtime -Encoding UTF8

    if ($script:lockStream) {
        try { $script:lockStream.Close() } catch { }
        $script:lockStream = $null
        Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
    }
}

if ($status -eq 'failed') {
    Write-Host ''
    Write-Host '  启动失败：本次拉起的进程已回滚，未留下后台残留。' -ForegroundColor Red
    Write-Host "  详情：$detail" -ForegroundColor Red
    Write-Host ''
    exit 1
}

Write-Host ''
if ($status -eq 'ok') {
    Write-Host '  平台已启动（Web + 计算服务均正常）' -ForegroundColor Green
} else {
    Write-Host '  部分启动：Web 可用，计算服务未就绪' -ForegroundColor Yellow
    Write-Host "  原因：$detail" -ForegroundColor Yellow
    Write-Host '  修复后可重跑本脚本，或按提示单独启动计算服务' -ForegroundColor Yellow
}
Write-Host "  大屏地址   http://127.0.0.1:$Port"
Write-Host "  计算服务   http://127.0.0.1:$PyPort/health"
Write-Host "  停止服务   .\scripts\run_dev.cmd -Stop"
Write-Host ''

if ($status -eq 'partial') { exit 2 }
if ($keepAlive) {
    Write-Host '  关掉本窗口即可停止服务（子进程 10 秒内自动退出）' -ForegroundColor DarkGray
    Write-Host '  常用：.\scripts\stop_dev.cmd 一键停止' -ForegroundColor DarkGray
    while ($true) {
        Start-Sleep -Seconds 2
        $alive = 0
        foreach ($proc in @($webProc, $pyProc)) {
            if (-not $proc) { continue }
            try { $null = Get-Process -Id $proc.Id -ErrorAction Stop; $alive++ } catch { }
        }
        if ($alive -eq 0) { break }
    }
}
exit 0
