@{
    # ---- Paths (single NTFS volume so Lidarr imports are hardlinks) ----
    Root            = 'D:\media'

    # ---- Network ----
    # Leave empty to auto-detect the IPv4 of the adapter that has a default gateway.
    ServerIP        = ''
    Ports = @{
        Lidarr      = 8686
        Prowlarr    = 9697   # 9696 is used by the separate C:\ProgramData\Prowlarr install
        Navidrome   = 4533
        DelugeWeb   = 8113   # 8112/58846 are used by the separate D:\Deluge (MediaStack) install
        DelugeDaemon= 58847
        Slskd       = 5030
        SlskdListen = 50300
        Gateway     = 4600
    }

    # ---- Lidarr ----
    # 'plugins' is the branch Tubifarry targets. Its Servarr artifact can expire (404);
    # the installer then falls back to LidarrFallbackBranch, which also has plugin support (verified 2026-12-04).
    LidarrBranch         = 'plugins'
    LidarrFallbackBranch = 'develop'
    InstallTubifarry     = $false
    TubifarryRepo        = 'https://github.com/TypNull/Tubifarry'

    # ---- Navidrome ----
    NavidromeAdminUser   = 'admin'

    # ---- Passwords ----
    # Leave empty to keep the random password in secrets.json. Set one and re-run install.cmd to change it.
    # Note: this file is readable by any user on the laptop, unlike secrets.json.
    DelugeWebPassword      = ''
    NavidromeAdminPassword = ''

    # ---- Soulseek (optional: leave empty to skip slskd entirely) ----
    SoulseekUsername     = ''
    SoulseekPassword     = ''

    # ---- Maintenance ----
    DailyUpdateTime      = '04:00'
    ServiceLogRotateBytes= 10485760     # 10 MB
}
