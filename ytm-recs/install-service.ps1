# Installs ytm_recs as the NSSM service "larpify-ytm-recs" (port 4610). Run elevated. Idempotent.
$ErrorActionPreference = 'Stop'
$dir  = $PSScriptRoot
if (-not $dir) { $dir = Split-Path -Parent $MyInvocation.MyCommand.Path }
$name = 'larpify-ytm-recs'
$py   = Join-Path $dir '.venv\Scripts\python.exe'
$cfg  = Join-Path $dir 'config.toml'
$log  = 'D:\media\logs\larpify-ytm-recs.log'
$nssm = 'C:\Program Files\WinGet\Links\nssm.exe'
Start-Transcript -Path 'D:\media\logs\ytm-recs-install.log' -Force | Out-Null
try {
    foreach ($p in $py, $cfg, $nssm) { if (-not (Test-Path $p)) { throw "missing: $p" } }
    $svc = Get-Service $name -ErrorAction SilentlyContinue
    if ($svc) {
        if ($svc.Status -ne 'Stopped') {
            sc.exe stop $name | Out-Null
            for ($i = 0; $i -lt 30 -and (Get-Service $name).Status -ne 'Stopped'; $i++) { Start-Sleep 1 }
            if ((Get-Service $name).Status -ne 'Stopped') {   # NSSM services on this laptop hang in StopPending
                $svcPid = (Get-CimInstance Win32_Service -Filter "Name='$name'").ProcessId
                if ($svcPid) { taskkill /PID $svcPid /T /F | Out-Null; Start-Sleep 3 }
            }
        }
        & $nssm set $name Application $py | Out-Null
    } else {
        & $nssm install $name $py | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "nssm install failed" }
    }
    & $nssm set $name AppParameters '-m ytm_recs serve' | Out-Null
    & $nssm set $name AppDirectory $dir | Out-Null
    & $nssm set $name AppEnvironmentExtra "YTM_RECS_CONFIG=$cfg" | Out-Null
    & $nssm set $name AppStdout $log | Out-Null
    & $nssm set $name AppStderr $log | Out-Null
    & $nssm set $name AppRotateFiles 1 | Out-Null
    & $nssm set $name AppRotateOnline 1 | Out-Null
    & $nssm set $name AppRotateBytes 10485760 | Out-Null
    & $nssm set $name AppExit Default Restart | Out-Null
    & $nssm set $name AppRestartDelay 5000 | Out-Null
    & $nssm set $name Start SERVICE_AUTO_START | Out-Null
    & $nssm start $name | Out-Null

    $ok = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep 1
        try { $h = Invoke-RestMethod 'http://127.0.0.1:4610/health' -TimeoutSec 3; $ok = $true; break } catch {}
    }
    if (-not $ok) {
        sc.exe stop $name | Out-Null   # never leave a half-working service running
        throw "health check failed; see $log"
    }
    Write-Host "OK  $name running, auth_mode=$($h.auth_mode)"

    Get-NetFirewallRule -DisplayName 'Larpify ytm-recs' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName 'Larpify ytm-recs' -Group 'Larpify' -Direction Inbound -Action Allow `
        -Protocol TCP -LocalPort 4610 -Profile Private -RemoteAddress LocalSubnet | Out-Null
    Write-Host 'OK  firewall: TCP 4610 on Private/LocalSubnet'
} catch {
    Write-Host "FAILED: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    Stop-Transcript | Out-Null
}
