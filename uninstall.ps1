#Requires -Version 5.1
# Removes Larpify services, firewall rules, scheduled task and (optionally) files. Asks before deleting anything.
param([string]$ConfigPath)
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $ConfigPath) { $ConfigPath = Join-Path $ScriptDir 'config.psd1' }
$ErrorActionPreference = 'Stop'
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run elevated (right-click > Run as administrator).' }
$Cfg = Import-PowerShellDataFile $ConfigPath; $Root = $Cfg.Root

function Confirm-Step([string]$q) { (Read-Host "$q [y/N]") -match '^(y|yes)$' }

$svcs = Get-Service 'larpify-*' -ErrorAction SilentlyContinue
Write-Host "Services: $(($svcs.Name) -join ', ')"
if ($svcs -and (Confirm-Step 'Stop and remove these services?')) {
    $nssm = (Get-Command nssm.exe -ErrorAction SilentlyContinue).Source
    foreach ($s in $svcs) {
        if ($nssm) { & $nssm stop $s.Name confirm | Out-Null; & $nssm remove $s.Name confirm | Out-Null }
        else { Stop-Service $s.Name -Force -ErrorAction SilentlyContinue; sc.exe delete $s.Name | Out-Null }
        Write-Host "  removed $($s.Name)"
    }
}
if (Confirm-Step 'Remove firewall rules, the daily update task and the Defender exclusion?') {
    Get-NetFirewallRule -Group 'Larpify' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Unregister-ScheduledTask -TaskName 'Larpify daily update' -Confirm:$false -ErrorAction SilentlyContinue
    Remove-MpPreference -ExclusionPath "$Root\data" -ErrorAction SilentlyContinue
    Write-Host '  done'
}
if (Confirm-Step "Delete app binaries and configs ($Root\apps, $Root\config, $Root\logs)? Secrets and app databases are lost.") {
    Remove-Item "$Root\apps","$Root\config","$Root\logs" -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host '  deleted'
}
if (Confirm-Step "Delete ALL MEDIA in $Root\data (music library, downloads, cache)? This cannot be undone.") {
    if ((Read-Host "Type DELETE to confirm") -ceq 'DELETE') { Remove-Item "$Root\data" -Recurse -Force; Write-Host '  deleted' }
}
Write-Host 'winget packages (yt-dlp, ffmpeg, NSSM, Python 3.12, Deluge, Chromaprint) and power settings were left in place.'
