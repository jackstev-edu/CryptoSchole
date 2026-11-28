<#
.SYNOPSIS
  Installs or updates CryptoSchole on Windows, then starts it. No git needed.

  First install: download "Install-CryptoSchole.bat" from the latest release and double-click it.

  It downloads the newest RELEASE of the app into  %USERPROFILE%\CryptoSchole , keeps your
  settings on updates, and runs "Launch CryptoSchole.bat" (which installs Docker Desktop if
  needed). A release is a fixed, tested version: the files and the app image it downloads
  were built from the same commit. It never installs whatever happens to be on "main".

.PARAMETER Dir       Where to install. Default: %USERPROFILE%\CryptoSchole
.PARAMETER Update    Update the copy this script lives in, then relaunch.
.PARAMETER NoLaunch  Install / update only; do not start the app.
.PARAMETER DryRun    Say what would happen; change nothing (used in CI).
.PARAMETER Ref       A release tag (v0.2.0) or branch to install instead of the newest release.
#>
[CmdletBinding()]
param(
    [string]$Dir,
    [switch]$Update,
    [switch]$NoLaunch,
    [switch]$DryRun,
    [string]$Ref
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'   # Invoke-WebRequest is ~10x faster without the progress bar

$Repo    = 'jackstev-edu/CryptoSchole'
# Files that belong to the user and must survive an update.
$Keep    = @('.env', 'keys', 'data', '.cryptoschole-shortcut-offered')
$KeepIfPresent = @('config')   # edited from the Settings page; new options get defaults automatically

function Say([string]$Text) { Write-Host "  $Text" }

function Get-LatestRelease {
    # github.com/<repo>/releases/latest redirects to .../releases/tag/<tag>. Reading the
    # redirect needs no API token and is not rate-limited like api.github.com.
    try {
        $req = [Net.HttpWebRequest]::Create("https://github.com/$Repo/releases/latest")
        $req.Method = 'HEAD'
        $req.AllowAutoRedirect = $false
        $req.UserAgent = 'cryptoschole-installer'
        $req.Timeout = 15000
        $resp = $req.GetResponse()
        $location = $resp.Headers['Location']
        $resp.Close()
        if ($location -match '/releases/tag/([A-Za-z0-9._-]+)$') { return $Matches[1] }
    }
    catch { }
    return $null
}

try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }

$here = if ($PSScriptRoot) { Split-Path -Parent $PSScriptRoot } else { $null }
$runningFromCopy = $here -and (Test-Path -LiteralPath (Join-Path $here 'docker-compose.yml'))

if (-not $Dir) {
    if ($Update -and $runningFromCopy) { $Dir = $here }
    else { $Dir = Join-Path $env:USERPROFILE 'CryptoSchole' }
}
# Always work with an absolute path: the launcher changes directory while it runs.
if ($Dir -match '^-') { Write-Host "  [x] '$Dir' does not look like a folder."; exit 1 }
$Dir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Dir)

Write-Host ''
Say 'CryptoSchole installer  -  paper trading only, no real money.'
Write-Host ''

$isGit = Test-Path -LiteralPath (Join-Path $Dir '.git')
$exists = Test-Path -LiteralPath (Join-Path $Dir 'docker-compose.yml')
$verb = if ($exists) { 'Updating' } else { 'Installing' }

# Which version? A named one, or the newest release. Never an unreleased branch by default.
$what = 'CryptoSchole'
if (-not $isGit) {
    if (-not $Ref) {
        $Ref = Get-LatestRelease
        if (-not $Ref) {
            Say '[!] Could not find a published release (offline, or none yet). Using the development version.'
            $Ref = 'main'
        }
    }
    if ($Ref -notmatch '^[A-Za-z0-9._/-]+$') { Say "[x] '$Ref' is not a valid version."; exit 1 }
    $what = "CryptoSchole $Ref"
}
$ZipUrl = "https://github.com/$Repo/archive/$Ref.zip"

if ($DryRun) {
    Say "[dry-run] $verb $what in: $Dir"
    if ($isGit) { Say '[dry-run] this folder is a git clone; would run: git pull --ff-only' }
    else { Say "[dry-run] would download $ZipUrl and copy it over the folder, keeping: $($Keep + $KeepIfPresent -join ', ')" }
    if (-not $NoLaunch) { Say '[dry-run] would run "Launch CryptoSchole.bat"' }
    Say '[dry-run] Finished. Nothing was changed.'
    exit 0
}

try {
    if ($isGit) {
        if (Get-Command git -ErrorAction SilentlyContinue) {
            Say "[..] $verb (git pull) in $Dir"
            & git -C $Dir pull --ff-only
            if ($LASTEXITCODE -ne 0) { Say '[!] git pull did not succeed (local changes?). Continuing with the current files.' }
        }
        else { Say '[!] This folder is a git clone but git is not installed; leaving the files as they are.' }
    }
    else {
        Say "[..] $verb $what in $Dir"
        $tmp = Join-Path ([IO.Path]::GetTempPath()) ('cryptoschole-' + [Guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $tmp | Out-Null
        try {
            $zip = Join-Path $tmp 'cryptoschole.zip'
            Say '[..] Downloading (a few MB)'
            Invoke-WebRequest -UseBasicParsing -Uri $ZipUrl -OutFile $zip
            Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
            $src = Get-ChildItem -LiteralPath $tmp -Directory | Select-Object -First 1
            if (-not $src -or -not (Test-Path -LiteralPath (Join-Path $src.FullName 'docker-compose.yml'))) {
                throw 'The download did not contain CryptoSchole.'
            }
            if (-not (Test-Path -LiteralPath $Dir)) { New-Item -ItemType Directory -Path $Dir -Force | Out-Null }
            foreach ($item in Get-ChildItem -LiteralPath $src.FullName -Force) {
                if ($Keep -contains $item.Name) { continue }
                $dest = Join-Path $Dir $item.Name
                if (($KeepIfPresent -contains $item.Name) -and (Test-Path -LiteralPath $dest)) { continue }
                Copy-Item -LiteralPath $item.FullName -Destination $Dir -Recurse -Force
            }
        }
        finally { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }

        # Windows marks downloaded scripts as "from the internet"; clear that for our own files,
        # and make sure batch files have Windows line endings however they were packaged.
        Get-ChildItem -LiteralPath $Dir -Recurse -File -Include *.bat, *.ps1, *.cmd -ErrorAction SilentlyContinue |
            Where-Object { $_.FullName -notmatch '\\node_modules\\' } |
            ForEach-Object {
                Unblock-File -LiteralPath $_.FullName -ErrorAction SilentlyContinue
                if ($_.Extension -in '.bat', '.cmd') {
                    $text = [IO.File]::ReadAllText($_.FullName)
                    $fixed = ($text -replace "`r`n", "`n") -replace "`n", "`r`n"
                    if ($fixed -ne $text) { [IO.File]::WriteAllText($_.FullName, $fixed, (New-Object Text.UTF8Encoding($false))) }
                }
            }
    }
    Say "[ok] CryptoSchole is in $Dir"
}
catch {
    Write-Host ''
    Say "[x] $verb did not finish: $($_.Exception.Message)"
    Say '    Check your internet connection and run the installer again.'
    exit 1
}

if ($NoLaunch) { exit 0 }

$launcher = Join-Path $Dir 'Launch CryptoSchole.bat'
if (-not (Test-Path -LiteralPath $launcher)) {
    Say "[x] The launcher is missing from $Dir."
    exit 1
}
Write-Host ''
& cmd.exe /c "`"$launcher`""
exit $LASTEXITCODE
