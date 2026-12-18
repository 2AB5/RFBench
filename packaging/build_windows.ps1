# Build the Windows release of RF Bench.
#
#   1. Install 64-bit Python 3.11 or 3.12 from python.org.
#   2. Copy the Signal Hound x64 DLLs into ..\sdk (see sdk\README.md).
#   3. From the repository root:  powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
#
# Output: dist\RFBench\RFBench.exe (+ dist\RFBench-<version>-win64.zip)

param(
    [string]$Python = "py -3.12",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "== Creating build environment (.venv-build)"
if (-not (Test-Path ".venv-build")) {
    Invoke-Expression "$Python -m venv .venv-build"
}
$Py = Join-Path $Root ".venv-build\Scripts\python.exe"
& $Py -m pip install --upgrade pip
& $Py -m pip install -r packaging\requirements-build.txt
& $Py -m pip install -e . --no-deps

$bits = & $Py -c "import struct; print(struct.calcsize('P') * 8)"
if ($bits -ne "64") { throw "64-bit Python is required (the Signal Hound DLLs are x64)." }

$dlls = Get-ChildItem sdk\*.dll -ErrorAction SilentlyContinue
if (-not $dlls) {
    Write-Warning "No DLLs in sdk\ - the build will only work with simulated instruments until you copy them next to RFBench.exe (sdk folder)."
} else {
    Write-Host "== Bundling SDK DLLs: $($dlls.Name -join ', ')"
}

if (-not $SkipTests) {
    Write-Host "== Running tests"
    & $Py -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
}

Write-Host "== PyInstaller"
& $Py -m PyInstaller packaging\rfbench.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host "== Self-testing RFBench.exe"
$report = Join-Path $env:TEMP "rfbench-selftest.json"
$p = Start-Process -FilePath "dist\RFBench\RFBench.exe" -ArgumentList "--self-test", "`"$report`"" -PassThru
if (-not $p.WaitForExit(180000)) { $p.Kill(); throw "EXE self-test did not exit" }
if ($p.ExitCode -ne 0) { Get-Content $report; throw "EXE self-test failed" }

New-Item -ItemType Directory -Force dist\RFBench\sdk | Out-Null
Copy-Item sdk\README.md dist\RFBench\sdk\README.md
Copy-Item packaging\README-WINDOWS.txt dist\RFBench\README.txt

$version = & $Py -c "import rfbench; print(rfbench.__version__)"
$zip = "dist\RFBench-$version-win64.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path dist\RFBench\* -DestinationPath $zip
Write-Host "== Done: dist\RFBench\RFBench.exe and $zip"
