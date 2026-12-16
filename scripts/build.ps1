param([string]$Python)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Python) { $Python = Join-Path $root ".venv/Scripts/python.exe" }
$Python = (Resolve-Path -LiteralPath $Python).Path
Push-Location -LiteralPath $root
try {
    foreach ($asset in "models/tessdata/vie.traineddata", "models/tessdata/eng.traineddata",
                       "models/tessdata/osd.traineddata", "models/tessdata/pdf.ttf", "models/engine/tesseract.exe") {
        if (-not (Test-Path -LiteralPath $asset -PathType Leaf)) { throw "Missing build asset: $asset" }
    }
    $buildRoot = Join-Path $root ("build/" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $buildRoot -Force | Out-Null
    $options = @("--onedir", "--windowed", "--noupx", "--name", "DocumentConverterPro", "--paths", $root,
                 "--distpath", "$buildRoot/dist", "--workpath", "$buildRoot/work", "--specpath", $buildRoot,
                 "--collect-all", "pymupdf", "--exclude-module", "tkinter", "main.py")
    & $Python -m PyInstaller @options
    if ($LASTEXITCODE) { throw "PyInstaller failed." }
    $package = Join-Path $buildRoot "dist/DocumentConverterPro"
    foreach ($folder in "models", "templates", "config", "data", "output", "temp", "licenses") {
        New-Item -ItemType Directory -Force (Join-Path $package $folder) | Out-Null
    }
    Copy-Item -LiteralPath models/tessdata, models/engine -Destination (Join-Path $package "models") -Recurse
    Copy-Item -LiteralPath templates/example.json -Destination (Join-Path $package "templates")
    Copy-Item -LiteralPath README.md -Destination (Join-Path $package "README.txt")
    Copy-Item -LiteralPath docs/RELEASE.md -Destination (Join-Path $package "licenses/RELEASE.md")
    & $Python scripts/notices.py (Join-Path $package "licenses")
    if ($LASTEXITCODE) { throw "Dependency notice collection failed." }
    $exe = Join-Path $package "DocumentConverterPro.exe"
    $smoke = Start-Process -FilePath $exe -ArgumentList "--smoke-test" -WorkingDirectory $env:TEMP -WindowStyle Hidden -Wait -PassThru
    if ($smoke.ExitCode) { throw "Packaged UI smoke test failed (exit $($smoke.ExitCode))." }
    $destination = Join-Path $root "dist/DocumentConverterPro"
    if (Test-Path -LiteralPath $destination) { $destination += "-" + [DateTime]::UtcNow.ToString("yyyyMMdd-HHmmss-fff") }
    New-Item -ItemType Directory -Force (Split-Path -Parent $destination) | Out-Null
    $resolvedDist = (Resolve-Path -LiteralPath (Split-Path -Parent $destination)).Path
    $resolvedSource = (Resolve-Path -LiteralPath $package).Path
    if (-not $resolvedSource.StartsWith("$root\build\", [StringComparison]::OrdinalIgnoreCase) -or
        $resolvedDist -ne (Join-Path $root "dist")) { throw "Unexpected package or destination directory." }
    Move-Item -LiteralPath $resolvedSource -Destination $destination
    Write-Output $destination
} finally {
    Pop-Location
}
