# Build Methyl Wallet: tests -> PyInstaller app folder -> self-test -> zip -> installer.
#   powershell -ExecutionPolicy Bypass -File build.ps1
# Needs: Python 3.13 (py launcher). Installer step needs Inno Setup 6 (iscc.exe) - skipped if missing.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$version = (Select-String -Path "methyl_wallet\__init__.py" -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
Write-Host "== Methyl Wallet $version"

if (-not (Test-Path ".venv")) { py -3.13 -m venv .venv }
& .venv\Scripts\python -m pip install -q -r requirements-dev.txt

Write-Host "== tests"
foreach ($t in "derive", "vault", "store", "validate", "restore", "misc", "utxo", "engine") {
    & .venv\Scripts\python "tests\test_$t.py"
    if ($LASTEXITCODE -ne 0) { throw "tests\test_$t.py failed" }
}

Write-Host "== PyInstaller"
& .venv\Scripts\pyinstaller methyl-wallet.spec --noconfirm --log-level WARN
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

Write-Host "== self-test of the built exe"
$st = Join-Path $env:TEMP "methyl_selftest.txt"
Remove-Item $st -ErrorAction SilentlyContinue
Start-Process -FilePath "dist\Methyl Wallet\Methyl Wallet.exe" -ArgumentList "--selftest", $st -Wait
$out = Get-Content $st -Raw
Write-Host $out
if (-not $out.TrimEnd().EndsWith("OK")) { throw "self-test of the exe failed" }

Write-Host "== portable zip"
New-Item -ItemType Directory -Force release | Out-Null
$zip = "release\MethylWallet-$version-portable-win64.zip"
Remove-Item $zip -ErrorAction SilentlyContinue
Compress-Archive -Path "dist\Methyl Wallet" -DestinationPath $zip

Write-Host "== installer"
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc "/DAppVersion=$version" "installer\methyl-wallet.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed" }
    Copy-Item "installer\Output\MethylWallet-Setup-$version.exe" release\
} else {
    Write-Warning "Inno Setup 6 not found - skipped the installer (the portable zip was built)."
}

Write-Host "== SHA-256"
Get-ChildItem release | ForEach-Object {
    $h = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower()
    "$h  $($_.Name)"
} | Tee-Object -FilePath "release\SHA256SUMS.txt"
