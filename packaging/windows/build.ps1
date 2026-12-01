# Builds a self-contained TauFit folder for Windows (no Python install needed).
#
#   build\app\                 everything the installer copies
#     taufit.py, engines\, web\
#     python\                  official embeddable Python + all libraries
#
# Requirements on the build machine: a normal Python of the SAME minor version
# (3.12) to run pip, and Inno Setup 6 if you also want the installer
# (run with -Installer). GitHub Actions does all of this automatically.
param(
    [string]$PythonVersion = "3.12.10",
    [switch]$Installer
)
$ErrorActionPreference = "Stop"
$Root   = Resolve-Path "$PSScriptRoot\..\.."
$Build  = Join-Path $Root "build"
$App    = Join-Path $Build "app"
$Py     = Join-Path $App "python"
$Short  = ($PythonVersion -split "\.")[0..1] -join ""          # 312

if (Test-Path $App) { Remove-Item $App -Recurse -Force }
New-Item -ItemType Directory -Force -Path $Py | Out-Null

# 1) Official embeddable Python from python.org
$zip = Join-Path $Build "python-$PythonVersion-embed-amd64.zip"
if (-not (Test-Path $zip)) {
    Invoke-WebRequest "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip" -OutFile $zip
}
Expand-Archive $zip -DestinationPath $Py -Force

# 2) Search path: site-packages, the app folder and engines (needed by
#    multiprocessing workers of the Lomb-Scargle analysis).
@(
    "python$Short.zip",
    ".",
    "Lib\site-packages",
    "..",
    "..\engines",
    "import site"
) | Set-Content -Encoding ascii (Join-Path $Py "python$Short._pth")

# 3) Libraries, installed with the build machine's Python of the same version.
$hostPy = (Get-Command python).Source
$hostVersion = & $hostPy -c "import sys; print(f'{sys.version_info[0]}{sys.version_info[1]}')"
if ($hostVersion -ne $Short) { throw "Build Python is $hostVersion, embeddable is $Short. Use the same minor version." }
& $hostPy -m pip install --upgrade pip
& $hostPy -m pip install --no-warn-script-location --target (Join-Path $Py "Lib\site-packages") -r (Join-Path $Root "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

# 4) Application files
Copy-Item (Join-Path $Root "taufit.py") $App
Copy-Item (Join-Path $Root "CTI_ME.md") $App
Copy-Item (Join-Path $Root "requirements.txt") $App
Copy-Item (Join-Path $Root "engines") $App -Recurse
Copy-Item (Join-Path $Root "web") $App -Recurse
Copy-Item (Join-Path $PSScriptRoot "taufit.ico") $App
Copy-Item (Join-Path $PSScriptRoot "TauFit.cmd") $App     # launcher for the portable zip
Get-ChildItem (Join-Path $App "engines"), (Join-Path $App "web") -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
# Předkompilovat vše předem: první spuštění pak nečeká na překlad tisíců souborů
# (a antivirus je kontroluje jen jednou při instalaci).
& (Join-Path $Py "python.exe") -m compileall -q -j 0 $App | Out-Null

# 5) Smoke test of the bundle itself: imports, synthetic orbit fit, server start + quit.
$exe = Join-Path $Py "python.exe"
& $exe -X utf8 -c "import numpy, scipy, astropy, matplotlib, lightkurve, astroquery; print('imports ok', numpy.__version__, lightkurve.__version__)"
if ($LASTEXITCODE -ne 0) { throw "bundle imports failed" }
$demo = Join-Path $Build "demo_fit"
if (Test-Path $demo) { Remove-Item $demo -Recurse -Force }
& $exe -X utf8 (Join-Path $App "engines\run_engine.py") fittovani_orbit_kompaktni.py --demo --root $Build --out $demo --quiet
if ($LASTEXITCODE -ne 0) { throw "synthetic orbit demo failed in the bundle" }
& $exe -X utf8 (Join-Path $Root "tests\check_server.py")
if ($LASTEXITCODE -ne 0) { throw "server smoke test failed in the bundle" }
# Native window (WebView2) from inside the bundle. Non-fatal: if it cannot open,
# TauFit falls back to an Edge app window, so the build still succeeds.
$env:TAUFIT_WINDOW_SELFTEST = "1"
$selftest = & $exe -X utf8 (Join-Path $App "taufit.py") --port 0 --state-dir (Join-Path $Build "okno-test") 2>&1 | Out-String
Remove-Item Env:TAUFIT_WINDOW_SELFTEST
Write-Host ($selftest -split "`n" | Select-String "TAUFIT-SELFTEST|okno|Okno")
if ($selftest -match '"api": true') { Write-Host "Native window: OK" } else { Write-Host "::warning::Native window self-test did not pass; the app will use the Edge window fallback." }
Write-Host "Bundle ready: $App"

if ($Installer) {
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) { throw "Inno Setup 6 not found (https://jrsoftware.org/isinfo.php)" }
    & $iscc (Join-Path $PSScriptRoot "installer.iss")
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
    Write-Host "Installer: $(Join-Path $Build 'TauFit_Setup.exe')"
}
