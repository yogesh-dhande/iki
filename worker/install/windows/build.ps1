param(
    [Parameter(Mandatory = $true)][string] $Version,
    [Parameter(Mandatory = $true)][string] $OutputDirectory
)
$ErrorActionPreference = 'Stop'
if ($Version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.+-]+)?$') {
    throw 'Use the release version.'
}
$ProductVersion = ($Version -split '[-+]')[0]
$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Force $OutputDirectory | Out-Null
$WorkerRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Push-Location $WorkerRoot
try {
    cargo build --release --locked -p iki-collector
    if ($LASTEXITCODE -ne 0) { throw 'The worker build failed.' }
    $WixPath = Join-Path ([System.IO.Path]::GetTempPath()) 'iki-wix-5.0.2'
    if (!(Test-Path (Join-Path $WixPath 'wix.exe'))) {
        dotnet tool install wix --version 5.0.2 --tool-path $WixPath
        if ($LASTEXITCODE -ne 0) { throw 'Installing the pinned WiX tool failed.' }
    }
    $Binary = Join-Path $WorkerRoot 'target\release\iki-collector.exe'
    $Installer = Join-Path $OutputDirectory "iki-instrument-worker-$Version-x64.msi"
    & (Join-Path $WixPath 'wix.exe') build -arch x64 `
        -d "ProductVersion=$ProductVersion" -d "WorkerBinary=$Binary" `
        -o $Installer (Join-Path $PSScriptRoot 'IkiWorker.wxs')
    if ($LASTEXITCODE -ne 0) { throw 'The Windows installer build failed.' }
}
finally {
    Pop-Location
}
