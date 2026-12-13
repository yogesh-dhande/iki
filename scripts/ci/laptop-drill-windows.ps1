# The laptop drill on a Windows CI runner: iki-personal installs Iki in a WSL 2
# distribution of its own and the drill checks it end to end (scripts/ci/laptop_drill.py
# says what), then removes it. For CI only: it sets WSL's global settings in
# %UserProfile%\.wslconfig, which on a person's computer are theirs alone.
#
#   laptop-drill-windows.ps1 -Inputs DIR -Mode nat|mirrored -Results FILE
#
# DIR holds laptop-drill.yml's laptop-drill-inputs-amd64 artifact and iki-personal.exe.
param(
  [Parameter(Mandatory)] [string] $Inputs,
  [Parameter(Mandatory)] [ValidateSet('nat', 'mirrored')] [string] $Mode,
  [Parameter(Mandatory)] [string] $Results
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
if ($env:CI -ne 'true') { throw 'This drill changes WSL global settings: run it on a CI runner only.' }
$env:WSL_UTF8 = '1'

Write-Output "== WSL, with $Mode networking and Iki's 10 GiB memory floor"
@"
[wsl2]
memory=10GB
processors=4
networkingMode=$Mode
"@ | Set-Content -Encoding ascii (Join-Path $env:USERPROFILE '.wslconfig')
wsl.exe --version
if ($LASTEXITCODE -ne 0) {
  wsl.exe --install --no-distribution
  if ($LASTEXITCODE -ne 0) { throw "wsl --install exited $LASTEXITCODE" }
}
wsl.exe --update
wsl.exe --shutdown
wsl.exe --version
if ($LASTEXITCODE -ne 0) { throw 'WSL is not available on this runner' }

Write-Output '== Python and Chromium for the drill'
$work = if (Test-Path 'D:\') { 'D:\iki-drill' } else { Join-Path $env:RUNNER_TEMP 'iki-drill' }
New-Item -ItemType Directory -Force $work | Out-Null
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $work 'browsers'
uv venv --quiet --python 3.13 --managed-python (Join-Path $work 'venv')
if ($LASTEXITCODE -ne 0) { throw 'uv venv failed' }
$python = Join-Path $work 'venv\Scripts\python.exe'
$requirements = Join-Path $work 'requirements.txt'
& $python -IB (Join-Path $PSScriptRoot 'laptop_drill_requirements.py') (Join-Path $PSScriptRoot '..\..\uv.lock') |
  Set-Content -Encoding ascii $requirements
uv pip install --quiet --python $python --no-deps --require-hashes -r $requirements
if ($LASTEXITCODE -ne 0) { throw 'Installing Playwright failed' }
& $python -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw 'Installing Chromium failed' }

Write-Output "== The drill ($Mode networking)"
& $python -IB (Join-Path $PSScriptRoot 'laptop_drill.py') --inputs $Inputs --work (Join-Path $work 'drill') `
  --results $Results --mode $Mode --disk-gib 56
$code = $LASTEXITCODE
wsl.exe --list --verbose
exit $code
