param(
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$PreviousSha,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$CurrentSha,
    [ValidateRange(1,2147483647)][int]$Previous = 7,
    [ValidateRange(1,2147483647)][int]$Current = 8
)

$ErrorActionPreference = 'Stop'
$log = Join-Path $PSScriptRoot 'result.log'
if (Test-Path -LiteralPath $log) { throw '请使用全新的测试目录' }
$python = uv python find --offline --system 3.15.2
if ($LASTEXITCODE -ne 0) { throw '找不到 CPython 3.15.2' }

# SSH 会话没有交互式桌面。让当前登录用户以普通权限运行 WebView2。
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$name = 'ghrah-upgrade-' + [guid]::NewGuid().ToString('N')
$action = New-ScheduledTaskAction -Execute $python -WorkingDirectory $PSScriptRoot -Argument (
    '-I -B windows_upgrade.py ' + $PreviousSha + ' ' + $CurrentSha + ' --previous ' + $Previous + ' --current ' + $Current
)
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Principal $principal -Settings $settings | Out-Null
try {
    Start-ScheduledTask -TaskName $name
    do {
        Start-Sleep -Seconds 3
    } while ((Get-ScheduledTask -TaskName $name).State -in @('Running', 'Queued'))
    $result = (Get-ScheduledTaskInfo -TaskName $name).LastTaskResult
    if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Encoding UTF8 }
    if ($result -ne 0 -or (Get-Content -LiteralPath $log -Tail 1) -ne 'PASS') {
        throw "升级验证失败，任务返回 $result"
    }
} finally {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
}
