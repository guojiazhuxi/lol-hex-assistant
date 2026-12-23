# Build the standalone Windows one-file portable executable.
# Usage (from project root): powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "Missing .venv. Create it with Python 3.12 and install requirements-build.txt first."
}
$dist = Join-Path $root "dist"
$work = Join-Path $root "build\pyinstaller-work"
$spec = Join-Path $root "packaging\HexAssistant.spec"
& $python -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller build tool..."
    & $python -m pip install -r (Join-Path $root "requirements-build.txt") --disable-pip-version-check
    if ($LASTEXITCODE -ne 0) { throw "Failed to install build requirements." }
}
& $python -m PyInstaller --noconfirm --clean --distpath $dist --workpath $work $spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
$exe = Join-Path $dist "HexAssistant.exe"
if (-not (Test-Path -LiteralPath $exe)) { throw "Build completed without the expected executable." }
$f = Get-Item -LiteralPath $exe
$hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash.ToLower()
Write-Host ("Built {0} ({1:N1} MB)" -f $exe, ($f.Length / 1MB))
Write-Host "SHA256 $hash"
