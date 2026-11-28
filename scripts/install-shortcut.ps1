<#
.SYNOPSIS
  Creates Desktop and Start Menu shortcuts named "CryptoSchole" that run the launcher minimized.

.PARAMETER Test
  CI mode: create the shortcut in a temporary folder, verify it, and delete it. Touches nothing else.

.PARAMETER Remove
  Delete the shortcuts instead of creating them.
#>
[CmdletBinding()]
param(
    [switch]$Test,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'

$repo     = Split-Path -Parent $PSScriptRoot
$launcher = Join-Path $repo 'Launch CryptoSchole.bat'
$icon     = Join-Path $repo 'assets\cryptoschole.ico'
$name     = 'CryptoSchole.lnk'

if (-not (Test-Path -LiteralPath $launcher)) {
    Write-Host "  [x] Could not find the launcher at: $launcher"
    exit 1
}

function New-CryptoScholeShortcut {
    param([string]$Path)
    $shell = New-Object -ComObject WScript.Shell
    $link  = $shell.CreateShortcut($Path)
    $link.TargetPath       = $launcher
    $link.WorkingDirectory = $repo
    $link.Description      = 'CryptoSchole - Black-Scholes paper trading (paper mode only)'
    $link.WindowStyle      = 7   # minimized
    if (Test-Path -LiteralPath $icon) { $link.IconLocation = "$icon,0" }
    $link.Save()
    return $shell.CreateShortcut($Path)   # re-read from disk for verification
}

if ($Test) {
    $dir = Join-Path ([IO.Path]::GetTempPath()) ("cryptoschole-shortcut-test-" + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $dir | Out-Null
    try {
        $path = Join-Path $dir $name
        $read = New-CryptoScholeShortcut -Path $path
        if (-not (Test-Path -LiteralPath $path)) { throw 'shortcut file was not created' }
        if ($read.TargetPath -ne $launcher) { throw "target mismatch: $($read.TargetPath)" }
        if ($read.WorkingDirectory -ne $repo) { throw "working directory mismatch: $($read.WorkingDirectory)" }
        if ($read.WindowStyle -ne 7) { throw "window style mismatch: $($read.WindowStyle)" }
        if ((Test-Path -LiteralPath $icon) -and ($read.IconLocation -notlike "$icon*")) { throw "icon mismatch: $($read.IconLocation)" }
        Write-Host "  [ok] Shortcut test passed (target, working directory, icon, minimized)."
        exit 0
    }
    catch {
        Write-Host "  [x] Shortcut test failed: $($_.Exception.Message)"
        exit 1
    }
    finally {
        Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# GetFolderPath follows OneDrive-redirected desktops.
$targets = @(
    (Join-Path ([Environment]::GetFolderPath('Desktop')) $name),
    (Join-Path ([Environment]::GetFolderPath('Programs')) $name)
)

foreach ($path in $targets) {
    try {
        if ($Remove) {
            if (Test-Path -LiteralPath $path) {
                Remove-Item -LiteralPath $path -Force
                Write-Host "  [ok] Removed $path"
            }
        }
        else {
            $parent = Split-Path -Parent $path
            if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
            New-CryptoScholeShortcut -Path $path | Out-Null
            Write-Host "  [ok] Created $path"
        }
    }
    catch {
        Write-Host "  [!] Could not update ${path}: $($_.Exception.Message)"
    }
}
exit 0
