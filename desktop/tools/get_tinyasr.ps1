# TinyASR (Apache-2.0) native library for «Голос в чат» (speech recognition on CPU).
#
# Builds tinyasr.dll (C API: tinyasr_* + tinylid_*, API v10, zero external Rust crates) from a
# pinned upstream commit of https://github.com/dkaraush/tinyasr and places it in desktop\libs,
# where app/tinyasr.py loads it from and PyInstaller bundles it alongside FriBiDi.
#
#   powershell -ExecutionPolicy Bypass -File tools\get_tinyasr.ps1
param(
    [string]$Commit = "c2e03f26442ab2e4b9e14c3919a85eede2f86d84"
)
$ErrorActionPreference = "Stop"

$cargo = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $cargo) {
    Write-Host "cargo (Rust toolchain) not found - TinyASR DLL skipped (Whisper fallback will be used)"
    exit 1
}

$rustcVer = (& rustc --version).Trim()
Write-Host "Using $rustcVer"
# Cargo.toml uses edition = "2024" (requires Rust >= 1.85)
if ($rustcVer -match 'rustc (\d+)\.(\d+)\.') {
    $maj = [int]$Matches[1]; $min = [int]$Matches[2]
    if ($maj -lt 1 -or ($maj -eq 1 -and $min -lt 85)) {
        $rustup = Get-Command rustup -ErrorAction SilentlyContinue
        if ($rustup) {
            Write-Host "Updating Rust toolchain for edition 2024..."
            & rustup update stable
            if ($LASTEXITCODE -ne 0) { throw "rustup update failed with code $LASTEXITCODE" }
        } else {
            throw "TinyASR requires Rust >= 1.85 (edition 2024), found $rustcVer"
        }
    }
}

$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("tinyasr-build-" + [System.Guid]::NewGuid().ToString("N").Substring(0, 8))
$zip = Join-Path $tmp "tinyasr.zip"
New-Item -ItemType Directory -Force $tmp | Out-Null

try {
    $url = "https://github.com/dkaraush/tinyasr/archive/$Commit.zip"
    Write-Host "Downloading $url"
    Invoke-WebRequest -Uri $url -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $tmp -Force

    $srcDir = Join-Path $tmp "tinyasr-$Commit"
    if (-not (Test-Path $srcDir)) {
        $srcDir = (Get-ChildItem $tmp -Directory | Select-Object -First 1).FullName
    }
    $tomlPath = Join-Path $srcDir "Cargo.toml"
    $toml = Get-Content -Raw -Encoding utf8 $tomlPath
    if ($toml -notmatch 'crate-type\s*=\s*\["rlib",\s*"staticlib"\]') {
        throw "Unexpected Cargo.toml crate-type in $tomlPath"
    }
    $toml = $toml -replace 'crate-type\s*=\s*\["rlib",\s*"staticlib"\]', 'crate-type = ["cdylib"]'
    Set-Content -Path $tomlPath -Value $toml -Encoding utf8

    Push-Location $srcDir
    try {
        Write-Host "Building tinyasr.dll (release, c-api)..."
        & cargo build --release --features c-api
        if ($LASTEXITCODE -ne 0) { throw "cargo build failed with code $LASTEXITCODE" }
    } finally {
        Pop-Location
    }

    $dll = Join-Path $srcDir "target\release\tinyasr.dll"
    if (-not (Test-Path $dll)) {
        throw "Expected DLL not found: $dll"
    }
    $libs = Join-Path (Split-Path $PSScriptRoot -Parent) "libs"
    New-Item -ItemType Directory -Force $libs | Out-Null
    Copy-Item $dll (Join-Path $libs "tinyasr.dll") -Force

    $lic = Join-Path $srcDir "LICENSE"
    if (Test-Path $lic) {
        Copy-Item $lic (Join-Path $libs "tinyasr-LICENSE.txt") -Force
    }
    @"
tinyasr.dll - TinyASR on-device speech recognition & spoken language ID (tinylid).
License: Apache License 2.0 (see tinyasr-LICENSE.txt).
Source code: https://github.com/dkaraush/tinyasr
Commit: $Commit
Built with: $rustcVer (cargo build --release --features c-api, cdylib)
"@ | Set-Content -Encoding ascii (Join-Path $libs "tinyasr-README.txt")

    Write-Host "TinyASR ($Commit) is in $libs"
    Get-ChildItem $libs -Filter "tinyasr*" | Format-Table Name, Length
} finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
