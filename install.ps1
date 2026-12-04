#Requires -Version 5.1
<#
  Larpify server installer. Idempotent: safe to re-run.
  Run via install.cmd (self-elevates). Settings: config.psd1. Secrets: <Root>\config\secrets.json.
#>
[CmdletBinding()]
param([string]$ConfigPath, [switch]$Fresh)
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $ConfigPath) { $ConfigPath = Join-Path $ScriptDir 'config.psd1' }

$ErrorActionPreference = 'Stop'
$ProgressPreference    = 'SilentlyContinue'   # Invoke-WebRequest is very slow with progress on PS 5.1
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'install.ps1 must run elevated. Double-click install.cmd instead.'
}

$Cfg  = Import-PowerShellDataFile $ConfigPath
$Root = $Cfg.Root
$P    = $Cfg.Ports
$Dirs = [ordered]@{
    Data       = "$Root\data"
    Torrents   = "$Root\data\torrents\music"
    SlskdDone  = "$Root\data\slskd\complete"
    SlskdInc   = "$Root\data\slskd\incomplete"
    Cache      = "$Root\data\ondemand\cache"
    Music      = "$Root\data\music"
    Config     = "$Root\config"
    Apps       = "$Root\apps"
    Logs       = "$Root\logs"
}
$Manual  = New-Object System.Collections.Generic.List[string]
$Results = [ordered]@{}

# ------------------------------------------------------------------ helpers
function Write-Step([string]$m) { Write-Host ""; Write-Host "==> $m" -ForegroundColor Cyan }
function Write-Ok([string]$m)   { Write-Host "    OK  $m" -ForegroundColor Green }
function Write-Warn2([string]$m){ Write-Host "    !!  $m" -ForegroundColor Yellow }
function Fail([string]$m)       { throw "FAILED: $m" }

function New-Secret([int]$len = 32) {
    $bytes = New-Object byte[] $len
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    ($bytes | ForEach-Object { $_.ToString('x2') }) -join '' | ForEach-Object { $_.Substring(0, $len) }
}

function Update-PathEnv {
    $env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
}

function Find-Exe([string]$name, [string[]]$extraGlobs) {
    Update-PathEnv
    $c = Get-Command $name -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($c) { return $c.Source }
    foreach ($g in $extraGlobs) {
        $f = Get-ChildItem -Path $g -Recurse -Filter $name -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($f) { return $f.FullName }
    }
    return $null
}

function Wait-Http([string]$url, [int]$timeoutSec = 120, [hashtable]$headers = @{}) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5 -Headers $headers
            if ($r.StatusCode -lt 500) { return $true }
        } catch {
            if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -lt 500) { return $true }
        }
        Start-Sleep -Seconds 2
    }
    return $false
}

function Wait-Port([int]$port, [int]$timeoutSec = 60) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        $t = New-Object Net.Sockets.TcpClient
        try { $t.Connect('127.0.0.1', $port); $t.Close(); return $true } catch { Start-Sleep -Seconds 2 } finally { $t.Dispose() }
    }
    return $false
}

function Get-LanIP {
    if ($Cfg.ServerIP) { return $Cfg.ServerIP }
    $ip = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } |
          Select-Object -First 1 | ForEach-Object { $_.IPv4Address.IPAddress }
    if (-not $ip) { Fail 'Could not detect LAN IP. Set ServerIP in config.psd1.' }
    return $ip
}

# ------------------------------------------------------------------ secrets
function Get-Secrets {
    $f = "$($Dirs.Config)\secrets.json"
    $s = @{}
    if (Test-Path $f) {
        (Get-Content $f -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $s[$_.Name] = $_.Value }
    }
    foreach ($k in 'LidarrApiKey','ProwlarrApiKey','SlskdApiKey','SlskdWebPassword','NavidromeAdminPassword','DelugeWebPassword') {
        if (-not $s[$k]) { $s[$k] = New-Secret 32 }
    }
    # Passwords set in config.psd1 replace the stored ones; the old value is kept so reruns can change it in place.
    # Pending changes live in secrets.json (PendingOld) until applied, so a failed run retries them.
    $script:OldPw = @{}
    if ($s['PendingOld']) { $s['PendingOld'].PSObject.Properties | ForEach-Object { $script:OldPw[$_.Name] = $_.Value } }
    foreach ($k in 'DelugeWebPassword','NavidromeAdminPassword') {
        if ($Cfg[$k] -and $Cfg[$k] -ne $s[$k]) {
            if (-not $script:OldPw.ContainsKey($k)) { $script:OldPw[$k] = $s[$k] }
            $s[$k] = $Cfg[$k]
        }
    }
    $s['PendingOld'] = $script:OldPw
    return $s
}
function Complete-PwChange([string]$k) {
    if ($OldPw.ContainsKey($k)) { $OldPw.Remove($k); $Secrets['PendingOld'] = $OldPw; Save-Secrets $Secrets }
}
function Save-Secrets($s) {
    $f = "$($Dirs.Config)\secrets.json"
    ($s | ConvertTo-Json) | Set-Content -Path $f -Encoding UTF8
    # Only SYSTEM and Administrators may read it
    icacls $f /inheritance:r /grant:r 'SYSTEM:F' 'Administrators:F' | Out-Null
}

# ------------------------------------------------------------------ winget
function Install-Winget([string]$id, [string]$scope = 'machine') {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Fail 'winget not found. Install "App Installer" from the Microsoft Store, then re-run.'
    }
    $show = winget show --id $id -e --accept-source-agreements 2>&1 | Out-String
    if ($show -notmatch [regex]::Escape("[$id]")) { Fail "winget package '$id' not found in the winget source." }
    $list = winget list --id $id -e --accept-source-agreements 2>&1 | Out-String
    if ($list -match [regex]::Escape($id)) { Write-Ok "$id already installed"; return }
    winget install --id $id -e --silent --scope $scope --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
    if ($LASTEXITCODE -ne 0) {
        # some packages have no machine-scope installer; retry without scope
        winget install --id $id -e --silent --accept-package-agreements --accept-source-agreements --disable-interactivity | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail "winget install $id exited with $LASTEXITCODE" }
    }
    Write-Ok "$id installed"
}

# ------------------------------------------------------------------ downloads
function Save-Zip([string]$url, [string]$dest, [string]$label) {
    $tmp = Join-Path $env:TEMP ("larpify_" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory $tmp | Out-Null
    try {
        $zip = "$tmp\pkg.zip"
        Write-Host "    downloading $label ..."
        try { Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing }
        catch { Fail "Download of $label failed ($url): $($_.Exception.Message)" }
        Expand-Archive -Path $zip -DestinationPath "$tmp\x" -Force
        # Servarr zips contain a single top folder; flatten it
        $inner = Get-ChildItem "$tmp\x"
        $src = if ($inner.Count -eq 1 -and $inner[0].PSIsContainer) { $inner[0].FullName } else { "$tmp\x" }
        New-Item -ItemType Directory -Force $dest | Out-Null
        Copy-Item -Path "$src\*" -Destination $dest -Recurse -Force
    } finally { Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue }
}

function Get-ServarrUrl([string]$app, [string]$branch) {
    # Official Servarr update API (verified for lidarr/prowlarr on 2026-12-04): redirects to the newest build of the branch.
    $url = "https://$app.servarr.com/v1/update/$branch/updatefile?os=windows&runtime=netcore&arch=x64"
    try {
        # Headers only (Close() aborts the body); side-branch artifacts on Azure DevOps expire and return 404
        $req = [Net.HttpWebRequest]::Create($url); $req.Method = 'GET'
        $resp = $req.GetResponse()
        $name = $null
        if ([uri]::UnescapeDataString($resp.ResponseUri.AbsoluteUri) -match '(\w+\.\w+\.[\d.]+\.windows-core-x64\.zip)') { $name = $Matches[1] }
        $resp.Close()
    } catch { return $null }
    if (-not $name) { $name = $branch }
    return @{ Url = $url; Version = $name }
}

function Get-GitHubAsset([string]$repo, [string]$regex) {
    $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/$repo/releases/latest" -UseBasicParsing -Headers @{ 'User-Agent' = 'larpify-installer' }
    $a = $rel.assets | Where-Object { $_.name -match $regex } | Select-Object -First 1
    if (-not $a) { Fail "No asset matching /$regex/ in latest release of $repo ($($rel.tag_name))." }
    return @{ Url = $a.browser_download_url; Version = $rel.tag_name; Name = $a.name }
}

# ------------------------------------------------------------------ NSSM services
$script:Nssm = $null
# Stop a service; if it hangs in StopPending (seen with larpify-lidarr), kill its process so it can start again.
function Stop-ServiceHard([string]$name, [int]$sec = 30) {
    $svc = Get-Service -Name $name -ErrorAction SilentlyContinue
    if (-not $svc -or $svc.Status -eq 'Stopped') { return }
    sc.exe stop $name | Out-Null
    $end = (Get-Date).AddSeconds($sec)
    while ((Get-Date) -lt $end) { $svc.Refresh(); if ($svc.Status -eq 'Stopped') { return }; Start-Sleep 1 }
    $svcPid = (Get-CimInstance Win32_Service -Filter "Name='$name'").ProcessId
    if ($svcPid) {
        Get-CimInstance Win32_Process -Filter "ParentProcessId=$svcPid" | ForEach-Object { taskkill /PID $_.ProcessId /T /F | Out-Null }
        taskkill /PID $svcPid /T /F | Out-Null
    }
    Start-Sleep 3; $svc.Refresh()
    if ($svc.Status -ne 'Stopped') { Fail "$name is stuck in $($svc.Status) and could not be killed; reboot and re-run." }
    Write-Warn2 "$name hung while stopping; killed it"
}
function Set-NssmService([string]$name, [string]$exe, [string]$appArgs, [string]$workDir, [hashtable]$envVars = @{}) {
    $existing = Get-Service -Name $name -ErrorAction SilentlyContinue
    if ($existing) {
        Stop-ServiceHard $name
        & $Nssm set $name Application $exe | Out-Null
    } else {
        & $Nssm install $name $exe | Out-Null
        if ($LASTEXITCODE -ne 0) { Fail "nssm install $name failed" }
    }
    & $Nssm set $name AppParameters $appArgs | Out-Null
    & $Nssm set $name AppDirectory $workDir | Out-Null
    & $Nssm set $name Start SERVICE_AUTO_START | Out-Null
    & $Nssm set $name AppStdout "$($Dirs.Logs)\$name.log" | Out-Null
    & $Nssm set $name AppStderr "$($Dirs.Logs)\$name.log" | Out-Null
    & $Nssm set $name AppRotateFiles 1 | Out-Null
    & $Nssm set $name AppRotateOnline 1 | Out-Null
    & $Nssm set $name AppRotateBytes $Cfg.ServiceLogRotateBytes | Out-Null
    & $Nssm set $name AppExit Default Restart | Out-Null
    & $Nssm set $name AppRestartDelay 5000 | Out-Null
    if ($envVars.Count) {
        $pairs = $envVars.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }
        & $Nssm set $name AppEnvironmentExtra @pairs | Out-Null
    }
}

function Start-AndCheck([string]$name, [scriptblock]$health, [string]$what) {
    & $Nssm start $name | Out-Null
    if (-not (& $health)) {
        Stop-ServiceHard $name   # never leave a half-working service running
        Fail "$name did not pass its health check ($what). See $($Dirs.Logs)\$name.log"
    }
    Write-Ok "$name running ($what)"
}

# ------------------------------------------------------------------ Servarr API
function Invoke-Arr([string]$base, [string]$key, [string]$method, [string]$path, $body = $null) {
    $p = @{ Uri = "$base$path"; Method = $method; Headers = @{ 'X-Api-Key' = $key }; UseBasicParsing = $true }
    if ($null -ne $body) { $p.Body = ($body | ConvertTo-Json -Depth 20); $p.ContentType = 'application/json' }
    try { $r = Invoke-RestMethod @p; return $r }   # assign first: PS 5.1 emits a JSON array as one pipeline item
    catch {
        $detail = ''
        if ($_.Exception.Response) {
            $sr = New-Object IO.StreamReader($_.Exception.Response.GetResponseStream()); $detail = $sr.ReadToEnd()
        }
        Fail "$method $base$path -> $($_.Exception.Message) $detail"
    }
}

# Fill schema fields by name; unknown names are a loud failure (schema changed upstream)
function Set-Fields($item, [hashtable]$values) {
    foreach ($k in $values.Keys) {
        $f = $item.fields | Where-Object { $_.name -eq $k }
        if (-not $f) { Fail "Field '$k' not in $($item.implementation) schema. Available: $(($item.fields.name) -join ', ')" }
        $f | Add-Member -NotePropertyName value -NotePropertyValue $values[$k] -Force   # empty fields omit 'value'
    }
}

function Get-SchemaItem([string]$base, [string]$key, [string]$path, [string]$implRegex) {
    $schema = Invoke-Arr $base $key GET "$path/schema"
    return $schema | Where-Object { $_.implementation -match $implRegex } | Select-Object -First 1
}

function Wait-ArrCommand([string]$base, [string]$key, [int]$id, [int]$timeoutSec = 300) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        $c = Invoke-Arr $base $key GET "/api/v1/command/$id"
        if ($c.status -in 'completed') { return $c }
        if ($c.status -in 'failed','aborted','cancelled','orphaned') { Fail "Command $($c.name) $($c.status): $($c.message)" }
        Start-Sleep -Seconds 3
    }
    Fail "Command $id timed out"
}

function Write-ServarrConfig([string]$dir, [int]$port, [string]$apiKey, [string]$branch, [string]$instance) {
    New-Item -ItemType Directory -Force $dir | Out-Null
    $f = "$dir\config.xml"
    if (Test-Path $f) {
        [xml]$x = Get-Content $f -Raw
    } else {
        [xml]$x = '<Config></Config>'
    }
    $want = [ordered]@{
        BindAddress = '*'; Port = "$port"; EnableSsl = 'False'; LaunchBrowser = 'False'
        ApiKey = $apiKey; AuthenticationMethod = 'Forms'; AuthenticationRequired = 'DisabledForLocalAddresses'
        Branch = $branch; LogLevel = 'info'; InstanceName = $instance
    }
    foreach ($k in $want.Keys) {
        $e = $x.DocumentElement.SelectSingleNode($k)
        if (-not $e) { $e = $x.CreateElement($k); [void]$x.DocumentElement.AppendChild($e) }
        $e.InnerText = $want[$k]
    }
    $x.Save($f)
}

# ------------------------------------------------------------------ resume checkpoints
# Finished steps are recorded in <Root>\config\install-state.json and skipped on the next run.
# Run `install.cmd -Fresh` to ignore them.
$StateFile = "$Root\config\install-state.json"
if ($Fresh -and (Test-Path $StateFile)) { Remove-Item $StateFile -Force }
function Test-Done([string]$step) {
    if (-not (Test-Path $StateFile)) { return $false }
    $done = @((Get-Content $StateFile -Raw | ConvertFrom-Json).done)
    if ($done -contains $step) { Write-Host "    --  '$step' already done (skipped)" -ForegroundColor DarkGray; return $true }
    return $false
}
function Set-Done([string]$step) {
    $done = @()
    if (Test-Path $StateFile) { $done = @((Get-Content $StateFile -Raw | ConvertFrom-Json).done) }
    if ($done -notcontains $step) { $done += $step }
    (@{ done = $done } | ConvertTo-Json) | Set-Content $StateFile -Encoding UTF8
}

# ================================================================== MAIN
foreach ($d in $Dirs.Values) { New-Item -ItemType Directory -Force $d | Out-Null }
Start-Transcript -Path "$($Dirs.Logs)\install.log" -Append | Out-Null
try {
    $LanIP   = Get-LanIP
    $Secrets = Get-Secrets
    Save-Secrets $Secrets
    Write-Step "Folder tree ready under $Root; LAN IP $LanIP"

    # ---------------------------------------------------------- 2. winget packages
    Write-Step 'Installing packages via winget'
    if (-not (Test-Done 'packages')) {
        foreach ($id in 'yt-dlp.yt-dlp','Gyan.FFmpeg','NSSM.NSSM','Python.Python.3.12','DelugeTeam.Deluge','AcoustID.Chromaprint') {
            Install-Winget $id
        }
        Set-Done 'packages'
    }
    $wg = @("$env:ProgramFiles\WinGet", "$env:LOCALAPPDATA\Microsoft\WinGet")
    $script:Nssm = Find-Exe 'nssm.exe' $wg;            if (-not $Nssm) { Fail 'nssm.exe not found after install' }
    $YtDlp  = Find-Exe 'yt-dlp.exe' $wg;               if (-not $YtDlp) { Fail 'yt-dlp.exe not found after install' }
    $Ffmpeg = Find-Exe 'ffmpeg.exe' $wg;               if (-not $Ffmpeg) { Fail 'ffmpeg.exe not found after install' }
    $Fpcalc = Find-Exe 'fpcalc.exe' $wg;               if (-not $Fpcalc) { Write-Warn2 'fpcalc.exe not found (AcoustID tagging in the Gateway will be disabled)' }
    $Python = Find-Exe 'python.exe' @("$env:ProgramFiles\Python312", "$env:LOCALAPPDATA\Programs\Python\Python312")
    if (-not $Python -or (& $Python --version) -notmatch '3\.12') {
        $Python = @("$env:ProgramFiles\Python312\python.exe", "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    }
    if (-not $Python) { Fail 'Python 3.12 not found after install' }
    $DelugeDir = "$env:ProgramFiles\Deluge"; $DelugeCfg = "$($Dirs.Config)\deluge"
    foreach ($e in 'deluged.exe','deluge-web.exe','deluge-console.exe') { if (-not (Test-Path "$DelugeDir\$e")) { Fail "$DelugeDir\$e missing" } }
    # Services run as LocalSystem: make sure tool dirs are on the MACHINE path
    $mp = [Environment]::GetEnvironmentVariable('Path','Machine')
    foreach ($exe in @($YtDlp, $Ffmpeg, $Fpcalc) | Where-Object { $_ }) {
        $d = Split-Path $exe
        if (($mp -split ';') -notcontains $d) { $mp = "$mp;$d" }
    }
    [Environment]::SetEnvironmentVariable('Path', $mp, 'Machine'); Update-PathEnv
    Write-Ok "tools: nssm=$Nssm python=$Python"

    # ---------------------------------------------------------- 3. app downloads
    Write-Step 'Downloading Lidarr / Prowlarr / Navidrome / slskd'
    $LidarrDir = "$($Dirs.Apps)\lidarr"; $ProwlarrDir = "$($Dirs.Apps)\prowlarr"
    $NaviDir   = "$($Dirs.Apps)\navidrome"; $SlskdDir = "$($Dirs.Apps)\slskd"
    $doSlskd   = [bool]($Cfg.SoulseekUsername -and $Cfg.SoulseekPassword)

    $LidarrBranch = $Cfg.LidarrBranch
    if (-not (Test-Path "$LidarrDir\Lidarr.Console.exe")) {
        $l = Get-ServarrUrl 'lidarr' $LidarrBranch
        if (-not $l) {
            Write-Warn2 "Lidarr '$LidarrBranch' build unavailable (artifact expired); using '$($Cfg.LidarrFallbackBranch)'"
            $LidarrBranch = $Cfg.LidarrFallbackBranch
            $l = Get-ServarrUrl 'lidarr' $LidarrBranch
            if (-not $l) { Fail "No downloadable Lidarr build on '$LidarrBranch' either" }
        }
        Save-Zip $l.Url $LidarrDir "Lidarr $($l.Version) ($LidarrBranch)"
        Set-Content "$LidarrDir\larpify-branch.txt" $LidarrBranch
    } else {
        # keep whatever branch is already configured
        $marker = "$LidarrDir\larpify-branch.txt"
        if (Test-Path $marker) { $LidarrBranch = (Get-Content $marker -Raw).Trim() }
        elseif (-not (Get-ServarrUrl 'lidarr' $LidarrBranch)) { $LidarrBranch = $Cfg.LidarrFallbackBranch }
        Set-Content $marker $LidarrBranch
        Write-Ok "Lidarr already present ($LidarrBranch)"
    }
    if (-not (Test-Path "$ProwlarrDir\Prowlarr.Console.exe")) {
        $pw = Get-ServarrUrl 'prowlarr' 'master'; if (-not $pw) { Fail 'Prowlarr master build unavailable' }
        Save-Zip $pw.Url $ProwlarrDir "Prowlarr $($pw.Version)"
    } else { Write-Ok 'Prowlarr already present' }
    if (-not (Test-Path "$NaviDir\navidrome.exe")) {
        $n = Get-GitHubAsset 'navidrome/navidrome' '^navidrome_[\d.]+_windows_amd64\.zip$'
        Save-Zip $n.Url $NaviDir "Navidrome $($n.Version)"
    } else { Write-Ok 'Navidrome already present' }
    if ($doSlskd) {
        if (-not (Test-Path "$SlskdDir\slskd.exe")) {
            $s = Get-GitHubAsset 'slskd/slskd' '^slskd-[\d.]+-win-x64\.zip$'
            Save-Zip $s.Url $SlskdDir "slskd $($s.Version)"
        } else { Write-Ok 'slskd already present' }
    } else { Write-Warn2 'No Soulseek credentials in config.psd1: skipping slskd' }

    # ---------------------------------------------------------- 4. pre-seed configs
    Write-Step 'Writing app configs'
    Write-ServarrConfig "$($Dirs.Config)\lidarr"   $P.Lidarr   $Secrets.LidarrApiKey   $LidarrBranch 'Lidarr'
    Write-ServarrConfig "$($Dirs.Config)\prowlarr" $P.Prowlarr $Secrets.ProwlarrApiKey 'master'      'Prowlarr'
    New-Item -ItemType Directory -Force "$($Dirs.Config)\navidrome","$($Dirs.Config)\deluge" | Out-Null
    $navToml = @"
MusicFolder = '$($Dirs.Music)'
DataFolder = '$($Dirs.Config)\navidrome'
Address = '0.0.0.0'
Port = $($P.Navidrome)
ScanSchedule = '@every 1h'
LogLevel = 'info'
EnableInsightsCollector = false
LastFM.Enabled = true
ListenBrainz.Enabled = true
"@
    Set-Content "$($Dirs.Config)\navidrome\navidrome.toml" $navToml -Encoding ASCII
    if ($doSlskd) {
        New-Item -ItemType Directory -Force "$($Dirs.Config)\slskd" | Out-Null
        $q = { param($v) "'" + ($v -replace "'", "''") + "'" }
        $yml = @"
directories:
  incomplete: $(& $q $Dirs.SlskdInc)
  downloads: $(& $q $Dirs.SlskdDone)
web:
  port: $($P.Slskd)
  authentication:
    username: slskd
    password: $(& $q $Secrets.SlskdWebPassword)
    api_keys:
      lidarr:
        key: $(& $q $Secrets.SlskdApiKey)
        role: readwrite
        cidr: 127.0.0.1/32,::1/128
soulseek:
  username: $(& $q $Cfg.SoulseekUsername)
  password: $(& $q $Cfg.SoulseekPassword)
  listen_port: $($P.SlskdListen)
"@
        Set-Content "$($Dirs.Config)\slskd\slskd.yml" $yml -Encoding UTF8
    }
    Write-Ok 'configs written'

    # ---------------------------------------------------------- 5. services
    Write-Step 'Registering services'
    if (Test-Done 'services') {
        # Make sure everything registered earlier is up before wiring
        Get-Service 'larpify-*' | Where-Object { $_.Status -ne 'Running' -and $_.Name -ne 'larpify-gateway' } | ForEach-Object { & $Nssm start $_.Name | Out-Null }
        foreach ($u in "http://127.0.0.1:$($P.Lidarr)/ping","http://127.0.0.1:$($P.Prowlarr)/ping","http://127.0.0.1:$($P.Navidrome)/ping","http://127.0.0.1:$($P.DelugeWeb)/") {
            if (-not (Wait-Http $u 180)) { Fail "$u not responding; check $($Dirs.Logs)" }
        }
    } else {
        Set-NssmService 'larpify-deluged'   "$DelugeDir\deluged.exe"    "-c `"$DelugeCfg`" -p $($P.DelugeDaemon)" $DelugeDir
        Start-AndCheck  'larpify-deluged'   { Wait-Port $P.DelugeDaemon 60 } "daemon :$($P.DelugeDaemon)"
        Set-NssmService 'larpify-deluge-web' "$DelugeDir\deluge-web.exe" "-c `"$DelugeCfg`" -p $($P.DelugeWeb)" $DelugeDir
        Start-AndCheck  'larpify-deluge-web' { Wait-Http "http://127.0.0.1:$($P.DelugeWeb)/" 60 } "web :$($P.DelugeWeb)"

        Set-NssmService 'larpify-lidarr'   "$LidarrDir\Lidarr.Console.exe"     "-nobrowser -data=`"$($Dirs.Config)\lidarr`""   $LidarrDir
        Start-AndCheck  'larpify-lidarr'   { Wait-Http "http://127.0.0.1:$($P.Lidarr)/ping" 180 } '/ping'
        Set-NssmService 'larpify-prowlarr' "$ProwlarrDir\Prowlarr.Console.exe" "-nobrowser -data=`"$($Dirs.Config)\prowlarr`"" $ProwlarrDir
        Start-AndCheck  'larpify-prowlarr' { Wait-Http "http://127.0.0.1:$($P.Prowlarr)/ping" 180 } '/ping'
        Set-NssmService 'larpify-navidrome' "$NaviDir\navidrome.exe" "--configfile `"$($Dirs.Config)\navidrome\navidrome.toml`"" $NaviDir
        Start-AndCheck  'larpify-navidrome' { Wait-Http "http://127.0.0.1:$($P.Navidrome)/ping" 120 } '/ping'
        if ($doSlskd) {
            Set-NssmService 'larpify-slskd' "$SlskdDir\slskd.exe" '' $SlskdDir @{ SLSKD_APP_DIR = "$($Dirs.Config)\slskd" }
            Start-AndCheck  'larpify-slskd' { Wait-Http "http://127.0.0.1:$($P.Slskd)/" 120 } "web :$($P.Slskd)"
        }
        Set-Done 'services'
    }

    # ---------------------------------------------------------- 6. wiring
    Write-Step 'Deluge: password, download location, Label plugin'
    if (-not (Test-Done 'deluge') -or $OldPw.ContainsKey('DelugeWebPassword')) {
    # Deluge stores config as two concatenated JSON objects: {header}{settings}.
    # Edit core.conf / web.conf directly with the services stopped, so the result does not depend on deluge-console auth.
    function Edit-DelugeConf([string]$file, [scriptblock]$mutate) {
        if (-not (Test-Path $file)) { Fail "$file does not exist (Deluge never started?)" }
        $raw = Get-Content $file -Raw
        $cut = $raw.IndexOf('}') + 1
        $header = $raw.Substring(0, $cut); $conf = $raw.Substring($cut) | ConvertFrom-Json
        & $mutate $conf
        Set-Content $file ($header + "`n" + ($conf | ConvertTo-Json -Depth 10)) -Encoding ASCII
    }
    function Set-Prop($o, $n, $v) { $o | Add-Member -NotePropertyName $n -NotePropertyValue $v -Force }

    Stop-ServiceHard 'larpify-deluge-web'
    Stop-ServiceHard 'larpify-deluged'
    Edit-DelugeConf "$DelugeCfg\core.conf" {
        param($c)
        Set-Prop $c 'download_location' $Dirs.Torrents
        $plugins = @($c.enabled_plugins) | Where-Object { $_ }
        if ($plugins -notcontains 'Label') { $plugins += 'Label' }
        Set-Prop $c 'enabled_plugins' @($plugins)
    }
    # deluge-web only writes web.conf when it saves; Deluge's Config merges missing keys with defaults.
    if (-not (Test-Path "$DelugeCfg\web.conf")) {
        Set-Content "$DelugeCfg\web.conf" ('{"file": 2, "format": 1}' + "`n" + '{"port": ' + $P.DelugeWeb + '}') -Encoding ASCII
    }
    # web.conf password: pwd_sha1 = sha1(salt + password)  (deluge/ui/web/auth.py)
    Edit-DelugeConf "$DelugeCfg\web.conf" {
        param($c)
        $salt = New-Secret 40
        $sha = [Security.Cryptography.SHA1]::Create()
        $hash = ($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($salt + $Secrets.DelugeWebPassword)) | ForEach-Object { $_.ToString('x2') }) -join ''
        Set-Prop $c 'pwd_salt' $salt
        Set-Prop $c 'pwd_sha1' $hash
    }
    # hostlist.conf (deluge/ui/hostlist.py): [[id, host, port, user, password]]; default points at 58846.
    $hl = "$DelugeCfg\hostlist.conf"
    if (Test-Path $hl) {
        $script:DelugeHostId = $null
        Edit-DelugeConf $hl {
            param($c)   # edit the entries in place so ConvertTo-Json keeps the nested arrays
            foreach ($h in $c.hosts) { if ($h[1] -in '127.0.0.1','localhost') { $h[2] = [int]$P.DelugeDaemon; if (-not $script:DelugeHostId) { $script:DelugeHostId = $h[0] } } }
        }
        if ($script:DelugeHostId) { Edit-DelugeConf "$DelugeCfg\web.conf" { param($c) Set-Prop $c 'default_daemon' $script:DelugeHostId } }
    } else { Write-Warn2 "hostlist.conf not found; connect the Web UI to 127.0.0.1:$($P.DelugeDaemon) once by hand" }
    Start-AndCheck 'larpify-deluged'    { Wait-Port $P.DelugeDaemon 60 } "daemon :$($P.DelugeDaemon)"
    Start-AndCheck 'larpify-deluge-web' { Wait-Http "http://127.0.0.1:$($P.DelugeWeb)/" 60 } "web :$($P.DelugeWeb)"

    # Verify the new password through deluge-web's JSON-RPC
    $web = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    $b = @{ method = 'auth.login'; params = @($Secrets.DelugeWebPassword); id = 1 } | ConvertTo-Json -Compress
    $ok = (Invoke-RestMethod -Uri "http://127.0.0.1:$($P.DelugeWeb)/json" -Method Post -Body $b -ContentType 'application/json' -WebSession $web).result
    if (-not $ok) { Fail 'Deluge web still rejects the password after rewriting web.conf' }
    Write-Ok "Deluge: password set, download dir $($Dirs.Torrents), Label plugin enabled"
    Set-Done 'deluge'
    }

    $L = "http://127.0.0.1:$($P.Lidarr)"; $LK = $Secrets.LidarrApiKey
    if ($Cfg.InstallTubifarry -and -not (Test-Done 'tubifarry')) {
        Write-Step 'Lidarr: installing Tubifarry plugin'
        $cmd = Invoke-Arr $L $LK POST '/api/v1/command' @{ name = 'InstallPlugin'; githubUrl = $Cfg.TubifarryRepo }
        try {
            Wait-ArrCommand $L $LK $cmd.id 300 | Out-Null
            Stop-ServiceHard 'larpify-lidarr'; & $Nssm start 'larpify-lidarr' | Out-Null
            if (-not (Wait-Http "$L/ping" 180)) { Fail 'Lidarr did not come back after plugin install' }
            Write-Ok 'Tubifarry installed; Lidarr restarted'
            Set-Done 'tubifarry'
        } catch {
            Write-Warn2 "Automatic plugin install failed: $($_.Exception.Message)"
            $Manual.Add("Lidarr > System > Plugins: paste $($Cfg.TubifarryRepo) and click Install, then restart service larpify-lidarr.")
        }
    }

    Write-Step 'Lidarr: root folder'
    $existingRoots = Invoke-Arr $L $LK GET '/api/v1/rootfolder'
    if (-not ($existingRoots | Where-Object { $_.path.TrimEnd('\') -eq $Dirs.Music })) {
        $qp = Invoke-Arr $L $LK GET '/api/v1/qualityprofile' | Select-Object -First 1
        $mp = Invoke-Arr $L $LK GET '/api/v1/metadataprofile' | Where-Object { $_.name -ne 'None' } | Select-Object -First 1
        if (-not $qp -or -not $mp) { Fail 'Lidarr has no quality/metadata profile to use as default' }
        Invoke-Arr $L $LK POST '/api/v1/rootfolder' @{
            name = 'Music'; path = $Dirs.Music
            defaultQualityProfileId = $qp.id; defaultMetadataProfileId = $mp.id
            defaultMonitorOption = 'all'; defaultNewItemMonitorOption = 'all'; defaultTags = @()
        } | Out-Null
        Write-Ok "root folder $($Dirs.Music) (quality '$($qp.name)', metadata '$($mp.name)')"
    } else { Write-Ok 'root folder already present' }

    Write-Step 'Lidarr: download clients'
    $clients = Invoke-Arr $L $LK GET '/api/v1/downloadclient'
    if (-not ($clients | Where-Object { $_.name -eq 'Deluge' })) {
        $d = Get-SchemaItem $L $LK '/api/v1/downloadclient' '^Deluge$'
        if (-not $d) { Fail 'Deluge implementation not in Lidarr download client schema' }
        $d.name = 'Deluge'; $d.enable = $true
        Set-Fields $d @{ host = '127.0.0.1'; port = $P.DelugeWeb; password = $Secrets.DelugeWebPassword; musicCategory = 'music' }
        Invoke-Arr $L $LK POST '/api/v1/downloadclient' $d | Out-Null
        Write-Ok 'Deluge added (category: music)'
    } elseif ($OldPw.ContainsKey('DelugeWebPassword')) {
        $d = $clients | Where-Object { $_.name -eq 'Deluge' } | Select-Object -First 1
        Set-Fields $d @{ password = $Secrets.DelugeWebPassword }
        Invoke-Arr $L $LK PUT "/api/v1/downloadclient/$($d.id)" $d | Out-Null
        Write-Ok 'Deluge present; password updated in Lidarr'
    } else { Write-Ok 'Deluge already present' }
    Complete-PwChange 'DelugeWebPassword'

    if ($doSlskd -and -not ($clients | Where-Object { $_.name -eq 'Slskd' })) {
        $s = Get-SchemaItem $L $LK '/api/v1/downloadclient' 'slskd'
        if (-not $s) {
            $Manual.Add('slskd download client: available only after Tubifarry is installed. Add it in Lidarr > Settings > Download Clients > Slskd (URL http://localhost:' + $P.Slskd + ', API key = SlskdApiKey in secrets.json).')
        } else {
            $s.name = 'Slskd'; $s.enable = $true
            # Field names come from Tubifarry; verify they exist before setting
            $names = $s.fields.name
            $v = @{}
            foreach ($n in $names) {
                if ($n -match '^(baseUrl|url|host)$') { $v[$n] = "http://localhost:$($P.Slskd)" }
                if ($n -match '^apiKey$')            { $v[$n] = $Secrets.SlskdApiKey }
            }
            if ($v.Count -lt 2) { $Manual.Add("Slskd client: schema fields were $($names -join ', '); fill URL/API key manually.") }
            else { Set-Fields $s $v; Invoke-Arr $L $LK POST '/api/v1/downloadclient' $s | Out-Null; Write-Ok 'Slskd added' }
        }
    }
    if (-not ($clients | Where-Object { $_.implementation -match 'YouTube' })) {
        $Manual.Add('Tubifarry YouTube downloader: Lidarr > Settings > Download Clients > YouTube. Needs cookies/trusted-session per the Tubifarry README; cannot be auto-filled.')
    }

    Write-Step 'Prowlarr: add Lidarr application'
    $PR = "http://127.0.0.1:$($P.Prowlarr)"; $PK = $Secrets.ProwlarrApiKey
    if (-not ((Invoke-Arr $PR $PK GET '/api/v1/applications') | Where-Object { $_.name -eq 'Lidarr' })) {
        $a = Get-SchemaItem $PR $PK '/api/v1/applications' '^Lidarr$'
        if (-not $a) { Fail 'Lidarr not in Prowlarr application schema' }
        # Prowlarr's schema item may omit name/syncLevel, so add them rather than assign
        $a | Add-Member -NotePropertyName name -NotePropertyValue 'Lidarr' -Force
        $a | Add-Member -NotePropertyName syncLevel -NotePropertyValue 'fullSync' -Force
        Set-Fields $a @{ prowlarrUrl = "http://localhost:$($P.Prowlarr)"; baseUrl = "http://localhost:$($P.Lidarr)"; apiKey = $LK }
        Invoke-Arr $PR $PK POST '/api/v1/applications' $a | Out-Null
        Write-Ok 'Lidarr linked (full sync)'
    } else { Write-Ok 'Lidarr already linked' }

    Write-Step 'Navidrome: admin account'
    $N = "http://127.0.0.1:$($P.Navidrome)"
    $cred = @{ username = $Cfg.NavidromeAdminUser; password = $Secrets.NavidromeAdminPassword } | ConvertTo-Json
    $loggedIn = $false
    try { Invoke-RestMethod -Uri "$N/auth/login" -Method Post -Body $cred -ContentType 'application/json' | Out-Null; $loggedIn = $true } catch {}
    if (-not $loggedIn -and $OldPw.ContainsKey('NavidromeAdminPassword')) {
        # UNVERIFIED: Navidrome native API (POST /auth/login -> {id, token}; PUT /api/user/{id} with
        # currentPassword + password, header x-nd-authorization: Bearer <token>), as used by its web UI.
        $oldCred = @{ username = $Cfg.NavidromeAdminUser; password = $OldPw['NavidromeAdminPassword'] } | ConvertTo-Json
        try { $login = Invoke-RestMethod -Uri "$N/auth/login" -Method Post -Body $oldCred -ContentType 'application/json' } catch { $login = $null }
        if ($login) {
            $hdr = @{ 'x-nd-authorization' = "Bearer $($login.token)" }
            try {
                $u = Invoke-RestMethod -Uri "$N/api/user/$($login.id)" -Headers $hdr
                $u | Add-Member -NotePropertyName currentPassword -NotePropertyValue $OldPw['NavidromeAdminPassword'] -Force
                $u | Add-Member -NotePropertyName password -NotePropertyValue $Secrets.NavidromeAdminPassword -Force
                Invoke-RestMethod -Uri "$N/api/user/$($login.id)" -Method Put -Headers $hdr -Body ($u | ConvertTo-Json) -ContentType 'application/json' | Out-Null
                Invoke-RestMethod -Uri "$N/auth/login" -Method Post -Body $cred -ContentType 'application/json' | Out-Null
                $loggedIn = $true; Write-Ok 'admin password changed'
            } catch { Fail "Navidrome password change failed: $($_.Exception.Message). Change it in the web UI at $N (old password is in secrets.json under PendingOld)." }
        }
    }
    if (-not $loggedIn) {
        try { Invoke-RestMethod -Uri "$N/auth/createAdmin" -Method Post -Body $cred -ContentType 'application/json' | Out-Null; Write-Ok 'admin created' }
        catch { Fail "Navidrome admin creation failed (an admin with another password may already exist): $($_.Exception.Message)" }
    } else { Write-Ok 'admin already exists' }
    Complete-PwChange 'NavidromeAdminPassword'

    # ---------------------------------------------------------- 7. power / firewall / defender
    Write-Step 'Power, firewall, Defender'
    powercfg /change standby-timeout-ac 0; powercfg /change hibernate-timeout-ac 0
    powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
    powercfg /setdcvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
    powercfg /setactive SCHEME_CURRENT
    powercfg /hibernate off
    Write-Ok 'sleep/hibernate off, lid = do nothing'
    $fwPorts = @($P.Lidarr, $P.Prowlarr, $P.Navidrome, $P.DelugeWeb, $P.Gateway)
    if ($doSlskd) { $fwPorts += $P.Slskd }
    Get-NetFirewallRule -Group 'Larpify' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule -DisplayName 'Larpify LAN apps' -Group 'Larpify' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $fwPorts -Profile Private -RemoteAddress LocalSubnet | Out-Null
    if ($doSlskd) { New-NetFirewallRule -DisplayName 'Larpify slskd peer' -Group 'Larpify' -Direction Inbound -Action Allow -Protocol TCP -LocalPort $P.SlskdListen -Profile Private | Out-Null }
    $prof = (Get-NetConnectionProfile | Where-Object { $_.IPv4Connectivity -ne 'NoTraffic' } | Select-Object -First 1).NetworkCategory
    if ($prof -ne 'Private') { $Manual.Add("Network profile is '$prof': the firewall rules apply to Private only. Settings > Network > Ethernet > set to Private.") }
    Write-Ok "firewall: TCP $($fwPorts -join ',') on Private/LocalSubnet"
    try { Add-MpPreference -ExclusionPath $Dirs.Data; Write-Ok "Defender exclusion: $($Dirs.Data)" }
    catch { Write-Warn2 "Defender exclusion failed: $($_.Exception.Message)" }

    # ---------------------------------------------------------- 9. Gateway (Phase 2)
    Write-Step 'Gateway'
    $GwHook = Join-Path $ScriptDir '..\gateway\install-service.ps1'
    if (Test-Path $GwHook) {
        & $GwHook -Root $Root -Python $Python -Nssm $Nssm -Port $P.Gateway
        if (-not (Wait-Http "http://127.0.0.1:$($P.Gateway)/health" 60)) { Fail 'Gateway health check failed' }
        Write-Ok 'Gateway running'
    } else {
        Write-Warn2 'gateway\ not built yet (Phase 2): skipped'
        $Manual.Add('Gateway not installed yet: re-run install.cmd after Phase 2 is delivered.')
    }

    # ---------------------------------------------------------- 8. daily update task
    Write-Step 'Scheduled task: daily updates'
    $upd = "$($Dirs.Apps)\daily-update.ps1"
    @"
`$ErrorActionPreference = 'Continue'
Start-Transcript -Path '$($Dirs.Logs)\daily-update.log' -Append | Out-Null
& '$YtDlp' -U
`$venvPy = '$($Dirs.Apps)\gateway\venv\Scripts\python.exe'
if (Test-Path `$venvPy) {
  # Only the fast-moving YouTube libraries float; everything else stays pinned in requirements.txt
  & `$venvPy -m pip install -U yt-dlp ytmusicapi
  Restart-Service larpify-gateway -ErrorAction SilentlyContinue
}
Stop-Transcript | Out-Null
"@ | Set-Content $upd -Encoding UTF8
    $act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$upd`""
    $trg = New-ScheduledTaskTrigger -Daily -At $Cfg.DailyUpdateTime
    Register-ScheduledTask -TaskName 'Larpify daily update' -Action $act -Trigger $trg -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
    Write-Ok "daily at $($Cfg.DailyUpdateTime)"

    # ---------------------------------------------------------- 10. summary
    Write-Step 'SUMMARY'
    Get-Service 'larpify-*' | Format-Table Name, Status, StartType -AutoSize | Out-Host
    $urls = [ordered]@{
        Lidarr = "http://${LanIP}:$($P.Lidarr)"; Prowlarr = "http://${LanIP}:$($P.Prowlarr)"
        Navidrome = "http://${LanIP}:$($P.Navidrome)"; Deluge = "http://${LanIP}:$($P.DelugeWeb)"
        Gateway = "http://${LanIP}:$($P.Gateway)"
    }
    if ($doSlskd) { $urls.slskd = "http://${LanIP}:$($P.Slskd)" }
    $urls.GetEnumerator() | ForEach-Object { '{0,-10} {1}' -f $_.Key, $_.Value } | Out-Host
    Write-Host ''
    Write-Host "Navidrome login : $($Cfg.NavidromeAdminUser) / $($Secrets.NavidromeAdminPassword)"
    Write-Host "Deluge web pw   : $($Secrets.DelugeWebPassword)"
    if ($doSlskd) { Write-Host "slskd web login : slskd / $($Secrets.SlskdWebPassword)" }
    Write-Host "All secrets     : $($Dirs.Config)\secrets.json"
    Write-Host 'Lidarr/Prowlarr : no login needed from the LAN (auth disabled for local addresses)'
    $Manual.Add('Prowlarr: add your indexers (they sync to Lidarr automatically).')
    $Manual.Add('Navidrome: in the web UI, Personal > link Last.fm and ListenBrainz for scrobbling.')
    Write-Host ''; Write-Host 'Manual steps left:' -ForegroundColor Yellow
    $i = 1; foreach ($m in $Manual) { Write-Host "  $i. $m"; $i++ }
    Write-Host ''; Write-Host 'Install finished.' -ForegroundColor Green
}
catch {
    Write-Host ''
    Write-Host $_.Exception.Message -ForegroundColor Red
    Write-Host "Full log: $($Dirs.Logs)\install.log" -ForegroundColor Red
    Stop-Transcript | Out-Null
    exit 1
}
Stop-Transcript | Out-Null
